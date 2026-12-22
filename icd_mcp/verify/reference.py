"""Present FY2022 MCP v2 references to the E2 verifier, without assigning verdicts.

Input is the complete paged result for each question candidate. Expand incomplete
read_rule/check_dependencies groups using their reference before calling here.
The host keeps the full source responses. This view only groups and selects
material relevant to the current candidate set. No scores or code edits.
"""

from collections import defaultdict

from . import pairtools


def lexicon(ctx):
    bill = frozenset(c.replace(".", "") for c in ctx.titles)
    return (ctx.stems, bill, frozenset(c[:j] for c in bill for j in range(3, len(c) + 1)))


def _index(rows):
    # Keep printed headings and their modifier paths separate. A main heading
    # can still be lexical_only. Do not reinterpret it as a default.
    records = {}
    for c, e in rows:
        via = " via see " + e["see_from"] + " -> " + e["see_target"] if e["via"] == "see" else ""
        path = e["path"] + via
        marker = e["source_code"]
        field = "" if e["field"] == "code" else "/" + e["field"]
        match = e["match"] + field
        key = (e["matched_on"], match, path, marker, e["scope"])
        records.setdefault(key, set()).add(c)
    out = {}
    for (lookup, match, path, marker, scope), codes in records.items():
        target = marker if scope == "code" else marker + " covers " + ",".join(sorted(codes))
        out.setdefault(lookup, {}).setdefault(match, {}).setdefault(target, []).append(path)
    return out


def _inclusions(rows):
    out = {}
    for c, e in rows:
        scope = "direct" if e["scope"] == "code" else e["scope"]
        src = scope + " " + e["source_code"]
        by = defaultdict(list)
        for f, relation in e["matched_on"].items():
            by[relation].append(f)
        key = ", ".join(rel + " " + "/".join(fields) for rel, fields in by.items())
        entries = out.setdefault(src, {}).setdefault(key, [])
        if e["text"] not in entries:
            entries.append(e["text"])
    return out


def _guide(rows):
    # Never attach a topic-only hit. Category mentions need a phrase linked
    # to an actual quotation. The printed sentence can also be an exception.
    selected = {}
    for _, e in rows:
        if e["match"] == "code" or (e["match"] == "category" and e["quote_indices"]):
            key = e["section"], e["sentence_index"], e["text"]
            selected.setdefault(key, set()).add(e["match"] + " " + e["printed"])
    out = {}
    for (sec, i, text), printed in sorted(selected.items()):
        out.setdefault(sec, []).append({"mentions": sorted(printed), "sentence": text})
    return out


def _links(text, targets, codes, stems):
    p = pairtools
    links = defaultdict(list)
    for c in codes:
        raw = c.replace(".", "")
        if not any(p._matches(raw, target) for target in targets):
            continue
        status = p._qualifier(text, raw, stems[c])["status"]
        if len(targets) > 1 and status != "none":
            status = "unresolved"
        if status != "mismatch":
            links["possible_peers" if status != "unresolved" else "qualifier_unresolved"].append(c)
    return dict(links)


def _rules(rows, document, tables):
    stems, bill, prefixes = tables
    # Group a printed instruction once by its actual source. Preserve the
    # direction and scope of the instruction and any unnumbered lead-in lines.
    groups = {}
    for c, e in rows:
        if e.get("complete") is False:
            raise ValueError("resolve incomplete MCP reference before presentation: " + e["reference"])
        field, owner = e["field"], e["source_code"]
        if field == "inclusionTerm":
            # Matched inclusion terms are separately returned by check.
            continue
        key = (owner, e["scope"], field, e.get("character"), e.get("ambiguous", False))
        block = groups.setdefault(key, {"seen_on": set(), "lines": {}})
        block["seen_on"].add(c)
        block["lines"].setdefault(e.get("line", 1), e["text"])

    out = {}
    for (owner, scope, field, char, ambiguous), block in groups.items():
        general = owner.startswith(("CHAPTER:", "SECTION:"))
        dep = field in pairtools.DEP
        xref = field in ("excludes1", "excludes2") or dep
        if general and not xref:
            continue
        key = scope + " " + owner
        label = field + (" " + char if char else "") + (" (definitions differ)" if ambiguous else "")
        emit, context = [], []
        for _, text in sorted(block["lines"].items()):
            if not xref:
                emit.append(text)
                continue
            targets = tuple(pairtools._targets(text, prefixes, bill))
            if not targets:
                context.append(text)
                continue
            peers = (c for c in document if len(block["seen_on"]) > 1 or c not in block["seen_on"])
            links = _links(text, targets, peers, stems)
            if links or (dep and scope == "direct"):
                emit.extend(context)
                context = []
                emit.append(dict(text=text, **links) if links else text)
        if xref and (emit or (scope == "direct" and dep)):
            emit.extend(context)
        if emit:
            out.setdefault(key, {})[label] = emit
    return out


def references(codes, by_tool, doc_codes=None, *, tables):
    """Compact, JSON-compatible FY2022 sources. No document text is returned.

    doc_codes optionally includes candidate IDs from the other questions of
    this document. A target's presence here does not establish applicability.
    tables is the FY2022 lexicon prepared from the pinned v2 library.
    """
    codes = tuple(codes)
    document = tuple(sorted(set(codes).union(doc_codes or ())))

    def rows(name):
        for c in codes:
            item = by_tool[name][c]
            if item.get("code", c) != c:
                raise ValueError("candidate binding mismatch")
            for e in item["evidence"]:
                yield c, e

    data = {
        "index": _index(rows("index")),
        "check": _inclusions(rows("check")),
        "read_rule": _rules(rows("read_rule"), document, tables),
        "check_dependencies": _rules(rows("check_dependencies"), document, tables),
        "guideline": _guide(rows("guideline")),
    }
    return {name: value for name, value in data.items() if value}
