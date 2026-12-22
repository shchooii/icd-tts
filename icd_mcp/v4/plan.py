"""Bind full admission context to fixed candidate sets. No access to predictions or labels."""

import time
from collections import Counter
from pathlib import Path

from ..common import enum, norm, obj
from ..verify.verify_server import Invalid, canon
from .server import prepare

HERE = Path(__file__).resolve().parent
PROMPT = (HERE / "prompt.txt").read_text(encoding="utf-8").removesuffix("\n")
LEGEND = (HERE / "legend.txt").read_text(encoding="utf-8").removesuffix("\n")
KREL_PROMPT = PROMPT.replace("ten candidate codes", "candidate codes").replace(
    "this question’s ten candidates", "this question’s supplied candidates"
)
TEXT = dict(type="string", minLength=1)


def question_views(rows, lib, profile):
    """Preserve the original E2 question and entity separately from the MCP concept."""
    if profile not in ("e2", "krel"):
        raise Invalid("invalid_profile")
    views = {}
    for row in rows:
        qid = row["q"]
        if qid in views:
            raise Invalid("duplicate_question")
        ids = [canon(c) for c in row["codes"]]
        if (
            (profile == "e2" and len(ids) != 10)
            or len(ids) != len(set(ids))
            or any(c not in lib.book for c in ids)
        ):
            raise Invalid("invalid_candidate_pool")
        if "titles" in row and row["titles"] != [lib.book[c] for c in ids]:
            raise Invalid("official_title_mismatch")
        if profile == "e2" and not {"question", "entity", "section"} <= row.keys():
            raise Invalid("missing_original_question_fields")
        views[qid] = dict(
            question=row.get("question", row["search"]),
            evidence=row["quotes"],
            section_metadata=row.get("section", ""),
            entity=row.get("entity", row["concept"]),
            candidates={norm(c): lib.book[c] for c in ids},
        )
    return views


def schema(questions):
    spec = {}
    for q, row in questions.items():
        ids = row["candidates"]
        if not ids:
            raise Invalid("empty_grading_question")
        request = obj(
            code=enum(*ids),
            tool=enum("check", "link", "guideline", "titles", "index", "hierarchy"),
            gap=TEXT,
            term=dict(type="string"),
        )
        spec[q] = obj(
            reason=TEXT,
            grades=obj(**{c: enum("Y", "N", "U") for c in ids}),
            requests=dict(type="array", items=request),
        )
    return obj(questions=obj(**spec))


def bind(panel, views, context, profile):
    """Include quotations from all other questions, grade only the current panel."""
    questions = {q: dict(views[q], mcp_fy2022=context[q]) for q in panel}
    others = {
        q: dict(entity=v["entity"], section=v["section_metadata"], evidence=v["evidence"])
        for q, v in views.items()
        if q not in questions
    }
    return dict(
        prompt=PROMPT if profile == "e2" else KREL_PROMPT,
        payload=dict(reference_legend=LEGEND, other_questions=others, questions=questions),
        schema=schema(questions),
    )


def layout(document, lib, profile):
    """Require exact membership of the independently supplied document pool."""
    rows = document["questions"]
    if not document["doc"] or any(row["doc"] != document["doc"] for row in rows):
        raise Invalid("one_document_required")
    views = question_views(rows, lib, profile)
    seen = dict.fromkeys(code for view in views.values() for code in view["candidates"])
    if profile == "krel" and "pool" not in document:
        raise Invalid("missing_original_document_pool")
    pool = [canon(c) for c in document.get("pool", seen)]
    if len(set(pool)) != len(pool) or {norm(c) for c in pool} != set(seen):
        raise Invalid("document_candidate_mismatch")
    grading = [q for q, x in views.items() if x["candidates"]]
    if profile == "e2" and grading and "panels" not in document:
        raise Invalid("missing_original_panels")
    panels = document.get("panels", [grading] if grading else [])
    if (
        any(not isinstance(panel, list) or not panel for panel in panels)
        or [q for panel in panels for q in panel] != grading
    ):
        raise Invalid("incomplete_or_reordered_panels")
    return views, pool, panels


async def build(document, lib, *, profile, ledger=None):
    """One admission per invocation. Host-issued calls are distinct from proposed lookups."""
    start = time.monotonic()
    views, pool, panels = layout(document, lib, profile)
    if not pool:
        return dict(
            doc=document["doc"],
            profile=profile,
            pool=[],
            jobs=[],
            tools={},
            prepare_seconds=time.monotonic() - start,
        )
    api, stats = await prepare(lib, document["questions"], profile=profile, ledger=ledger)
    contexts = {}
    stats["verification_context"] = Counter()
    for q, view in views.items():
        if not view["candidates"]:
            continue
        args = dict(query_id=q)
        reply = await api.call_tool("verification_context", args)
        if reply.is_error:
            raise RuntimeError("verification_context failed")
        data = reply.structured_content
        if (
            data["status"] != "ok"
            or data["automatic_action"] is not False
            or data["query_id"] != q
            or [(norm(k), v) for k, v in data["codes"].items()] != list(view["candidates"].items())
        ):
            raise Invalid("invalid_verification_context")
        evidence = data["evidence"]
        checked = [norm(c) for group in evidence["check"]["assessment"].values() for c in group]
        if Counter(checked) != Counter(view["candidates"].keys()):
            raise Invalid("incomplete_assessment")
        contexts[q] = evidence
        stats["verification_context"].update(calls=1, ok=1)
        if ledger is not None:
            ledger("verification_context", args, data)
    jobs = [bind(panel, views, contexts, profile) for panel in panels]
    return dict(
        doc=document["doc"],
        profile=profile,
        pool=pool,
        jobs=jobs,
        tools=stats,
        prepare_seconds=time.monotonic() - start,
    )
