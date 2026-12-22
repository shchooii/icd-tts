"""Read-only MCP view over one pinned FY2022 E2 document. No B1 or label fields."""

import argparse
import asyncio
import json
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from typing import Any

from .enrich import enhance_pairs
from .reference import lexicon, references
from .verify_server import TOOLS, Document, Library, ScopedServer
from .verify_server import application as verify_api

RULES = (
    "FY2022 reference only. Match dotted codes to the same candidate IDs without dots. "
    "Read each comparison question against this question's evidence only. Text match positions start at 1 and are lexical hints. "
    "An unresolved match may be expressed in other words. Partial contrasts can leave other differences. "
    "Check each index qualifier, rule, exception and linked code against the quoted concept. "
    "Hierarchy membership and rule targets alone establish no patient fact. Missing information is neutral. Grade the original ten IDs."
)


class Evidence:
    def __init__(self, lib, rows, ledger=None, *, profile="e2"):
        self.doc = Document(lib, rows, profile=profile)
        self.api = verify_api(self.doc)
        self.lib = lib
        self.cache = {}
        self.ledger = ledger
        self.summary = {t: Counter() for t in TOOLS}

    async def pages(self, name, qid, **kw):
        total = self.summary[name]
        found = {}
        page = 1
        while True:
            req = dict(query_id=qid, **kw, page=page)
            r = await self.api.call_tool(name, req)
            assert not r.is_error
            packet = r.structured_content
            if self.ledger is not None:
                self.ledger(name, req, packet)
            total["calls"] += 1
            total["pages_after_first"] += int(page > 1)
            total["detail_calls"] += int("reference" in kw)
            total[packet["status"]] += 1
            assert packet["status"] in ("ok", "no_information") and packet["query_id"] == qid
            assert not packet["automatic_action"] and not packet["reused"]
            for item in packet["items"]:
                code = item["code"]
                assert self.lib.book[code] == item["title"]
                if page == 1:
                    found[code] = dict(item, evidence=[])
                found[code]["evidence"].extend(item["evidence"])
            if not any(it["next_page"] for it in packet["items"]):
                break
            page += 1
        for x in found.values():
            assert len(x["evidence"]) == x["evidence_count"]
        return found

    async def rules(self, tool, q, c):
        # Only code-intrinsic FY2022 text is reusable across documents.
        if (tool, c) in self.cache:
            self.summary[tool]["reused_codes"] += 1
            return self.cache[tool, c]
        overview = (await self.pages(tool, q, code=c))[c]
        lines = []
        for rec in overview["evidence"]:
            if rec["complete"]:
                lines.append(rec)
                continue
            extra = (await self.pages(tool, q, code=c, reference=rec["reference"]))[c]["evidence"]
            assert len(extra) == rec["count"] and all(e["reference"] == rec["reference"] for e in extra)
            lines += extra
        value = dict(overview, evidence=lines, evidence_count=len(lines))
        value.pop("rank", None)
        self.cache[tool, c] = value
        return value

    async def collect(self, r):
        codes = r["codes"]
        q = r["q"]
        by = {t: await self.pages(t, q, codes=codes) for t in ("index", "check", "guideline")}
        for t in ("read_rule", "check_dependencies"):
            by[t] = {c: await self.rules(t, q, c) for c in codes}
        for t, v in by.items():
            assert list(v) == codes
        pairs = []
        for a, b in combinations(codes, 2):
            if a[:3] != b[:3]:
                continue
            h = (await self.pages("hierarchy", q, code=a, peer=b))[a]
            v = (await self.pages("compare_codes", q, code=a, peer=b))[a]
            pairs.append([a, b, h, v])
        return dict(codes=codes, by=by, pairs=pairs)


def make(r, tables):
    codes = r["codes"]
    h = {(a, b): x for a, b, x, y in r["pairs"]}
    c = {(a, b): y for a, b, x, y in r["pairs"]}
    return dict(
        edition="FY2022",
        codes=codes,
        automatic_action=False,
        families=enhance_pairs(codes, h, c),
        references=references(codes, r["by"], tables=tables),
    )


def application(data, tables):
    api = ScopedServer("E2 FY2022 verification evidence", version="3.0.0", log_level="WARNING")

    @api.tool()
    async def verification_context(query_id: str) -> dict[str, Any]:
        """Get FY2022 branches, questions about their differences, and source-linked references for the supplied Top-10. Only the quoted evidence can establish a patient fact. An empty field does not reject a code."""
        if query_id not in data:
            return dict(status="invalid_request", reason="invalid_question")
        return dict(status="ok", query_id=query_id, **make(data[query_id], tables))

    api.fields = {"verification_context": {"query_id"}}
    return api


def compact(packet):
    # Original IDs in the candidate table are dotless. All reference strings are
    # verbatim. Use dotless IDs when attaching structural data to a candidate.
    def idof(x):
        return x.replace(".", "")

    families = []
    for f in packet["families"]:
        branches = {}
        for fork in f["hierarchy"]:
            branches[fork["parent"] + " " + fork["title"]] = {
                k + " " + v["title"]: [idof(c) for c in v["codes"]]
                for k, v in fork["branches"].items()
                if isinstance(v, dict)
            }
            leaves = [idof(k) for k, v in fork["branches"].items() if isinstance(v, list)]
            if leaves:
                branches[fork["parent"] + " " + fork["title"]]["direct children"] = leaves
        axes = []
        for axis in f["axes"]:
            byval = defaultdict(list)
            for code, values in axis["values"].items():
                for label, cites in zip(values, axis["quote_indices"][code], strict=True):
                    if idof(code) not in byval[(label, tuple(cites))]:
                        byval[(label, tuple(cites))].append(idof(code))
            # No automatic winner or assumption that a comparison is exhaustive.
            if not byval:
                continue
            detail = {
                "question": axis["question"],
                "values": {
                    value
                    + (
                        " (text match at " + ",".join(str(i + 1) for i in ids) + ")" if ids else ""
                    ): codes
                    for (value, ids), codes in byval.items()
                },
            }
            if "partial" in axis:
                detail["scope"] = "partial differences"
            if not any(indices for _, indices in byval):
                detail["quote_match"] = "unresolved"
            axes.append(detail)
        group = {"hierarchy": branches}
        if axes:
            group["compare_codes"] = axes
        families.append(group)
    view = {}
    if families:
        view["families"] = families
    return {**view, **packet["references"]}


async def prepare(lib, rows, ledger=None):
    """Collect every v2 evidence page, preserve question and candidate order."""
    source = Evidence(lib, rows, ledger)
    data = {qid: await source.collect(row) for qid, row in source.doc.entries.items()}
    return application(data, lexicon(lib.pair)), source.summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--document", type=Path, required=True)
    args = parser.parse_args()
    rows = json.loads(args.document.read_bytes())
    app, _ = asyncio.run(prepare(Library(args.assets), rows))
    app.run(transport="stdio")
