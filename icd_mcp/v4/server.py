"""Question-scoped access to all linked evidence within one admission. FY2022 only."""

import argparse
import asyncio
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..common import raw
from ..verify.context_tool import Evidence
from ..verify.verify_server import Invalid, ScopedServer, canon
from ..verify.verify_server import Library as BaseLibrary
from .distinctions import Distinctions, branches
from .guide import Guidelines
from .policy import Policy
from .rules import RuleLinks
from .terms import Terms


class Library(BaseLibrary):
    """Reuse only public FY2022 sources between admissions."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        super().__init__(self.root)
        self.branches = branches(self.pair)


class Admission:
    def __init__(self, data, questions, lib):
        if (
            not data
            or list(data) != list(questions)
            or len({x["doc"] for x in questions.values()}) != 1
        ):
            raise ValueError("single complete document required")
        for q, v in questions.items():
            if q != v["q"] or data[q]["codes"] != v["codes"] or not v["quotes"]:
                raise ValueError("invalid binding")
        self.data = data
        self.qs = questions
        self.terms = Terms(data, questions, lib.root)
        self.axes = Distinctions(data, questions, lib)
        self.guide = Guidelines(data, lib.root)
        self.rules = RuleLinks(data, lib.root)
        self.policy = Policy(questions, self.axes, lib.root)
        self.cache = {}

    def term(self, t, q, c):
        if (t, q, c) not in self.cache:
            self.cache[t, q, c] = self.terms.view(t, q, c)
        return self.cache[t, q, c]

    def check(self, q, c):
        result = dict(self.term("check", q, c))
        idx = self.term("index", q, c)
        unresolved = []
        observed = []
        generic = []
        for name, (rx, question) in self.axes.table["axes"].items():
            for m in rx.finditer(result["title"]):
                x = self.axes.attr(q, name, m.group())
                finding = dict(axis=name, question=question, **x)
                if x["state"] == "generic_label":
                    generic.append(finding)
                elif x["state"] == "quoted_value":
                    observed.append(finding)
                else:
                    unresolved.append(finding)
        if not result["valid"]:
            state = result["validity"]
        elif result["review_flags"] or any(self.axes.flags[q]):
            state = "context_review"
        elif result["direct_quote_link"]:
            state = "direct_phrase"
        elif unresolved:
            state = "verify_modifier"
        elif result["reason"] == "inherited_phrase_only":
            state = "ancestor_only"
        elif idx["default_for_matched_heading"] and result["query_mentions"]:
            state = "conditional_default"
        elif result["clinical_link"] == "query_only":
            state = "query_only"
        else:
            state = "unresolved"
        result.update(
            assessment=state,
            unverified_attributes=unresolved,
            quoted_attributes=observed,
            unspecified_or_generic=generic,
            needs_detail=state != "direct_phrase" or bool(unresolved),
            review_in_other_queries={
                "direct_quote": [
                    p
                    for p in self.axes.positions[c]
                    if p != q and self.term("check", p, c)["direct_quote_link"]
                ]
            },
            lexical_scope="Official terms and qualifiers only. Check assertion and context before assigning.",
            index_default_for_heading=idx["default_for_matched_heading"],
        )
        return result

    def verify_links(self, t, q, c):
        x = self.rules.view(t, q, c)
        for key in ["outgoing", "incoming", "unresolved", "qualifier_mismatch"]:
            for link in x[key]:
                for peer in link.get("peers", []):
                    hits = {}
                    for p in peer["query_ids"]:
                        term = self.term("check", p, peer["code"])
                        heading = self.term("index", p, peer["code"])
                        if term["direct_quote_link"]:
                            h = "official_phrase"
                        elif heading["default_for_matched_heading"] and term["query_mentions"]:
                            h = "main_term"
                        else:
                            continue
                        hits[p] = dict(
                            source=h, caution=bool(term["review_flags"] or any(self.axes.flags[p]))
                        )
                    peer["independent_text_links"] = hits
                    peer["evidence_level"] = "review_linked_text" if hits else "candidate_only"
                if link["field"] == "excludes1":
                    link["exception_review"] = (
                        "I.A.12.A: check unrelated conditions and ambiguity before treating as conflict."
                    )
                if link["field"] == "excludes2":
                    link["exception_review"] = "I.A.12.B: no automatic exclusion."
        return x

    def detail(self, t, q, c, peer=None):
        if t == "index":
            return self.term(t, q, c)
        if t == "check":
            return self.check(q, c)
        if t in ("hierarchy", "compare_codes"):
            return self.axes.view(t, q, c, peer)
        if t in ("read_rule", "check_dependencies"):
            return self.verify_links(t, q, c)
        if t == "guideline":
            x = self.guide.view(q, c)
            rules = self.policy.assess(
                q, c, self.term("index", q, c), self.term("check", q, c), self.rules
            )
            x.update(
                rule_assessment=rules,
                rule_state="conditional_review" if rules["checks"] else "no_encoded_trigger",
            )
            return x
        raise ValueError("unknown tool")

    def call(self, t, q, codes, peer=None):
        if q not in self.data:
            return dict(status="invalid_request", reason="invalid_question")
        try:
            ids = list(dict.fromkeys(canon(c) for c in codes))
            if not ids or not set(ids) <= set(self.data[q]["codes"]):
                raise Invalid("outside_question")
            if peer is not None:
                peer = canon(peer)
                if peer not in self.axes.positions or any(p == peer or p[:3] != peer[:3] for p in ids):
                    raise Invalid("invalid_document_peer")
        except Invalid as exc:
            return dict(status="invalid_request", reason=str(exc))
        items = [self.detail(t, q, c, peer) for c in ids]
        return dict(
            status="ok",
            version="FY2022",
            tool=t,
            query_id=q,
            automatic_action=False,
            items=items,
            query=dict(
                concept=self.qs[q]["concept"], search=self.qs[q]["search"], quotes=self.qs[q]["quotes"]
            ),
        )

    def brief(self, q):
        h, comp = self.axes.brief(q)
        check = self.terms.brief("check", q)
        groups = defaultdict(list)
        specific = defaultdict(list)
        for c in self.data[q]["codes"]:
            x = self.check(q, c)
            groups[x["assessment"]].append(c)
            for a in x["unverified_attributes"]:
                # Preserve attributes shared by all local siblings too.
                if not any(
                    c in codes and a["value"] in label
                    for states in comp.values()
                    for label, codes in states.items()
                ):
                    specific[a["value"]].append(c)
        if specific:
            check["also_verify"] = dict(specific)
        check["assessment"] = dict(groups)
        g = self.guide.brief(q)
        tests = self.policy.brief(q)
        if tests:
            g["conditional_checks"] = tests
        data = dict(
            index=self.terms.brief("index", q),
            check=check,
            hierarchy=h,
            compare_codes=comp,
            read_rule=self.rules.brief("read_rule", q),
            check_dependencies=self.rules.brief("check_dependencies", q),
            guideline=g,
        )
        # A candidate-only target is not independently documented.
        for tool in ("read_rule", "check_dependencies"):
            if not data[tool]:
                continue
            peers = set(re.findall(r"([A-Z][0-9][A-Z0-9](?:\.[A-Z0-9]+)?)@", raw(data[tool])))
            links = {}
            for c in sorted(peers):
                for p in self.axes.positions.get(c, []):
                    if p == q:
                        continue
                    hit = self.term("check", p, c)
                    if hit["direct_quote_link"]:
                        links.setdefault(c, {})[p] = (
                            "context_review"
                            if hit["review_flags"] or any(self.axes.flags[p])
                            else "official_phrase"
                        )
                    elif (
                        hit["query_mentions"]
                        and self.term("index", p, c)["default_for_matched_heading"]
                    ):
                        links.setdefault(c, {})[p] = "main_term_review"
            if links:
                data[tool]["peer_text_links_for_review"] = links
        return {k: v for k, v in data.items() if v}


def application(doc):
    api = ScopedServer(
        "FY2022 document-aware ICD evidence",
        version="4.0.0",
        log_level="WARNING",
        instructions="Look up verification evidence in a single bound admission. Cross-query peers are candidates. A clinical claim requires patient evidence. Unknown does not reject. Only submit a question candidate through the separate verifier.",
    )

    @api.tool()
    async def index(query_id: str, codes: list[str]) -> dict[str, Any]:
        """Separate printed main-term defaults, lexical matches, qualified paths, scope, and matching phrase locations."""
        return doc.call("index", query_id, codes)

    @api.tool()
    async def check(query_id: str, codes: list[str]) -> dict[str, Any]:
        """Check FY2022 billability, title, inclusion and ancestor terms, question and quotation links, missing details and assertion cues."""
        return doc.call("check", query_id, codes)

    @api.tool()
    async def hierarchy(query_id: str, code: str, peer: str | None = None) -> dict[str, Any]:
        """Show exact branch, common ancestors, siblings, specificity attributes and other questions. Optional peer must be in the same document and family."""
        return doc.call("hierarchy", query_id, [code], peer)

    @api.tool()
    async def compare_codes(query_id: str, code: str, peer: str | None = None) -> dict[str, Any]:
        """Contrast each alternative with the cited phrases, identify unresolved attributes and competing cues. References are numbered from 1."""
        return doc.call("compare_codes", query_id, [code], peer)

    @api.tool()
    async def read_rule(query_id: str, code: str) -> dict[str, Any]:
        """Review tabular conditions, exceptions, Excludes1 vs Excludes2, printed scope and both link directions across this admission."""
        return doc.call("read_rule", query_id, [code])

    @api.tool()
    async def check_dependencies(query_id: str, code: str) -> dict[str, Any]:
        """Read source, direction, targets and qualifying text. Separate candidate-only links from independent phrase evidence in other questions."""
        return doc.call("check_dependencies", query_id, [code])

    @api.tool()
    async def guideline(query_id: str, codes: list[str]) -> dict[str, Any]:
        """Review applicable guideline excerpts, deterministic trigger checks and exceptions. Codes mentioned for context do not expand the pool."""
        return doc.call("guideline", query_id, codes)

    @api.tool()
    async def verification_context(query_id: str) -> dict[str, Any]:
        """Group all seven checks for one question in a single admission. Resolve references with the detailed tools."""
        if query_id not in doc.data:
            return dict(status="invalid_request", reason="invalid_question")
        return dict(
            status="ok",
            query_id=query_id,
            edition="FY2022",
            automatic_action=False,
            codes={c: doc.axes.tree.titles[c] for c in doc.data[query_id]["codes"]},
            evidence=doc.brief(query_id),
        )

    api.fields = {}
    for t in api._tool_manager.list_tools():
        t.parameters["additionalProperties"] = False
        api.fields[t.name] = set(t.parameters["properties"])
    return api


async def prepare(lib, rows, *, profile="e2", ledger=None):
    """Read all pages and details before building a single document's evidence."""
    if not rows or len({x["doc"] for x in rows}) != 1:
        raise Invalid("one_document_required")
    # A saved question may have no code in the document's final shortlist.
    # Its actual evidence can still clarify other questions in the admission.
    bound = [r for r in rows if r["codes"]] if profile == "krel" else rows
    source = Evidence(lib, bound, ledger, profile=profile)
    questions = {}
    for row in rows:
        q = row["q"]
        section = row.get("section", "")
        if not isinstance(section, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", q):
            raise Invalid("invalid_section_or_question_id")
        if q in questions:
            raise Invalid("duplicate_question")
        if row["codes"]:
            questions[q] = dict(source.doc.entries[q], section=section)
        else:
            if (
                not isinstance(row["quotes"], list)
                or not row["quotes"]
                or not all(
                    isinstance(s, str) and s.strip()
                    for s in [row["search"], row["concept"], *row["quotes"]]
                )
            ):
                raise Invalid("missing_evidence")
            questions[q] = {k: row[k] for k in ("doc", "q", "concept", "search", "quotes", "codes")}
            questions[q]["section"] = section
    data = {
        q: await source.collect(row) if row["codes"] else dict(codes=[], by={}, pairs=[])
        for q, row in questions.items()
    }
    return application(Admission(data, questions, lib)), source.summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", required=True, type=Path)
    parser.add_argument("--document", required=True, type=Path)
    parser.add_argument("--profile", choices=["e2", "krel"], default="e2")
    args = parser.parse_args()
    rows = json.loads(args.document.read_bytes())
    api, _ = asyncio.run(prepare(Library(args.assets), rows, profile=args.profile))
    api.run(transport="stdio")


if __name__ == "__main__":
    main()
