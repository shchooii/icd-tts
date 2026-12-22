"""Blind FY2022 candidate verification from existing read-only sources.

No scoring or inference imports. COMP decisions apply only to a particular
compared pair. GUIDE reports printed references and query links, never an
automatic instruction to add or remove a diagnosis.
"""

import re
from collections import defaultdict
from itertools import combinations

from e2.align import ABBR

from ..assets import pinned
from ..common import LABELS
from ..guides import load_guides

WORDS = re.compile("[a-z0-9]+")
CODE = re.compile(r"(?<![a-zA-Z0-9])([A-Z][0-9][A-Z0-9](?:\.[A-Z0-9]{1,4})?)(?![a-zA-Z0-9])")
BOUNDARY = re.compile(r"(?<=[.!?])\s+|\n\n+")


def _norm(abbr, text):
    # Exact same word sequence as mcp_effect/analysis/potential.py.
    return " ".join(y for x in WORDS.findall(text.casefold()) for y in abbr.get(x, x).split())


def _has(text, phrase):
    return bool(phrase) and (" " + phrase + " ") in (" " + text + " ")


def _slices(body):
    previous = 0
    for m in BOUNDARY.finditer(body):
        yield previous, m.start()
        previous = m.end()
    yield previous, len(body)


def _source_index(entries, abbr):
    # Only explicitly printed codes. Never expand a range, suffix or child
    # merely because its broad parent is mentioned.
    bycode, byword = defaultdict(list), defaultdict(list)
    for section in entries:
        body = section["body"]
        heading = section["heading"]
        if section["heading_only"]:
            continue
        for ordinal, (start, stop) in enumerate(_slices(body)):
            text = body[start:stop]
            mentions = defaultdict(list)
            for m in CODE.finditer(text):
                mentions[m[1]].append(start + m.start(1))
            if not text.strip():
                continue
            base = dict(
                section=section["section"],
                pages=section["pages"],
                heading=heading,
                sentence_index=ordinal,
                start=start,
                end=stop,
                text=text,
            )
            normalized = _norm(abbr, text)
            head = _norm(abbr, heading)
            for code, offsets in mentions.items():
                bycode[code].append((dict(base, printed=code, offsets=offsets), normalized, head))
            for word in set(normalized.split()):
                byword[word].append((dict(base, printed=None, offsets=[]), normalized, head))
    return bycode, byword


def prepare(root):
    guide = load_guides(root, updated=True)
    abbr = ABBR
    abbr = {a.casefold(): b.casefold() for a, b in abbr.items()}
    labels = LABELS
    axes = {
        name: (re.compile(r"\b(?:" + pat + r")\b", re.I), question)
        for name, (pat, question) in labels.items()
    }
    order = pinned(root, "icd10cm_order_2022.txt")
    titles = {}
    for line in order.read_bytes().decode("ascii").splitlines():
        c = line[6:13].strip()
        dotted = c[:3] + ("." + c[3:] if len(c) > 3 else "")
        titles[dotted] = line[77:].strip()
    refs, topics = _source_index(guide, abbr)
    return dict(abbr=abbr, refs=refs, topics=topics, axes=axes, titles=titles)


def _entries(ctx, a, b):
    # Mirror frozen/legacy_views.narrow_compare without importing model code.
    if a[:3] != b[:3] or a == b:
        return []
    headings = {c: ctx["titles"][c] for c in (a, b)}
    result = []
    for axis, (rx, question) in ctx["axes"].items():
        spans = {k: [m.group() for m in rx.finditer(v)] for k, v in headings.items()}
        if [s.lower() for s in spans[a]] == [s.lower() for s in spans[b]]:
            continue
        same = len({tuple(WORDS.findall(rx.sub(" ", v).lower())) for v in headings.values()}) == 1
        scope = "contrast" if same and all(spans.values()) else "partial"
        result.append((axis, scope, question, spans))
    return result


def _inspect_pair(entries, a, b, abbr, quoted):
    result = []
    for axis, scope, question, values in entries:
        terms = {k: {_norm(abbr, v) for v in values[k]} for k in (a, b)}
        cites = {
            k: [[i for i, quote in enumerate(quoted) if _has(quote, _norm(abbr, v))] for v in values[k]]
            for k in (a, b)
        }
        # A recorded partial assessment can include a missing counter-value or
        # additional title differences. Neither supports a pairwise verdict.
        side = None
        if scope != "contrast":
            reason = "partial"
        elif not all(terms.values()) or any("" in x for x in terms.values()):
            reason = "missing_value"
        elif terms[a] & terms[b]:
            reason = "shared_value"
        elif all(cites[a]) and not any(cites[b]):
            side, reason = a, "one_side_explicit"
        elif all(cites[b]) and not any(cites[a]):
            side, reason = b, "one_side_explicit"
        elif any(cites[a]) or any(cites[b]):
            reason = "ambiguous_quotes"
        else:
            reason = "unmentioned"
        result.append(
            dict(
                axis=axis,
                scope=scope,
                question=question,
                values=values,
                quote_indices=cites,
                reason=reason,
                winner=side,
            )
        )
    winners = {v["winner"] for v in result if v["winner"]}
    if len(winners) == 1 and not any(v["reason"] == "ambiguous_quotes" for v in result):
        return next(iter(winners)), "pair_explicit", result
    if not entries:
        return None, "no_axis", result
    if len(winners) > 1 or any(v["reason"] == "ambiguous_quotes" for v in result):
        return None, "ambiguous", result
    if all(v["scope"] != "contrast" for v in result):
        return None, "partial_only", result
    return None, "no_unambiguous_contrast", result


def _compare(ctx, codes, quoted):
    out = {
        c: dict(
            code=c,
            title=ctx["titles"][c],
            state="unknown",
            reason="no_same_category_peer",
            evidence=[],
            wins=[],
            losses=[],
        )
        for c in codes
    }
    for a, b in combinations(sorted(codes), 2):
        if a[:3] != b[:3]:
            continue
        winner, reason, axes = _inspect_pair(_entries(ctx, a, b), a, b, ctx["abbr"], quoted)
        for code, peer in ((a, b), (b, a)):
            out[code]["evidence"].append(
                dict(
                    source="FY2022 official titles",
                    peer=peer,
                    peer_title=ctx["titles"][peer],
                    reason=reason,
                    winner=winner,
                    axes=axes,
                )
            )
            if winner:
                out[code]["wins" if winner == code else "losses"].append(peer)
    for code, r in out.items():
        if r["wins"] and r["losses"]:
            r["reason"] = "mixed_pair_directions"
        elif r["wins"]:
            r.update(state="support", reason="explicit_contrast")
        elif r["losses"]:
            r.update(state="conflict", reason="explicit_counterpart")
        elif r["evidence"]:
            reasons = {x["reason"] for x in r["evidence"]}
            r["reason"] = next(iter(reasons)) if len(reasons) == 1 else "no_decisive_pair"
    return out


def _guide(ctx, q, codes, quoted):
    terms = {k: _norm(ctx["abbr"], q[k]) for k in ("search", "concept")}
    cite = {k: [i for i, quote in enumerate(quoted) if _has(quote, t)] for k, t in terms.items()}
    out = {}
    for code in codes:
        hits, seen = [], set()
        title = ctx["titles"][code]

        def add(item, match):
            row, text, heading = item
            loc = (row["section"], row["sentence_index"])
            if loc in seen:
                return
            sentence_keys = [k for k, t in terms.items() if _has(text, t)]
            heading_keys = [k for k, t in terms.items() if _has(heading, t)]
            linked = {
                k: cite[k] for k in terms if cite[k] and (k in sentence_keys or k in heading_keys)
            }
            keywords = list(dict.fromkeys(terms[k] for k in sentence_keys + heading_keys))
            hits.append(
                dict(
                    row,
                    source="FY2022 guideline",
                    match=match,
                    keywords=keywords,
                    sentence_keys=sentence_keys,
                    heading_keys=heading_keys,
                    quote_indices=linked,
                )
            )
            seen.add(loc)

        for target in dict.fromkeys((code, code[:3])):
            for row in ctx["refs"].get(target, ()):
                add(row, "code" if target == code else "category")
        # Topic-only matches must link the full phrase to both the official
        # candidate title and the guideline. Never use a loose word hit.
        title_words = _norm(ctx["abbr"], title)
        for term in dict.fromkeys(terms.values()):
            if _has(title_words, term):
                for row in ctx["topics"].get(term.split()[0], ()):
                    if _has(row[1], term):
                        add(row, "topic")
        # Surface the passages grounded in the cited phrase first. Keep all sources pageable.
        hits.sort(
            key=lambda h: (
                not bool(h["quote_indices"]),
                {"code": 0, "category": 1, "topic": 2}[h["match"]],
            )
        )
        if any(h["quote_indices"] and h["match"] != "topic" for h in hits):
            reason = "linked_reference_only"
        elif any(h["match"] != "topic" for h in hits):
            reason = "printed_reference_only"
        elif hits:
            reason = "topic_only"
        else:
            reason = "no_printed_reference"
        # A printed code can be an example, exception, or exclusion.
        out[code] = dict(code=code, title=title, state="unknown", reason=reason, evidence=hits)
    return out


def inspect_question(ctx, q, i=None):
    """Inspect arbitrary new question. No dependence on experiment or row ID."""
    codes = q["codes"]  # Validated as a whole by Document.
    if not codes or len(set(codes)) != len(codes):
        raise ValueError("expected distinct candidates")
    if any(c not in ctx["titles"] for c in codes):
        raise ValueError("expected official dotted FY2022 candidates")
    quoted = [_norm(ctx["abbr"], x) for x in q["quotes"]]
    return dict(COMP=_compare(ctx, codes, quoted), GUIDE=_guide(ctx, q, codes, quoted))
