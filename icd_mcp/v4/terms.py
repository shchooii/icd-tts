"""Document-bound FY2022 index and terminology evidence. No grade, policy or diagnosis."""

import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from functools import lru_cache
from types import SimpleNamespace

from e2.align import ABBR

from ..assets import pinned
from ..verify import entrytools as v2

INDEX = "icd10cm_index_2022.xml"
TAB = "icd10cm_tabular_2022.xml"
ORDER = "icd10cm_order_2022.txt"


def _text(node):
    return " ".join(" ".join(node.itertext()).split())


@lru_cache(maxsize=1)
def _edition(root):
    def raw(name):
        return pinned(root, name).read_bytes()

    a = ABBR
    abbr = {k.casefold(): v.casefold() for k, v in a.items()}
    titles = {
        v2._dot(s[6:13].strip()): (s[14] == "1", s[77:].strip())
        for s in raw(ORDER).decode("cp1252").splitlines()
        if s.strip()
    }
    tab = ET.fromstring(raw(TAB))
    lineage = {}

    def walk(node, parents):
        if node.tag == "chapter":
            c = "CHAPTER:" + node.findtext("name")
        elif node.tag == "section":
            c = "SECTION:" + node.attrib["id"]
        else:
            c = node.findtext("name")
        own = tuple(
            (field, _text(term))
            for field in ("inclusionTerm", "includes")
            for term in node.findall(field + "/note")
        )
        path = ((c, own),) + parents
        if node.tag == "diag":
            lineage[c] = path
        for child in node:
            if child.tag in ("diag", "section"):
                walk(child, path)

    for chapter in tab.findall("chapter"):
        walk(chapter, ())
    assert len(titles) == 95528 and len(lineage) == 45157 and tab.findtext("version") == "2022"
    del tab
    # A printed main-term code is distinct from a code on a subordinate path.
    # nemod text remains visible and never becomes a mandatory modifier.
    root = ET.fromstring(raw(INDEX))
    main = defaultdict(set)
    mods = {}
    for head in root.findall("letter/mainTerm"):
        label = _text(head.find("title"))
        for c in head.findall("code"):
            main[label].add(_text(c))
    for title in root.findall(".//title"):
        if title.find("nemod") is not None:
            required = " ".join(" ".join([title.text or "", *(t.tail or "" for t in title)]).split())
            mods[_text(title)] = (required, tuple(_text(t) for t in title.findall("nemod")))
    return SimpleNamespace(abbr=abbr, titles=titles, lineage=lineage, main=dict(main), mods=mods)


@lru_cache(maxsize=None)
def _phrases(root, code):
    ctx = _edition(root)
    valid, title = ctx.titles.get(code, (None, None))
    if valid is None:
        return ()
    phrases = [(ORDER, code, "direct", "title", title)]
    c = code
    if c not in ctx.lineage:
        raw = v2._raw(code)[:-1]
        while v2._dot(raw) not in ctx.lineage and raw.endswith("X") and len(raw) > 3:
            raw = raw[:-1]
        c = v2._dot(raw)
    for owner, terms in ctx.lineage.get(c, ()):
        scope = "direct" if owner == code else "stem" if owner == c else "ancestor"
        phrases.extend((TAB, owner, scope, field, text) for field, text in terms)
    return tuple(dict.fromkeys(phrases))


_WARN = {
    "negation_cue": re.compile(
        r"\b(no|not|without|negative for|denies|denied|denying|ruled out|absent)\b", re.I
    ),
    "history_cue": re.compile(r"\b(history|prior|previous|remote|resolved|former|hx|h/o|s/p)\b", re.I),
    "family_cue": re.compile(r"\b(family|father|mother|sibling|brother|sister|fhx)\b", re.I),
    "uncertainty_cue": re.compile(r"\b(rule out|r/o|possible|suspected|question of|unlikely)\b", re.I),
}


def _relation(term, value):
    if term and term == value:
        return "exact"
    if v2._inside(term, value):
        return "term_in_query"
    if v2._inside(value, term):
        return "query_in_term"


class Terms:
    """No state is shared across documents except pinned public vocabulary."""

    def __init__(self, data, questions, root):
        self.root = root
        if set(data) != set(questions) or len({x.get("doc") for x in questions.values()}) != 1:
            raise ValueError("Expected one complete document")
        self.data, self.questions, self.ctx = data, questions, _edition(root)
        self.by_code = defaultdict(list)
        self.by_term = defaultdict(list)
        self.terms = {}
        self.quotes = {}
        self.cues = {}
        self._cache = {}
        self.query_mentions = {}
        for q, x in questions.items():
            if x.get("q", q) != q or x.get("codes", data[q]["codes"]) != data[q]["codes"]:
                raise ValueError("Inconsistent candidate order")
            for c in data[q]["codes"]:
                self.by_code[c].append(q)
            self.terms[q] = {k: v2._words(self.ctx, x[k]) for k in ("concept", "search")}
            for t in dict.fromkeys(self.terms[q].values()):
                if t:
                    self.by_term[t].append(q)
            self.quotes[q] = [(text, v2._words(self.ctx, text)) for text in x["quotes"]]
            self.cues[q] = {
                str(i): [k for k, p in _WARN.items() if p.search(s)]
                for i, (s, _) in enumerate(self.quotes[q], 1)
            }
            self.cues[q] = {i: flags for i, flags in self.cues[q].items() if flags}

        for q, x in questions.items():
            # The note may name only the general concept and omit a qualifier
            # from the official title. Keep both observations separately.
            self.query_mentions[q] = {}
            for f in ("concept", "search"):
                hits = self._matches(x[f])[1].get(q, [])
                if hits:
                    self.query_mentions[q][f] = hits

    def _matches(self, text):
        # Public term -> all literal or abbreviation-normalized occurrences in
        # this document's E2 quotations. No title fragment implies a diagnosis.
        if text not in self._cache:
            term = v2._words(self.ctx, text)
            hits = {}
            if term:
                rx = None
                for q, quotes in self.quotes.items():
                    cites = []
                    for i, (s, n) in enumerate(quotes, 1):
                        if v2._inside(term, n):
                            if rx is None:
                                rx = re.compile(r"(?<!\w)" + re.escape(text) + r"(?!\w)", re.I)
                            cites.append(
                                dict(
                                    quote=i,
                                    match="literal_quote" if rx.search(s) else "normalized_quote",
                                    cues=self.cues[q].get(str(i), []),
                                )
                            )
                    if cites:
                        hits[q] = cites
            self._cache[text] = (term, hits)
        return self._cache[text]

    def _index(self, q, c, item):
        rows = []
        for raw in item.get("evidence", ()):
            path = raw["path"].split(" > ")
            origin = raw.get("see_from", "").split(" > ") if raw.get("see_from") else []
            default = (
                len(path) == 1
                and raw["field"] == "code"
                and raw["scope"] == "code"
                and c == raw["source_code"]
                and c in self.ctx.main.get(path[0], ())
            )
            qualified = len(path) > 1 or len(origin) > 1
            if raw["scope"] == "family":
                role = "family_only"
            elif raw["field"] != "code":
                role = "linked_reference"
            elif qualified:
                role = "conditional_subterm"
            elif default:
                role = "main_term_default"
            else:
                role = "unresolved"
            parts = []
            for branch, labels in (("see_from", origin), ("path", path)):
                for printed in labels[1:]:
                    essential, optional = self.ctx.mods.get(printed, (printed, ()))
                    _, hits = self._matches(essential) if essential else ("", {})
                    parts.append(
                        dict(
                            branch=branch,
                            printed=printed,
                            essential=essential,
                            nonessential=list(optional),
                            quote_matches=hits.get(q, []),
                            other_queries={k: v for k, v in hits.items() if k != q},
                        )
                    )
            rows.append(
                dict(
                    raw,
                    role=role,
                    printed_default=default,
                    heading_match=raw["match"] == "heading_match",
                    modifiers=parts,
                    main_term=path[0],
                    main_term_nonessential=list(self.ctx.mods.get(path[0], ("", ()))[1]),
                    lexical_review_required=raw["match"] != "heading_match",
                )
            )
        return dict(
            evidence=rows,
            lookup=item.get("lookup"),
            reason=item.get("reason", "no_candidate_link"),
            default_for_matched_heading=any(r["printed_default"] and r["heading_match"] for r in rows),
            conditional_paths=sum(bool(r["modifiers"]) for r in rows),
        )

    def _check(self, q, c, item):
        rows = []
        for source, owner, scope, field, text in _phrases(self.root, c):
            term, hits = self._matches(text)
            matched = {f: r for f, t in self.terms[q].items() if (r := _relation(term, t))}
            rows.append(
                dict(
                    source=source,
                    source_code=owner,
                    scope=scope,
                    field=field,
                    text=text,
                    matched_on=matched,
                    quote_matches=hits.get(q, []),
                    other_queries={k: v for k, v in hits.items() if k != q},
                )
            )
        local = [r for r in rows if r["quote_matches"]]
        direct = [r for r in local if r["scope"] == "direct"]
        direct_query = [r for r in rows if r["scope"] == "direct" and r["matched_on"]]
        if local:
            label = (
                "literal_quote"
                if any(x["match"] == "literal_quote" for r in local for x in r["quote_matches"])
                else "normalized_quote"
            )
            reason = "direct_phrase_in_quote" if direct else "inherited_phrase_only"
        elif any(r["matched_on"] for r in rows):
            label = "query_only"
            reason = (
                "exact_query_term_only"
                if any("exact" in r["matched_on"].values() for r in direct_query)
                else "partial_query_term_only"
                if direct_query
                else "inherited_query_term_only"
            )
        else:
            label = "no_lexical_match"
            reason = "no_matching_phrase"
        billable = self.ctx.titles.get(c, (None,))[0]
        if billable is not True:
            reason = "code_incomplete" if billable is False else "code_not_found"
        flags = dict(self.cues[q])
        return dict(
            evidence=rows,
            reason=reason,
            clinical_link=label,
            review_flags=flags,
            query_mentions=self.query_mentions[q],
            direct_quote_link=bool(direct),
            needs_detail=bool(not direct or flags or not billable),
            cue_scope="whole quotation; lexical only",
            v2_reason=item.get("reason"),
        )

    def view(self, tool, qid, code):
        if (
            tool not in ("index", "check")
            or qid not in self.data
            or code not in self.data[qid]["codes"]
        ):
            raise ValueError("Invalid tool, question or candidate")
        item = self.data[qid]["by"][tool][code]
        bill, title = self.ctx.titles.get(code, (None, None))
        if item.get("code", code) != code or (bill and item.get("title", title) != title):
            raise ValueError("Bound candidate does not match FY2022")
        terms = self.terms[qid]
        same_terms = {f: [p for p in self.by_term[t] if p != qid] for f, t in terms.items() if t}
        related = [p for p in self.by_code[code] if p != qid]
        others = {p: self.data[p]["by"][tool][code].get("reason", "unavailable") for p in related}
        info = self._index(qid, code, item) if tool == "index" else self._check(qid, code, item)
        return dict(
            tool=tool,
            edition="FY2022",
            query_id=qid,
            code=code,
            title=title,
            source=INDEX if tool == "index" else [ORDER, TAB],
            validity={True: "billable", False: "incomplete", None: "not_found"}[bill],
            valid=bill is True,
            state=item.get("state", "unknown"),
            v2_state_scope="term_link_only",
            automatic_action=False,
            clinical_applicability="unassessed",
            other_queries=dict(
                same_code=others, same_normalized_term={k: v for k, v in same_terms.items() if v}
            ),
            **info,
        )

    def brief(self, tool, qid):
        # The detailed tool retains all paths and phrases. The prompt view
        # groups equivalent targets and omits terms with no local connection.
        idx = defaultdict(list)
        terms = {}
        title_matches = defaultdict(list)
        links = defaultdict(list)
        flags = {}
        for code in self.data[qid]["codes"]:
            x = self.view(tool, qid, code)
            if not x["valid"]:
                flags[code] = x["validity"]
                continue
            if tool == "index":
                for e in x["evidence"]:
                    role = e["role"]
                    if role == "main_term_default" and not e["heading_match"]:
                        role = "printed_default_heading_unconfirmed"
                    line = e["path"]
                    if e.get("via") == "see":
                        line = e["see_from"] + " see " + e["see_target"] + " → " + line
                    if e["field"] != "code":
                        line += " [" + e["field"] + "]"
                    key = (role, e["source_code"], line)
                    if code not in idx[key]:
                        idx[key].append(code)
            else:
                for e in x["evidence"]:
                    if e["quote_matches"] or e["matched_on"]:
                        label = e["scope"] + " " + e["source_code"] + " " + e["field"]
                        detail = e["text"] if e["field"] != "title" else "official title"
                        attrs = {f: r for f, r in e["matched_on"].items()}
                        for hit in e["quote_matches"]:
                            attrs.setdefault(hit["match"], []).append(hit["quote"])
                        if e["field"] == "title" and not e["quote_matches"]:
                            signature = ", ".join(f + " " + r for f, r in attrs.items())
                            title_matches[signature].append(code)
                        else:
                            terms.setdefault(label, {})[detail] = attrs
                    if e["other_queries"] and e["scope"] == "direct":
                        for p in e["other_queries"]:
                            if p not in links[code]:
                                links[code].append(p)
        if tool == "index":
            out = {}
            for (role, source, path), codes in idx.items():
                key = source + " covers " + ",".join(codes) if role == "family_only" else source
                out.setdefault(role, {}).setdefault(key, []).append(path)
        else:
            out = {}
            if terms:
                out["phrase_links"] = terms
            if title_matches:
                out["title_query_links_only"] = dict(title_matches)
            if (terms or title_matches) and self.query_mentions[qid]:
                out["query_terms_in_quotes"] = {
                    f: [h["quote"] for h in hits] for f, hits in self.query_mentions[qid].items()
                }
            if links:
                out["other_queries_with_direct_phrase"] = dict(links)
            if self.cues[qid] and (terms or title_matches):
                out["whole_quote_cues_only"] = self.cues[qid]
        if flags:
            out["invalid"] = flags
        return out
