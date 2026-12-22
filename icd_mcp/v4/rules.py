"""Document-wide FY2022 tabular references over complete v2 pages.

A link means a printed code, range or prefix points to a supplied candidate.
It never implies that either endpoint was selected or that a condition holds.
"""

import re
from collections import defaultdict
from functools import lru_cache

from ..verify import pairtools as p

TOOLS = ("read_rule", "check_dependencies")
DIRECTIVES = {
    "excludes1": "Check the exclusion, its scope and any exception before treating these as conflicting.",
    "excludes2": "Separate conditions. Verify each independently. No automatic conflict.",
    "codeFirst": "Check whether the target must precede the source for this case.",
    "codeAlso": "Check whether the related diagnosis is documented. No order is specified by this field.",
    "useAdditionalCode": "Check the stated condition for an additional target after the source.",
}
CUES = {
    "condition": re.compile(
        r"\b(?:if|when|where applicable|where appropriate|where indicated|where known|whenever|unless|with|due to|associated with|following|for use|depending on)\b",
        re.I,
    ),
    "exception": re.compile(
        r"\b(?:except(?:ion|ions)?|unless|excluding|other than|but not|does not apply)\b", re.I
    ),
    "obligation": re.compile(r"\b(?:must|required|mandatory|always|shall)\b", re.I),
}


@lru_cache(None)
def _tables(root):
    ctx = p.prepare(root)
    bill = frozenset(c.replace(".", "") for c in ctx.titles)
    return ctx, bill, frozenset(c[:i] for c in bill for i in range(3, len(c) + 1))


@lru_cache(None)
def _parse(root, text):
    _, bill, prefixes = _tables(root)
    targets = tuple(p._targets(text, prefixes, bill))
    printed = {t[3] for t in targets}
    unknown = tuple(m[0] for m in p.REF.finditer(text.translate(p.DASHES)) if m[0] not in printed)
    return targets, unknown


def _markers(lines):
    # Quote the actual source lines. Absence of a conditional marker never
    # implies an unconditional order or an automatically applicable rule.
    return {
        name: hits
        for name, pattern in CUES.items()
        if (hits := [line for line in lines if pattern.search(line)])
    }


class RuleLinks:
    """One immutable candidate pool per admission. No state shared between admissions."""

    def __init__(self, data, root):
        self.ctx = _tables(root)[0]
        self.data = data
        self.ids = defaultdict(list)
        for q, record in data.items():
            for c in record["codes"]:
                if c not in self.ctx.titles or q in self.ids[c]:
                    raise ValueError("invalid candidate binding")
                self.ids[c].append(q)
        self.out = defaultdict(list)
        self.inc = defaultdict(list)
        self.raw = {c: c.replace(".", "") for c in self.ids}
        self._target_cache = {}
        self._brief_peer = {c: c + "@" + ",".join(qs) for c, qs in self.ids.items()}
        for tool in TOOLS:
            # A tabular instruction shared by many descendants is parsed once.
            groups = {}
            for c, qs in self.ids.items():
                source = data[qs[0]]["by"][tool][c]
                if source.get("code", c) != c or source.get(
                    "evidence_count", len(source["evidence"])
                ) != len(source["evidence"]):
                    raise ValueError("incomplete evidence")
                for e in source["evidence"]:
                    if e.get("complete") is False or e.get("code", c) != c:
                        raise ValueError("unresolved FY2022 preview or wrong candidate")
                    key = (e["source_code"], e["scope"], e["field"], e.get("character"))
                    src, lines = groups.setdefault(key, ({}, {}))
                    src[c] = e.get("reference")
                    line = e.get("line", 1)
                    if lines.setdefault(line, e)["text"] != e["text"]:
                        raise ValueError("inconsistent tabular statements")
            for (owner, scope, field, char), (src, rows) in groups.items():
                context = []
                for n, e in sorted(rows.items()):
                    text = e["text"]
                    rule = dict(field=field, source_code=owner, scope=scope, line=n, text=text)
                    for name in ("character", "is_nearest", "ambiguous", "cells", "definition_sources"):
                        if name in e:
                            rule[name] = e[name]
                    if field in DIRECTIVES:
                        rule.update(
                            review=DIRECTIVES[field],
                            context=list(context),
                            printed_markers=_markers(context + [text]),
                        )
                        targets, unknown = _parse(root, text)
                        if not targets and not unknown:
                            context.append(text)
                    else:
                        targets = unknown = ()
                    links, unresolved, mismatch, unmatched = {}, {}, {}, []
                    for target in targets:
                        hits = self._candidates(target)
                        if not hits:
                            unmatched.append(target[3])
                        for peer in hits:
                            if len(src) == 1 and peer in src:
                                continue
                            qual = p._qualifier(text, self.raw[peer], self.ctx.stems[peer])
                            if len(targets) + len(unknown) > 1 and qual["status"] != "none":
                                qual = dict(status="unresolved", reason="ambiguous_qualifier_scope")
                            bucket = {"unresolved": unresolved, "mismatch": mismatch}.get(
                                qual["status"], links
                            )
                            bucket.setdefault(peer, []).append(
                                dict(match=target[0], target=target[3], qualifier=qual)
                            )
                    if unmatched:
                        rule["unmatched_targets"] = list(dict.fromkeys(unmatched))
                    if unknown:
                        rule["unresolved_targets"] = list(dict.fromkeys(unknown))
                    if field in DIRECTIVES and not targets and not unknown:
                        rule["unresolved_text"] = "no_numeric_target"
                    info = (rule, src, links, unresolved, mismatch)
                    for c in src:
                        self.out[tool, c].append(info)
                    for c in (*links, *unresolved, *mismatch):
                        self.inc[tool, c].append(info)

    def _candidates(self, target):
        key = target[:3]
        if key not in self._target_cache:
            self._target_cache[key] = tuple(c for c, raw in self.raw.items() if p._matches(raw, target))
        return self._target_cache[key]

    def _peer(self, code):
        return dict(code=code, title=self.ctx.titles[code], query_ids=list(self.ids[code]))

    def view(self, tool, qid, code):
        if tool not in TOOLS or qid not in self.data or code not in self.data[qid]["codes"]:
            raise ValueError("invalid tool, query or code")
        out = dict(
            tool=tool,
            edition="FY2022",
            query_id=qid,
            **self._peer(code),
            source="icd10cm_tabular_2022.xml",
            automatic_action=False,
            applicability="clinical_review_required",
            outgoing=[],
            incoming=[],
            unresolved=[],
            unmatched=[],
            qualifier_mismatch=[],
            instructions=[],
        )
        for rule, src, links, uncertain, wrong in self.out[tool, code]:
            base = dict(rule, direction="outgoing", reference=src[code])
            if rule["field"] not in DIRECTIVES:
                out["instructions"].append(base)
                continue
            for key, bucket in (
                ("outgoing", links),
                ("unresolved", uncertain),
                ("qualifier_mismatch", wrong),
            ):
                peers = [dict(self._peer(c), matches=v) for c, v in bucket.items() if c != code]
                if peers:
                    out[key].append(dict(base, peers=peers))
            if rule.get("unresolved_text") or rule.get("unresolved_targets"):
                out["unresolved"].append(dict(base, peers=[]))
            if rule.get("unmatched_targets"):
                out["unmatched"].append(dict(base, peers=[]))
        for rule, src, links, uncertain, wrong in self.inc[tool, code]:
            for key, bucket in (
                ("incoming", links),
                ("unresolved", uncertain),
                ("qualifier_mismatch", wrong),
            ):
                if code not in bucket:
                    continue
                peers = [dict(self._peer(c), reference=ref) for c, ref in src.items() if c != code]
                if peers:
                    out[key].append(dict(rule, direction="incoming", matches=bucket[code], peers=peers))
        return out

    def brief(self, tool, qid):
        """Deduplicate statements, show the exact quoted trigger and peer Q IDs.

        The full view retains unlinked and unresolved lines, all Excludes2
        blocks, inclusion terms, notes and position-mismatch diagnostics.
        """
        if tool not in TOOLS or qid not in self.data:
            raise ValueError("invalid tool or query")
        local = self.data[qid]["codes"]
        ids = set(local)
        result = {}
        seen = set()
        for code in local:
            for entry in self.out[tool, code] + self.inc[tool, code]:
                if id(entry) in seen:
                    continue
                seen.add(id(entry))
                rule, src, links, uncertain, _ = entry
                owner, scope, field = rule["source_code"], rule["scope"], rule["field"]
                general = owner.startswith(("SECTION:", "CHAPTER:"))
                if field == "excludes2" and general:
                    continue
                if field not in DIRECTIVES and field not in (
                    "sevenChrDef",
                    "sevenChrNote",
                    "includes",
                    "notes",
                ):
                    continue
                if general and field not in DIRECTIVES:
                    continue
                src_here = [c for c in local if c in src]
                outgoing = bool(src_here)
                if outgoing:
                    dst = [self._brief_peer[c] for c in links if len(src_here) > 1 or c not in src_here]
                    unresolved = [
                        self._brief_peer[c] for c in uncertain if len(src_here) > 1 or c not in src_here
                    ]
                    if (
                        not dst
                        and not unresolved
                        and field in DIRECTIVES
                        and not (scope == "direct" and field in p.DEP)
                    ):
                        continue
                    side = "from " + ",".join(src_here)
                else:
                    dst = [self._brief_peer[c] for c in src if c not in ids]
                    if not dst:
                        continue
                    matched = [c for c in local if c in links]
                    unclear = [c for c in local if c in uncertain]
                    if not matched and not unclear:
                        continue
                    unresolved = []
                    side = "to " + ",".join(matched)
                    if unclear:
                        side += " qualifier unresolved " + ",".join(unclear)
                key = scope + " " + owner + " " + field
                if rule.get("character"):
                    key += " " + rule["character"]
                if rule.get("ambiguous"):
                    key += " (ambiguous source)"
                lines = result.setdefault(key, {}).setdefault(side, [])
                for t in rule.get("context", []):
                    if t not in lines:
                        lines.append(t)
                row = {"text": rule["text"]}
                if dst:
                    row["targets" if outgoing else "sources"] = dst
                if unresolved:
                    row["qualifier_unresolved"] = unresolved
                line = row if len(row) > 1 else rule["text"]
                if line not in lines:
                    lines.append(line)
        return result
