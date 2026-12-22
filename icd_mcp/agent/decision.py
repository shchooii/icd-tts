"""Isolated prompt and MCP adapter. Decision prompts for the local structured decoder.
No training, scoring, model launch, dataset reads, or network transport here.
"""

import json
import time
from collections import Counter
from copy import deepcopy
from pathlib import Path

from ..common import charge, digest, enum, obj, raw
from ..discovery import DISCOVERY, codes_in
from ..doc_mcp import Doc, QueryMCP, mcp
from .inputs import canonical, key, packet
from .shortlist import compress, group_codes, shortlist, sources

HERE = Path(__file__).parent
NOTES = json.loads((HERE / "tools.json").read_text())
HEAD, *PARTS = (HERE / "instructions.md").read_text().split("\n# ")
STAGES = dict(p.strip().split("\n", 1) for p in PARTS)
ROUTE = (HERE / "route.md").read_text()
TEXT = {"type": "string", "minLength": 1}
HANDLES = {
    "subterms": ("entry_id", "entries"),
    "read_rule": ("reference", "handles"),
    "read_guideline": ("section", "sections"),
}


def array(schema, required=False):
    return {"type": "array", "items": schema, "minItems": int(required)}


def menu(client):
    """Render the server's schema and the matching use/skip instructions together."""
    actual = client.dispatch("tools/list", {})["tools"]
    if {r["name"] for r in actual} != set(NOTES):
        raise ValueError("Tool list changed. Reconcile the prompt with the server.")
    items = []
    for tool in actual:
        name = tool["name"]
        schema = deepcopy(tool["inputSchema"])
        if "code" in schema["properties"]:
            values = sorted(client.codes | (client.returned_codes if name == "hierarchy" else set()))
            if not values or (name == "compare_codes" and len(values) < 2):
                continue
            schema["properties"]["code"] = enum(*values)
            if "other" in schema["properties"]:
                schema["properties"]["other"] = enum(*sorted(client.codes))
        if name in HANDLES:
            field, store = HANDLES[name]
            values = sorted(getattr(client, store))
            if not values:
                continue
            schema["properties"][field] = enum(*values)
        # Model starts with an ID, never has to guess a Tabular field.
        if name in ("check_rules", "check_dependencies"):
            schema["properties"].pop("field", None)
        if (name in DISCOVERY and not client.permitted_pages) or name == "search_guideline":
            schema["properties"].pop("page", None)
        items.append(dict(name=name, **NOTES[name], inputSchema=schema))
    return items


def render(tools):
    display = deepcopy(tools)
    for t in display:
        args = t["inputSchema"]["properties"]
        for k in ("code", "other"):
            if k in args:
                args[k] = {
                    "type": "string",
                    "description": "Use an ICD ID from candidate_titles. An alphabetical entry_id is only for subterms.",
                }
    return raw(display)


def schema(tools, qids, ids, allowed, history, incoming):
    q = array(enum(*qids), True)
    ev = array(enum(*ids), True)
    chosen = obj(code=enum(*allowed) if allowed else TEXT, queries=q, evidence=ev)
    findings = {}
    for row in history:
        outcomes = ["supports", "changes", "not_applicable", "unresolved"]
        if row["result"]["status"] != "ok":
            outcomes = ["unresolved"]
        findings[row["id"]] = obj(use=enum(*outcomes), reason=TEXT)
    gap = (
        obj(queries=q, question=TEXT, alternatives=array(enum(*allowed)))
        if incoming is None
        else obj(queries=q, question=TEXT)
    )
    judge = obj(
        action=enum("decide"),
        selected=array(chosen) if allowed else {"const": []},
        unresolved=array(gap),
    )
    if findings:
        judge["properties"]["effects"] = obj(**findings)
        judge["required"].append("effects")
    if incoming is not None:
        judge["properties"]["set_review"] = TEXT
        judge["required"].append("set_review")
    if not tools:
        return judge
    rows = [
        obj(tool=enum(t["name"]), arguments=t["inputSchema"], need=TEXT, queries=q, evidence=ev)
        for t in tools
    ]
    ready = obj(
        action=enum("ready"),
        basis=enum("settled", "clinical_fact_missing", "sources_exhausted"),
        reason=TEXT,
    )
    return {"anyOf": [obj(action=enum("lookup"), requests=array({"anyOf": rows}, True)), ready]}


class Stage:
    """One query group or the single admission review. No cross-admission state."""

    def __init__(self, adm, qid=None):
        self.adm = adm
        self.tag = qid or "merge"
        self.kind = "query" if qid else "merge"
        self.qids = [qid] if qid else list(adm.groups)
        self.options = {c: adm.titles[c] for q in self.qids for c in adm.groups[q]["ranked"]}
        if not qid:
            assert adm.reviews is not None and all(t.answer is not None for t in adm.reviews)
            self.reviewed = {c: v for t in adm.reviews for c, v in t.answer["reviews"].items()}
            assert set(self.reviewed) == {c for st in adm.queries for c in shortlist(st)}
            self.options = {
                c: adm.book[c] for c, v in self.reviewed.items() if v["verdict"] != "reject"
            }
        self.client = QueryMCP(adm.doc, self.tag, self.options)
        self.available = adm.arm == "D"
        self.history = []
        self.closed = {}
        self.events = []
        self.routing = []
        self.by_role = {"route": Counter(), "judge": Counter()}
        self.usage = Counter()
        self.flags = Counter()
        self.answer = None
        self.incoming = None
        self.issues = []
        self.ids = list(dict.fromkeys(v for q in self.qids for v in adm.spans[q]))
        if not qid:
            assert all(st.answer is not None for st in adm.queries)
            self.incoming = sorted({r["code"] for st in adm.queries for r in st.answer["selected"]})
            for st in adm.queries:
                for field in ("handles", "entries", "sections"):
                    getattr(self.client, field).update(getattr(st.client, field))
            self.client.codes.update(self.options)

    def packet(self):
        adm = self.adm
        tools = menu(self.client) if self.available else []
        out = schema(tools, self.qids, self.ids, sorted(self.options), self.history, self.incoming)
        system = HEAD + "\n" + STAGES[self.kind]
        if tools:
            system += "\nAvailable MCP operations and argument schemas\n" + render(tools) + "\n" + ROUTE
        else:
            system += (
                "\nMake the decision now. Return action decide. In selected give each supported eligible "
                "code once with exact query and note evidence IDs. An empty list is valid. Never include "
                "unsupported alternatives. Report only concrete outstanding issues in unresolved."
            )
            if self.incoming is None:
                system += (
                    "\nFor a concrete unresolved issue list the plausible eligible alternatives in "
                    "unresolved[].alternatives. Do not carry forward generic, unsupported or rejected "
                    "options. Every selected or held code will be checked separately."
                )
            if not self.options:
                system += "\nNo eligible candidates remain. Return an empty selected list and explain the outcome."
            if self.history:
                system += (
                    "\nRead each request and result together. In effects, account for each new reference "
                    "ID with its applicability to your decision and a short factual reason. Cite the original "
                    "note separately. A missing source cannot compel a change."
                )
            if self.incoming is not None:
                system += (
                    "\nIn set_review explain differences from the provisional union, or why it stands."
                )
        data = dict(
            note=adm.note,
            groups={q: adm.groups[q] for q in self.qids},
            candidate_titles=self.options,
            requests_and_results=self.history,
        )
        if self.incoming is not None:
            data["groups"] = {q: compress(adm.groups[q]) for q in self.qids}
            data.update(
                query_decisions={st.tag: st.answer for st in adm.queries},
                prior_references=[r for st in adm.queries for r in sources(st)],
                candidate_reviews=self.reviewed,
                provisional_union=self.incoming,
            )
        if tools:
            questions = [x["open_question"] for x in data["groups"].values() if x.get("open_question")]
            for answer in data.get("query_decisions", {}).values():
                questions.extend(r["question"] for r in answer["unresolved"])
            if questions:
                data["questions_to_check_against_current_results"] = questions
            data["task"] = (
                "Inspect the current query or admission for any remaining ICD source question. Select lookup with precise arguments if needed, else ready. Consult any supplied open_question and unresolved entries."
            )
        return [{"role": "system", "content": system}, {"role": "user", "content": raw(data)}], out

    def advance(self, events):
        self.events.append(digest(events))
        self.usage.update(charge(events))
        self.by_role["route" if self.available else "judge"].update(charge(events))
        ev = events[-1]
        if ev["status"] != "ok":
            # Do not treat a malformed/overlength result as a correct no-tool decision.
            self.flags[ev["status"]] += 1
            if self.available:
                self.flags["route_failure"] += 1
                self.available = False
                return
            self.answer = dict(
                action="technical_failure", selected=[], unresolved=[], error=ev["status"]
            )
            if self.kind == "merge":
                by_code = {}
                for st in self.adm.queries:
                    for item in st.answer["selected"]:
                        by_code.setdefault(item["code"], item)
                self.answer["selected"] = list(by_code.values())
            return
        p = ev["parsed"]
        if self.available:
            self.routing.append(p)
            if p["action"] == "ready":
                self.available = False
                return
        if p["action"] == "decide":
            assert not self.available
            assert all(t["code"] in self.options for t in p["selected"])
            self.answer = p
            self.flags["duplicate_selection"] += len(p["selected"]) - len(
                {x["code"] for x in p["selected"]}
            )
            return
        assert self.available and p["action"] == "lookup"
        progress = False
        for req in p["requests"]:
            name = req["tool"]
            args = canonical(name, req["arguments"])
            sig = key(name, args)
            if sig in self.closed:
                self.flags["duplicate_suppressed"] += 1
                continue
            rid = f"{self.tag}.R{len(self.history) + 1}"
            self.closed[sig] = rid
            before = time.monotonic()
            result = mcp(self.client, name, **args)
            elapsed = time.monotonic() - before
            self.usage["tool_calls"] += 1
            self.usage["tool_seconds"] += elapsed
            self.usage["executed"] += int(result.get("executed", False))
            self.usage["reused"] += int(result.get("reused", False))
            self.usage["usable"] += int(result["status"] == "ok")
            self.usage["tool_" + result["status"]] += 1
            extra = []
            if result["status"] == "ok" and name in DISCOVERY:
                for c in sorted(set(codes_in(result["items"]))):
                    if c in self.adm.book and c not in self.options:
                        self.options[c] = self.adm.book[c]
                        extra.append(c)
            self.history.append(dict(id=rid, request=req, result=result, newly_eligible=extra))
            progress = True
        if not progress:
            # Natural stop for a batch containing only already closed requests.
            self.available = False
            self.flags["closed_requests_only"] += 1

    def export(self):
        return dict(
            tag=self.tag,
            steps=self.events,
            model=self.usage,
            flags=self.flags,
            routing=self.routing,
            role_cost=self.by_role,
            choice=self.answer,
            history=self.history,
            available_codes=list(self.options),
        )


class Admission:
    def __init__(self, note, rows, book, guide, backend, arm, *, profile="original"):
        if profile not in ("original", "krel"):
            raise ValueError("Unknown candidate profile")
        assert arm in ("B", "D") and rows
        self.arm = arm
        self.doc = Doc(book, guide, backend)
        self.book = book
        self.groups = {}
        self.titles = {}
        self.spans = {}
        for n, query in enumerate(rows, 1):
            qid = f"Q{n}"
            base, ids = packet(note, query, book, profile=profile)
            self.note = base["note"]
            for ref in base["citations"]:
                ref["id"] = qid + "." + ref["id"]
            self.groups[qid] = dict(
                query=base["query"], citations=base["citations"], ranked=list(base["ranked"])
            )
            self.spans[qid] = [qid + "." + i if i.startswith("E") else i for i in ids]
            self.titles.update(base["ranked"])
        self.queries = [Stage(self, q) for q in self.groups]
        self.final = None
        self.reviews = None

    def review(self):
        assert self.reviews is None and all(q.answer is not None for q in self.queries)
        self.reviews = group_codes(self)
        return self.reviews

    def merge(self):
        assert self.final is None and all(q.answer is not None for q in self.queries)
        self.final = Stage(self)
        assert set(self.final.options) <= set(self.final.reviewed)
        return self.final

    def result(self):
        assert self.final.answer is not None
        submitted = sorted({z["code"] for z in self.final.answer["selected"]})
        pool = sorted(set(self.final.options).union(*(set(q.options) for q in self.queries)))
        assert set(submitted) <= set(self.final.options)
        assert set(submitted) <= set(pool)
        assert self.arm == "D" or set(pool) == set(self.titles)
        return dict(
            arm=self.arm,
            query_steps=[q.export() for q in self.queries],
            review_steps=[r.export() for r in self.reviews],
            merge_step=self.final.export(),
            union=self.final.incoming,
            pred=submitted,
            pool=pool,
            backend=self.doc.ledger,
        )
