"""A document owns its cache. A client owns the handles it has seen."""

import copy
import re
from collections import Counter, defaultdict

from jsonschema import Draft202012Validator

from .common import (
    KREL,
    LABELS,
    RULES,
    clause,
    digest,
    enum,
    narrow_compare,
    norm,
    tokens,
    tool,
    words,
)
from .discovery import DESCRIPTIONS, DISCOVERY, browse, codes_in

EDITION = "FY2022 ICD-10-CM"
STR = dict(type="string", minLength=1)
TOOLS = [
    tool(
        "check_rules",
        "Pass a candidate code. Discover the Tabular field types and a source preview. Optional field filters a specific previously known instruction.",
        dict(code=STR, field=enum(*RULES)),
        ["code"],
    ),
    tool(
        "check_dependencies",
        "List direct and inherited instructions separately. Do not infer applicability or a companion from the presence of a rule.",
        dict(code=STR, field=enum(*KREL)),
        ["code"],
    ),
    tool(
        "read_rule",
        "Read an exact instruction group returned to this query.",
        dict(reference=STR),
        ["reference"],
    ),
    tool(
        "search_guideline",
        "Locate an unambiguous inpatient guideline by specific topic words. Returns the section ID and an excerpt, or an ambiguity status.",
        dict(keywords=STR, page={"type": "integer", "minimum": 1}),
        ["keywords"],
    ),
    tool(
        "read_guideline",
        "Read a complete section previously located in this query.",
        dict(section=STR),
        ["section"],
    ),
    tool(
        "compare_codes",
        "One named distinction between two visible alternatives.",
        dict(code=STR, other=STR, axis=enum(*LABELS)),
        ["code", "other", "axis"],
    ),
]
TOOLS.extend(
    tool(name, DESCRIPTIONS[name], dict(fields, page={"type": "integer", "minimum": 1}), list(fields))
    for name, fields in DISCOVERY.items()
)


def short(s, topic=""):
    # Only public guideline and rule previews are shortened. Original text remains retrievable.
    lines = [a.strip() for a in re.split(r"(?<=[.!?])\s+|\n\n+", s) if a.strip()]
    if not lines:
        return ""
    w = set(tokens(topic))
    z = max(lines, key=lambda v: len(w & set(tokens(v))))
    return z if len(z) <= 210 else z[:210]


def result(status, **kw):
    return dict(status=status, **kw)


def focused_guideline(guide, term):
    """Require an unambiguous section. Never expose an arbitrary prefix of a generic search."""
    w = words(term)
    if not w:
        return result("ambiguous_arguments", reason="missing_topic")
    hits = []
    for key, r in guide.items():
        heading = words(r["heading"])
        # Priority by match type. A tie is a request to clarify, not a section ID.
        if w == heading:
            kind = 0
        elif w <= heading:
            kind = 1
        elif any(w <= set(tokens(c)) for c in re.split(r"(?<=[.!?])\s+|\n\n+", r["body"])):
            kind = 2
        else:
            continue
        hits.append((kind, key))
    if not hits:
        return result("no_information", reason="no_coherent_topic")
    best = min(k for k, _ in hits)
    ids = [t for k, t in hits if k == best]
    if len(ids) != 1:
        return result("ambiguous_arguments", reason="multiple_sections", matches=len(ids))
    r = guide[ids[0]]
    item = dict(section=ids[0], heading=r["heading"], pages=r["pages"], excerpt=short(r["body"], term))
    return result(
        "ok",
        source=EDITION + " Guidelines",
        match=["exact_heading", "heading_words", "single_sentence"][best],
        items=[item],
        more=False,
    )


def extract_rows(records, code):
    groups = defaultdict(list)
    for band in ("direct", "inherited", "terms"):
        for row in records[band]:
            text = clause(row)
            if not text:
                continue
            src = row["scope"]
            kind = row["field"]
            groups[(kind, src)].append(
                dict(text=text, **({"character": row["character"]} if row.get("character") else {}))
            )
    for (kind, src), items in groups.items():
        h = "R" + digest([EDITION, code, src, kind, items])[:12]
        yield dict(
            reference=h,
            field=kind,
            source_code=src,
            code=code,
            scope="direct" if norm(src) == code else "ancestor",
            statements=items,
        )


def canonical_name(s):
    return " ".join(sorted(set(tokens(s))))


class Doc:
    def __init__(self, book, guide, backend, view=None):
        self.book = book
        self.guide = guide
        self.backend = backend
        self.view = view or {}
        self.cache = {}
        self.rows = {}
        self.groups = {}
        self.ledger = Counter()
        self.buffers = {}

    def get(self, k):
        if k not in self.rows:
            if k in self.view:
                self.ledger["frozen_source_reads"] += 1
                r = self.view[k]
            else:
                sc = self.backend
                sc.calls = Counter()
                sc.rows = 0
                r = {t: sc.fetch("rules", t, code=k) for t in ["direct", "inherited", "terms"]}
                self.ledger["source_rpc"] += sum(sc.calls.values())
            self.rows[k] = list(extract_rows(r, k))
            for z in self.rows[k]:
                self.groups[z["reference"]] = z
        return self.rows[k]

    def resolve(self, name, a):
        if name in DISCOVERY:
            return browse(self, name, a)
        if name in ("check_rules", "check_dependencies"):
            k = a["code"]
            allowed = RULES if name == "check_rules" else list(KREL)
            groups = [
                g
                for g in self.get(k)
                if g["field"] in allowed and g["field"] == a.get("field", g["field"])
            ]
            if not groups:
                return result("no_information", code=k)
            out = []
            for g in groups:
                vals = g["statements"]
                out.append(
                    dict(
                        **{k: v for k, v in g.items() if k != "statements"},
                        count=len(vals),
                        example=short(vals[0]["text"]),
                        complete=len(vals) == 1
                        and len(vals[0]["text"]) <= 210
                        and "character" not in vals[0],
                    )
                )
            out.sort(key=lambda z: (z["scope"] != "direct", z["field"], z["source_code"]))
            return result(
                "ok",
                source=EDITION + " Tabular",
                items=out,
                applicability="Check scope and clinical conditions in the note. A parent instruction is not automatic permission or evidence of a relationship.",
            )
        if name == "read_rule":
            g = self.groups[a["reference"]]
            return result(
                "ok",
                source=EDITION + " Tabular",
                instruction=g,
                applicability="Conditional. Check the patient facts, scope, and exceptions independently.",
            )
        if name == "compare_codes":
            k, v = a["code"], a["other"]
            z = narrow_compare(k, v, self.book).get(a["axis"])
            if not z:
                return result("no_information")
            return result(
                "ok", reference="T" + digest([k, v, a["axis"]])[:12], source=EDITION + " titles", **z
            )
        if name == "search_guideline":
            if a["page"] != 1:
                return result("invalid_arguments")
            return focused_guideline(self.guide, a["keywords"])
        if name == "read_guideline":
            r = self.guide[a["section"]]
            return result(
                "ok",
                source=EDITION + " Guidelines",
                **{k: r[k] for k in ("section", "heading", "pages", "body")},
            )
        raise ValueError("unknown tool")


class QueryMCP:
    name = "icd-cm-discovery-reference"

    def __init__(self, doc, client, codes):
        self.doc = doc
        self.client = client
        self.codes = {norm(k) for k in codes}
        self.handles = set()
        self.sections = set()
        self.done = set()
        self.pages = set()
        self.entries = set()
        self.returned_codes = set()
        self.permitted_pages = set()
        self.validators = {t["name"]: Draft202012Validator(t["inputSchema"]) for t in TOOLS}

    def dispatch(self, method, params):
        if method == "tools/list":
            return {"tools": TOOLS}
        if method != "tools/call":
            raise ValueError("Expected tools/list or tools/call")
        result = self.call(params["name"], params.get("arguments", {}))
        return dict(isError=False, structuredContent=result)

    def call(self, name, args):
        if (
            not isinstance(name, str)
            or name not in self.validators
            or not self.validators[name].is_valid(args)
        ):
            return result("invalid_arguments")
        a = copy.deepcopy(args)
        doc = self.doc
        if name in DISCOVERY:
            if "term" in a:
                a["term"] = " ".join(a["term"].strip().lower().split())
                if not tokens(a["term"]):
                    return result("ambiguous_arguments")
                if name == "titles" and "*" in a["term"]:
                    return result("invalid_arguments")
            if name == "subterms" and a["entry_id"] not in self.entries:
                return result("invalid_id")
            if "code" in a:
                a["code"] = norm(a["code"].strip().rstrip("-"))
            a.setdefault("page", 1)
            cursor = digest([name, sorted((k, v) for k, v in a.items() if k != "page")])
            if a["page"] > 1 and (cursor, a["page"]) not in self.permitted_pages:
                return result("invalid_arguments")
        for field in ("code", "other"):
            if field not in a:
                continue
            a[field] = norm(a[field].strip())
            if name == "hierarchy":
                if not re.fullmatch("[A-Z][0-9][0-9A-Z]{1,5}", a[field]):
                    return result("invalid_id")
                if a[field] not in self.codes and a[field] not in self.returned_codes:
                    return result("invalid_id")
                if a[field] not in doc.book and not any(k.startswith(a[field]) for k in doc.book):
                    return result("invalid_id")
            elif a[field] not in self.codes or a[field] not in doc.book:
                return result("invalid_id")
        if name == "compare_codes" and a["code"] == a["other"]:
            return result("ambiguous_arguments")
        if name == "read_rule" and a["reference"] not in self.handles:
            return result("invalid_id")
        if name == "read_guideline" and a["section"] not in self.sections:
            return result("invalid_id")
        if name == "search_guideline":
            a["keywords"] = canonical_name(a["keywords"])
            a.setdefault("page", 1)
            if not a["keywords"]:
                return result("ambiguous_arguments")
            if a["page"] > 1 and (a["keywords"], a["page"]) not in self.pages:
                return result("invalid_arguments")
        key = digest([name, sorted(a.items())])
        doc.ledger["requests"] += 1
        if key in self.done:
            doc.ledger["duplicates_blocked"] += 1
            return result("already_queried", receipt=key[:16], executed=False)
        reused = key in doc.cache
        if not reused:
            doc.ledger["executed"] += 1
            try:
                z = doc.resolve(name, a)
            except (ValueError, RuntimeError, KeyError, IndexError, OSError) as exc:
                z = result("search_failed", reason=type(exc).__name__)
            doc.cache[key] = copy.deepcopy(z), self.client
        else:
            doc.ledger["reused"] += 1
        z, first = doc.cache[key]
        self.done.add(key)
        z = copy.deepcopy(z)
        if z["status"] == "ok":
            if name in DISCOVERY:
                self.returned_codes.update(codes_in(z["items"]))
                self.codes.update(k for k in self.returned_codes if k in doc.book)
                self.entries.update(i["entry_id"] for i in z["items"] if "entry_id" in i)
                if z["next_page"]:
                    self.permitted_pages.add((cursor, z["next_page"]))
            if name in ("check_rules", "check_dependencies"):
                self.handles.update(i["reference"] for i in z["items"])
            if name == "search_guideline":
                self.sections.update(i["section"] for i in z["items"])
                if z["more"]:
                    self.pages.add((a["keywords"], a["page"] + 1))
        return dict(
            z,
            receipt=key[:16],
            executed=not reused,
            reused=reused,
            other_query=bool(reused and first != self.client),
        )


def mcp(s, name, **a):
    r = s.dispatch("tools/call", dict(name=name, arguments=a))
    if r["isError"]:
        return result("search_failed")
    return r["structuredContent"]
