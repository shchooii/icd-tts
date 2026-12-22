"""CPU-only FY2022 candidate checks. A support signal describes a term-to-code
link only. It never establishes a diagnosis or decides reportability.
"""

import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from types import SimpleNamespace

from e2.align import ABBR

from .. import index_entries as ids
from .. import indexes as ix
from ..assets import pinned


def _raw(code):
    return code.replace(".", "").rstrip("-").upper()


def _dot(code):
    return code[:3] + ("." + code[3:] if len(code) > 3 else "")


def _words(ctx, text):
    return " ".join(
        w for x in re.findall("[a-z0-9]+", text.casefold()) for w in ctx.abbr.get(x, x).split()
    )


def _inside(a, b):
    return bool(a and b) and " " + a + " " in " " + b + " "


def prepare(root):
    """Load only the FY2022 official files and source code. No patient cache."""
    abbr = ABBR

    def path(name):
        return pinned(root, name)

    with path("icd10cm_order_2022.txt").open(encoding="cp1252") as f:
        codes = {r[6:13].strip(): r[14] == "1" for r in f if r.strip()}
    billable = {c for c, v in codes.items() if v}
    tab = ET.parse(path("icd10cm_tabular_2022.xml")).getroot()
    nodes = {_raw(n.findtext("name")): n for n in tab.iter("diag")}
    if (tab.findtext("version"), len(codes), len(billable), len(nodes)) != (
        "2022",
        95528,
        72750,
        45157,
    ):
        raise ValueError("Incomplete FY2022 tables")
    parents = {_raw(c.findtext("name")): raw for raw, n in nodes.items() for c in n.findall("diag")}
    inc = {
        raw: tuple(" ".join(" ".join(i.itertext()).split()) for i in node.findall("inclusionTerm/note"))
        for raw, node in nodes.items()
    }
    # Virtual seventh-character codes inherit a tabular stem for navigation.
    # The stem's terms do not attest to any specific seventh-character suffix.
    stems = {}
    for c in billable:
        s = c if c in nodes else c[:-1]
        while s not in nodes and s.endswith("X") and len(s) > 3:
            s = s[:-1]
        if s not in nodes:
            raise ValueError("Unknown tabular stem")
        stems[c] = s
    del tab, nodes
    headers, entries = ix.Indexes({"alphabetical": path("icd10cm_index_2022.xml")})._load(
        "alphabetical"
    )
    postings = defaultdict(list)
    for e in entries:
        for word in set(e.full_key.split()):
            postings[word].append(e)
    return SimpleNamespace(
        ix=ix,
        ids=ids,
        postings=postings,
        headers=headers,
        inc=inc,
        parents=parents,
        stems=stems,
        billable=billable,
        codes=codes,
        abbr={k.casefold(): v.casefold() for k, v in abbr.items()},
    )


def _matches(ctx, query):
    ix = ctx.ix
    parts = [ix._words(x) for x in query.split(">")]
    if not all(parts):
        return
    atoms = parts[0].split()
    pool = min((ctx.postings.get(w, ()) for part in parts for w in part.split()), key=len)
    hits = []
    for entry in pool:
        score = ix._match(entry, parts, atoms, "alphabetical")
        if score is not None:
            hits.append((score, len(entry.path), entry))
    for _, _, e in sorted(hits, key=lambda v: v[:2]):
        yield e, ix._render(e, ctx.headers)[0]


def _paths(ctx, query):
    # Same A ordering and one-hop 'see'. Retain where each path came from.
    followed = set()
    for entry, row in _matches(ctx, query):
        yield entry, row, None
        for ref in row["references"]:
            if ref["relation"] != "see":
                continue
            to = " > ".join(p.strip() for p in ref["target"].split(",") if p.strip())
            if not to or to.casefold() in followed:
                continue
            followed.add(to.casefold())
            for target, item in _matches(ctx, to):
                yield target, item, (entry, row["path"], to)


def _heading(ctx, e, text):
    # Nested terms may impose an unstated modifier. Only a matching main
    # heading may support a direct code.
    if len(e.path) != 1:
        return False
    t = e.node.find("title")
    # XML marks optional parts with nemod. A comma is not an optional
    # modifier: e.g. a trailing specification must not silently disappear.
    essential = " ".join([t.text or "", *(child.tail or "" for child in t)])
    n = _words(ctx, text)
    return bool(n) and n in {_words(ctx, essential), _words(ctx, e.path[0])}


def _index(ctx, query, candidates):
    found = False
    bycode = {c: {} for c in candidates}
    for entry, row, via in _paths(ctx, query):
        for f in row["fields"]:
            for marker in ctx.ids.identifiers(f):
                target = _raw(marker)
                if target not in ctx.codes:
                    continue
                found = True
                family = marker.endswith("-") or target not in ctx.billable
                direct_head = (
                    _heading(ctx, entry, query)
                    if not via
                    else _heading(ctx, via[0], query) and _heading(ctx, entry, via[2])
                )
                relation = (
                    "family_only"
                    if family
                    else "linked_field"
                    if f["field"] != "code"
                    else "conditional_path"
                    if len(entry.path) > 1 or via and len(via[0].path) > 1
                    else "heading_match"
                    if direct_head
                    else "lexical_only"
                )
                for c in candidates:
                    if not (_raw(c).startswith(target) if family else target == _raw(c)):
                        continue
                    ev = dict(
                        source="icd10cm_index_2022.xml",
                        source_code=marker,
                        path=row["path"],
                        text=row["path"],
                        scope="family" if family else "code",
                        field=f["field"],
                        match=relation,
                        via="see" if via else "direct",
                    )
                    if via:
                        ev.update(see_from=via[1], see_target=via[2])
                    key = (row["path"], marker, f["field"])
                    old = bycode[c].get(key)
                    if old is None or relation == "heading_match" and old["match"] != "heading_match":
                        bycode[c][key] = ev
    return found, bycode


def _check(ctx, c, fields):
    code = _raw(c)
    stem = ctx.stems[code]
    source = stem
    related = []
    counts = dict(direct=0, stem=0, ancestor=0)
    while source:
        scope = "direct" if source == code else "stem" if source == stem else "ancestor"
        for t in ctx.inc[source]:
            counts[scope] += 1
            phrase = _words(ctx, t)
            matches = {
                name: "exact"
                if phrase == v
                else "term_in_query"
                if _inside(phrase, v)
                else "query_in_term"
                for name, v in fields.items()
                if _inside(phrase, v) or _inside(v, phrase)
            }
            if not matches:
                continue
            best = "exact" if "exact" in matches.values() else next(iter(matches.values()))
            related.append(
                dict(
                    source="icd10cm_tabular_2022.xml",
                    source_code=_dot(source),
                    scope="code" if scope == "direct" else scope,
                    field="inclusionTerm",
                    text=t,
                    match=best,
                    matched_on=matches,
                )
            )
        source = ctx.parents.get(source)
    related.sort(
        key=lambda e: ({"code": 0, "stem": 1, "ancestor": 2}[e["scope"]], e["match"] != "exact")
    )
    direct = bool(related and related[0]["scope"] == "code")
    good = direct and related[0]["match"] == "exact"
    reason = (
        "direct_exact"
        if good
        else "partial_only"
        if direct
        else "stem_or_ancestor_only"
        if related
        else "no_matching_term"
        if counts["direct"]
        else "no_direct_terms"
    )
    return dict(
        valid=True,
        state="support" if good else "unknown",
        reason=reason,
        evidence=related,
        direct_terms=counts["direct"],
        stem_terms=counts["stem"],
        ancestor_terms=counts["ancestor"],
    )


def inspect_question(ctx, q, i=None):
    """One or several dotted candidates. No cap on the retrieved index rows."""
    codes = list(dict.fromkeys(q["codes"]))
    valid = [
        c
        for c in codes
        if re.fullmatch(r"[A-Z][0-9][0-9A-Z](?:\.[A-Z0-9]{1,4})?", c) and _raw(c) in ctx.billable
    ]
    ix = {}
    incl = {}
    fields = {k: _words(ctx, q.get(k) or "") for k in ("search", "concept")}
    via = "search"
    found, rows = _index(ctx, q.get(via) or "", valid) if valid else (False, {})
    if not found and valid:
        via = "concept"
        found, rows = _index(ctx, q.get(via) or "", valid)
    for c in codes:
        if c not in valid:
            for output in (ix, incl):
                output[c] = dict(
                    valid=False, state="unknown", reason="invalid_or_nonbillable", evidence=[]
                )
            continue
        ev = [dict(t, matched_on=via) for t in rows[c].values()]
        ev.sort(
            key=lambda x: (
                x["match"] != "heading_match",
                x["scope"] != "code",
                x["via"] != "direct",
                len(x["path"]),
            )
        )
        supported = bool(ev and ev[0]["match"] == "heading_match")
        reason = ev[0]["match"] if ev else "no_candidate_link" if found else "empty_index"
        ix[c] = dict(
            valid=True,
            lookup=via,
            state="support" if supported else "unknown",
            reason=reason,
            evidence=ev,
        )
        incl[c] = _check(ctx, c, fields)
    return {"IDX": ix, "INCL": incl}
