"""Verification-only MCP. The host binds one document. Tools cannot select files or documents."""

import argparse
import json
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import compguide, entrytools, pairtools, ruleview

TOOLS = ("index", "check", "compare_codes", "read_rule", "hierarchy", "check_dependencies", "guideline")
EDITION = "ICD-10-CM FY2022"
INSTRUCTIONS = """Use a tool only to resolve a specific uncertainty among the supplied candidates.
Identify the question and the minimum set of affected codes. The host binds their titles and the
unchanged quoted entries. Evidence states concern only the named reference check. A supported
link is not a patient fact. A conflict needs clinical review. Unknown, an empty result or a
partial match never justifies rejecting a code. Use the cited entries to check timing, subject,
negation, documentation and the applicability of any rule. Never add a related code automatically.
Request a returned page, section or reference only if still needed. Make the coding decision separately."""
DETAIL = {
    "index": "alphabetical_term",
    "check": "inclusion_term",
    "compare_codes": "quoted_distinction",
    "read_rule": "tabular_rule",
    "check_dependencies": "directed_link",
    "hierarchy": "category_membership",
    "guideline": "guideline_context",
}


class Invalid(ValueError):
    pass


def canon(value):
    v = value.strip().upper()
    if not re.fullmatch(r"[A-Z][0-9][A-Z0-9](?:\.?[A-Z0-9]{1,4})?", v):
        raise Invalid("invalid_code")
    v = v.replace(".", "")
    return v[:3] + ("." + v[3:] if len(v) > 3 else "")


class Library:
    def __init__(self, root):
        self.pair = pairtools.prepare(root)
        self.entry = entrytools.prepare(root)
        self.context = compguide.prepare(root)
        self.rules = ruleview.prepare(root)
        self.book = self.pair.titles

    @lru_cache(maxsize=None)
    def pair_result(self, tool, code, peer):
        return pairtools.inspect_pair(self.pair, tool, code, peer)

    @lru_cache(maxsize=None)
    def code_result(self, tool, code, reference):
        try:
            return ruleview.inspect_code(self.rules, tool, code, reference)
        except ValueError:
            raise Invalid("invalid_reference") from None


class Document:
    def __init__(self, lib, questions, *, profile="e2"):
        if profile not in ("e2", "krel"):
            raise Invalid("invalid_profile")
        self.lib = lib
        self.entries = {}
        self.memo = {}
        self.lookups = {}
        self.counts = Counter()
        if not questions or len({q["doc"] for q in questions}) != 1:
            raise Invalid("one_document_required")
        for row in questions:
            qid = row["q"]
            if not isinstance(qid, str) or not qid or qid in self.entries:
                raise Invalid("invalid_question")
            if not all(isinstance(row[k], str) and row[k].strip() for k in ("concept", "search")):
                raise Invalid("missing_terms")
            if (
                not isinstance(row["quotes"], list)
                or not row["quotes"]
                or not all(isinstance(x, str) and x.strip() for x in row["quotes"])
            ):
                raise Invalid("missing_evidence")
            codes = [canon(c) for c in row["codes"]]
            if (
                not codes
                or (profile == "e2" and len(codes) > 10)
                or len(set(codes)) != len(codes)
                or any(c not in lib.book for c in codes)
            ):
                raise Invalid("invalid_candidate_pool")
            if "titles" in row and row["titles"] != [lib.book[c] for c in codes]:
                raise Invalid("official_title_mismatch")
            self.entries[qid] = dict(
                doc=row["doc"],
                q=qid,
                codes=codes,
                concept=row["concept"],
                search=row["search"],
                quotes=list(row["quotes"]),
            )

    def question(self, qid):
        if qid not in self.entries:
            raise Invalid("invalid_question")
        return self.entries[qid]

    def candidate(self, qid, code):
        q = self.question(qid)
        c = canon(code)
        if c not in self.lib.book:
            raise Invalid("invalid_code")
        if c not in q["codes"]:
            raise Invalid("outside_question")
        return c

    def prompt_context(self, qid):
        q = self.question(qid)
        return dict(
            query_id=qid,
            concept=q["concept"],
            search=q["search"],
            quotes=q["quotes"],
            candidates=[dict(code=c, title=self.lib.book[c]) for c in q["codes"]],
        )

    def signal(self, qid, code, kind):
        match = kind in ("INCL", "IDX")
        key = (qid, match)
        if key not in self.lookups:
            q = self.question(qid)
            call, ctx = (entrytools, self.lib.entry) if match else (compguide, self.lib.context)
            self.lookups[key] = call.inspect_question(ctx, q)
        return self.lookups[key][kind][code]

    def inspect(self, tool, qid, c, pid, peer, reference, section):
        if tool in ("index", "check", "guideline"):
            v = self.signal(qid, c, {"index": "IDX", "check": "INCL", "guideline": "GUIDE"}[tool])
            if section is not None:
                ev = [x for x in v["evidence"] if x["section"] == section]
                if not ev:
                    raise Invalid("invalid_section")
                v = dict(v, evidence=ev)
            return v
        if peer is None:
            if tool not in ("read_rule", "check_dependencies"):
                raise Invalid("missing_peer")
            return self.lib.code_result(tool, c, reference)
        if peer == c:
            raise Invalid("identical_codes")
        if reference is not None:
            raise Invalid("mixed_reference_and_pair")
        if tool == "compare_codes":
            if pid != qid or peer[:3] != c[:3]:
                raise Invalid("not_same_question_family")
            v = self.signal(qid, c, "COMP")
            e = next(x for x in v["evidence"] if x["peer"] == peer)
            winner = e.get("winner")
            if winner not in (c, peer, None):
                raise RuntimeError("bad peer")
            return dict(
                state="support" if winner == c else "conflict" if winner == peer else "unknown",
                reason=e["reason"],
                evidence=[e] if e["axes"] else [],
            )
        return self.lib.pair_result(tool, c, peer)

    def invoke(
        self, name, qid, codes, *, peer=None, peer_query=None, reference=None, section=None, page=1
    ):
        self.counts["calls"] += 1
        meta = dict(tool=name, edition=EDITION, query_id=qid, automatic_action=False)
        try:
            if name not in TOOLS or not codes or type(page) is not int or page < 1:
                raise Invalid("invalid_arguments")
            if peer_query is not None and peer is None:
                raise Invalid("missing_peer")
            selected = tuple(dict.fromkeys(self.candidate(qid, x) for x in codes))
            pid = qid if peer_query is None else peer_query
            if peer is not None:
                peer = self.candidate(pid, peer)
                meta["peer"] = {"query_id": pid, "code": peer, "title": self.lib.book[peer]}
            key = (name, qid, selected, pid, peer, reference, section, page)
            if key in self.memo:
                self.counts["cache_hits"] += 1
                return dict(self.memo[key], reused=True)
            items = []
            # Evidence pages keep statements intact. No ceiling on number of pages.
            size = 2
            for c in selected:
                v = self.inspect(name, qid, c, pid, peer, reference, section)
                ev = v["evidence"]
                start = (page - 1) * size
                if page > 1 and start >= len(ev):
                    continue
                item = {
                    k: v[k]
                    for k in (
                        "state",
                        "reason",
                        "lookup",
                        "valid",
                        "direct_terms",
                        "ancestor_terms",
                        "stem_terms",
                    )
                    if k in v
                }
                assert item["state"] in ("support", "conflict", "unknown")
                item.update(
                    code=c,
                    title=self.lib.book[c],
                    rank=self.entries[qid]["codes"].index(c) + 1,
                    evidence_count=len(ev),
                    evidence=ev[start : start + size],
                    next_page=page + 1 if start + size < len(ev) else None,
                )
                items.append(item)
            if not items:
                raise Invalid("invalid_page")
            any_info = any(x["evidence_count"] for x in items)
            status = "ok" if any_info or name == "check" else "no_information"
            self.counts[status] += 1
            result = dict(meta, status=status, scope=DETAIL[name], page=page, items=items, reused=False)
            self.memo[key] = result
            return result
        except Invalid as exc:
            self.counts["invalid"] += 1
            return dict(meta, status="invalid_request", reason=str(exc), items=[])
        except Exception as exc:
            self.counts["failed"] += 1
            return dict(meta, status="lookup_failed", reason=type(exc).__name__, items=[])


class ScopedServer(MCPServer):
    """Reject unknown arguments on direct SDK calls as well as stdio requests."""

    async def call_tool(self, name, arguments, context=None):
        if name not in self.fields or set(arguments) - self.fields[name]:
            raise ToolError("Unexpected tool or argument. Use only the listed fields.")
        return await super().call_tool(name, arguments, context)


def application(doc):
    api = ScopedServer(
        "ICD verification", version="2.0.0", instructions=INSTRUCTIONS, log_level="WARNING"
    )

    @api.tool()
    async def index(query_id: str, codes: list[str], page: int = 1) -> dict[str, Any]:
        """Resolve an ambiguous term among existing candidates. Use the bound search, then concept if empty, and one see hop. A category or qualified path is not a confirmed code. No candidates are added."""
        return doc.invoke("index", query_id, codes, page=page)

    @api.tool()
    async def check(query_id: str, codes: list[str], page: int = 1) -> dict[str, Any]:
        """Check specific candidate IDs and official inclusion phrases against this question. Direct exact phrases differ from partial or ancestor matches. Missing inclusion terms are inconclusive."""
        return doc.invoke("check", query_id, codes, page=page)

    @api.tool()
    async def compare_codes(query_id: str, code: str, peer: str, page: int = 1) -> dict[str, Any]:
        """Compare two alternatives from this question and the same three-character family. Inspect the exact differing values and zero-based quote indices. A one-sided description cannot decide the pair."""
        return doc.invoke("compare_codes", query_id, [code], peer=peer, page=page)

    @api.tool()
    async def read_rule(
        query_id: str,
        code: str,
        peer: str | None = None,
        peer_query: str | None = None,
        reference: str | None = None,
        page: int = 1,
    ) -> dict[str, Any]:
        """Inspect applicable rule types by code. For details repeat with a returned reference. For possible Excludes1 conflicts instead supply a peer, and its peer_query if different. Check both directions and clinical applicability."""
        return doc.invoke(
            "read_rule",
            query_id,
            [code],
            peer=peer,
            peer_query=peer_query,
            reference=reference,
            page=page,
        )

    @api.tool()
    async def hierarchy(
        query_id: str, code: str, peer: str, peer_query: str | None = None, page: int = 1
    ) -> dict[str, Any]:
        """Compare two paths in the official hierarchy. Confirm the branch and where unspecified appears. Shared family membership alone does not justify a substitution."""
        return doc.invoke("hierarchy", query_id, [code], peer=peer, peer_query=peer_query, page=page)

    @api.tool()
    async def check_dependencies(
        query_id: str,
        code: str,
        peer: str | None = None,
        peer_query: str | None = None,
        reference: str | None = None,
        page: int = 1,
    ) -> dict[str, Any]:
        """List code-first, code-also or use-additional references for code. Inspect a returned reference or check the directed code-to-peer link. Supply peer_query for a different question. Ancestor, unresolved and conditional links require review."""
        return doc.invoke(
            "check_dependencies",
            query_id,
            [code],
            peer=peer,
            peer_query=peer_query,
            reference=reference,
            page=page,
        )

    @api.tool()
    async def guideline(
        query_id: str, codes: list[str], section: str | None = None, page: int = 1
    ) -> dict[str, Any]:
        """Find relevant FY2022 passages by candidate, category and question topic. To focus on a returned section give its section ID. Verify exceptions and evidence. A mention alone never establishes applicability."""
        return doc.invoke("guideline", query_id, codes, section=section, page=page)

    api.fields = {}
    for t in api._tool_manager.list_tools():
        t.parameters["additionalProperties"] = False
        api.fields[t.name] = set(t.parameters["properties"])
    return api


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--document", type=Path, required=True)
    p.add_argument("--assets", type=Path, required=True)
    p.add_argument("--profile", choices=["e2", "krel"], default="e2")
    a = p.parse_args()
    application(
        Document(Library(a.assets), json.loads(a.document.read_bytes()), profile=a.profile)
    ).run(transport="stdio")
