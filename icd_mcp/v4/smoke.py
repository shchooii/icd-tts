"""Synthetic quotations only. Exercise both the real MCP API and the review states."""

import argparse
import asyncio
import json
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from jsonschema import ValidationError
from mcp import Client, StdioServerParameters

from ..common import raw
from ..verify.context_tool import Evidence
from ..verify.verify_server import TOOLS, Invalid
from .plan import build, layout
from .run import checked, grade, messages, project
from .score import evaluate
from .server import Admission, Library, application

EXAMPLES = Path(__file__).resolve().parents[2] / "examples" / "mcp"


def assertion(q, text, term, codes, section="HPI"):
    return dict(
        doc="synthetic", q=q, quotes=[text], concept=term, search=term, codes=codes, section=section
    )


async def run(lib):
    rows = [
        assertion("Q1", "Hypertension", "Hypertension", ["I10", "I11.0"]),
        assertion("Q2", "Acute systolic heart failure", "heart failure", ["I50.21", "I50.22"]),
        assertion("Q3", "Diabetes mellitus", "Diabetes mellitus", ["E10.9", "E11.9"]),
        assertion("Q4", "Insulin given temporarily during this admission only", "insulin", ["Z79.4"]),
        assertion("Q5", "No hypertensive heart failure", "Hypertensive heart failure", ["I11.0"]),
        assertion("Q6", "Hypertensive heart failure", "Hypertensive heart failure", ["I11.0"]),
        assertion("Q7", "Systolic heart failure", "heart failure", ["I50.22"]),
        assertion("Q8", "Right ear pain", "Earache", ["H92.01", "H92.02", "H92.09"]),
        assertion("Q9", "unrelated to hypertension", "hypertension", ["I10"]),
        assertion("Q10", "Type 1 diabetes", "type 1 diabetes", ["E10.9"]),
        assertion("Q11", "Diabetes mellitus in father", "diabetes mellitus", ["E11.9"], "FH"),
        assertion("Q12", "Chronic kidney disease", "CKD", ["N18.9"]),
        assertion("Q13", "Cholera", "Cholera", ["A00.9"]),
        assertion("Q14", "heart failure", "Hypertensive heart failure", ["I11.0"]),
        assertion("Q15", "No hypertension", "Hypertension", ["I10"]),
        assertion("Q16", "Long term insulin", "insulin", ["Z79.4"]),
        assertion("Q17", "Type 2 diabetes", "type 2 diabetes", ["E11.9"]),
        assertion("Q18", "Systolic heart failure", "heart failure", ["I50.21"]),
    ]
    obj = Evidence(lib, rows)
    data = {x["q"]: await obj.collect(x) for x in rows}

    def test(*names):
        return Admission({k: data[k] for k in names}, {x["q"]: x for x in rows if x["q"] in names}, lib)

    a = test("Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7", "Q8", "Q13", "Q14")
    api = application(a)
    log = Counter()

    async def run(name, q, c, peer=None):
        args = {"query_id": q}
        if name in ["check", "index", "guideline"]:
            args["codes"] = [c]
        elif name != "verification_context":
            args["code"] = c
        if peer:
            args["peer"] = peer
        packet = await api.call_tool(name, args)
        assert not packet.is_error
        v = packet.structured_content
        log[name] += 1
        if "items" in v:
            assert v["status"] == "ok" and not v["automatic_action"]
            return v["items"][0]
        return v

    x = await run("index", "Q13", "A009")
    assert x["default_for_matched_heading"]
    assert (await run("index", "Q1", "I11.0"))["conditional_paths"] > 0
    assert (await run("check", "Q5", "I11.0"))["assessment"] == "context_review"
    assert (await run("check", "Q6", "I11.0"))["assessment"] == "direct_phrase"
    assert not (await run("check", "Q14", "I11.0"))["direct_quote_link"]
    tree = await run("hierarchy", "Q2", "I50.21", "I50.22")
    assert tree["forks"][0]["common_ancestor"]["code"] == "I50.2"
    assert (await run("hierarchy", "Q7", "I50.22", "I50.21"))["forks"][0]["alternatives"][0][
        "query_ids"
    ] == ["Q2"]
    axis = (await run("compare_codes", "Q2", "I50.21", "I50.22"))["comparisons"][0]["axes"][0]
    assert axis["signal"] == "one_sided_text_match" and axis["still_needed"]["I50.22"] == ["Chronic"]
    other = (await run("compare_codes", "Q7", "I50.22", "I50.21"))["comparisons"][0]
    assert (
        other["scope"] == "document_review_only"
        and other["axes"][0]["conditions"]["I50.21"][0]["state"] == "other_question_only"
    )
    assert (await run("compare_codes", "Q2", "I50.21", "I10"))["status"] == "invalid_request"
    deps = await run("check_dependencies", "Q1", "I11.0")
    assert any("Q2" in peer["query_ids"] for link in deps["outgoing"] for peer in link["peers"])
    assert any(
        "Q1" in peer["query_ids"]
        for link in (await run("check_dependencies", "Q2", "I50.21"))["incoming"]
        for peer in link["peers"]
    )
    exc = await run("read_rule", "Q3", "E10.9")
    assert any(x["field"] == "excludes1" and x["exception_review"] for x in exc["outgoing"])
    guide = await run("guideline", "Q3", "E11.9")
    assert "I.C.4.A.2" in guide["rule_assessment"]["source_sections"]
    assert (await run("verification_context", "Q1", None))["status"] == "ok"
    assert (await run("check", "Q1", "I50.21"))["reason"] == "outside_question"
    assert (await run("check", "other-doc", "I50.21"))["reason"] == "invalid_question"
    assert (await run("check", "Q6", "I11.0")) == (await run("check", "Q6", "I11.0"))
    assert set(log) == set(TOOLS) | {"verification_context"}

    def states(*q):
        return {r["state"] for r in test(*q).policy.ready}

    assert states("Q3", "Q4") == {"conditional_default", "temporary_exception_review"}
    assert states("Q10") == {"type_already_stated"}
    assert states("Q11") == {"context_review"}
    assert states("Q10", "Q17") == {"conflicting_type"}
    assert states("Q3", "Q16") == {"conditional_default", "ongoing_use_review"}
    assert states("Q3", "Q4", "Q16") == {"conditional_default", "conflicting_duration"}
    assert states("Q1", "Q2") == {"conditional_combination"}
    assert states("Q1", "Q2", "Q9") == {"unrelated_exception_review"}
    assert states("Q2", "Q15") == {"context_review"}
    assert states("Q2") == set()
    assert test("Q1", "Q2", "Q12").policy.ready[0]["targets"] == ["I13", "I50", "N18"]
    assert test("Q1").rules.view("check_dependencies", "Q1", "I11.0")["outgoing"] == []
    try:
        Admission(data, {x["q"]: dict(x, doc=x["q"]) for x in rows}, lib)
    except ValueError:
        pass
    else:
        raise AssertionError("Cross document queries permitted")
    print(raw(dict(tests="passed", tools=log, scenarios=len(rows))))


class Scripted:
    """Grade the last candidate in a fictional panel after a schema error."""

    def __init__(self):
        self.calls = 0

    def infer(self, messages, schema, mode):
        self.calls += 1
        questions = json.loads(messages[1]["content"])["questions"]
        parsed = dict(questions={})
        for q, view in questions.items():
            ids = list(view["candidates"])
            parsed["questions"][q] = dict(
                reason="Synthetic validation", grades={c: "N" for c in ids}, requests=[]
            )
            if len(ids) == 50:
                parsed["questions"][q]["grades"][ids[-1]] = "Y"
                if self.calls == 1:
                    del parsed["questions"][q]["grades"][ids[0]]
        return dict(
            status="ok",
            decoding=mode,
            parsed=parsed,
            calls=0,
            input_tokens=0,
            output_tokens=0,
            thinking_tokens=0,
            cached_tokens=0,
            seconds=0,
        )


async def krel(lib):
    example = json.loads((EXAMPLES / "v4.json").read_bytes())
    narrow = await build(example, lib, profile="krel")
    first = narrow["jobs"][0]
    assert narrow["tools"]["verification_context"]["calls"] == 5
    assert set(first["payload"]["other_questions"]) == {"Q3", "Q4", "Q5"}
    assert "candidates" not in first["payload"]["other_questions"]["Q3"]
    assert set(first["schema"]["properties"]["questions"]["properties"]) == {"Q1", "Q2"}
    assert "conditional_combination" in raw(first["payload"]["questions"]["Q1"]["mcp_fy2022"])
    assert "temporary_exception_review" in raw(narrow["jobs"][1]["payload"])
    fake = Scripted().infer(messages(first), first["schema"], "greedy")["parsed"]
    fake["questions"]["Q1"]["grades"]["N189"] = "Y"
    try:
        project(first, fake)
    except ValidationError:
        pass
    else:
        raise AssertionError("A code from another question was accepted")
    for change in [
        dict(pool=example["pool"][:-1]),
        dict(pool=example["pool"] + ["I10"]),
        dict(panels=[["Q1"]]),
        dict(doc="another"),
    ]:
        try:
            layout(dict(example, **change), lib, "krel")
        except Invalid:
            pass
        else:
            raise AssertionError("Invalid pool or panel accepted")
    heads = {}
    for code in lib.book:
        heads.setdefault(code[:3], code)
    pool = list(heads.values())[:49] + ["M25.561"]
    assert len(set(pool)) == 50
    q = assertion("Q1", "Right knee pain", "pain in right knee", pool)
    context = assertion("Q2", "Follow-up of knee pain", "knee pain", [])
    wide = await build(dict(doc="synthetic", pool=pool, questions=[q, context]), lib, profile="krel")
    payload = wide["jobs"][0]["payload"]
    assert list(payload["questions"]["Q1"]["candidates"]) == [c.replace(".", "") for c in pool]
    assert "Q2" in payload["other_questions"]
    empty = await build(dict(doc="empty", pool=[], questions=[]), lib, profile="krel")
    assert empty["tools"] == {} and not empty["jobs"]
    with TemporaryDirectory() as tmp:
        destination = Path(tmp) / "mock"
        totals = grade([wide, empty], destination, Scripted)
        results = checked(destination, "results")
        assert totals["retries"] == 1 and totals["unresolved"] == 0 and totals["model_tool_calls"] == 0
        assert results[0]["submitted"] == ["M25.561"] and results[1]["submitted"] == []
        report = evaluate(
            {r["doc"]: r for r in results},
            {"synthetic": ["M25561"], "empty": ["I10"]},
            {"synthetic": ["M25562"], "empty": []},
            {"left": ["synthetic"], "right": ["empty"]},
            targets={"misses": {"synthetic": ["M25561"]}},
        )
        combined = report["all"]
        metrics = combined["metrics"]["MCP"]
        assert metrics["tp"] == 1 and metrics["fn"] == 1 and metrics["fp"] == 0
        assert combined["coverage"]["recovered"] == combined["recovery"]["misses"]["recovered"] == 1
        assert combined["changes"]["baseline"]["fp_removed"] == 1
        assert combined["changes"]["baseline"]["delta"] == metrics["f1"]
        assert checked(destination, "results") == results
        (destination / "results.json").write_text("[]")
        try:
            checked(destination, "results")
        except ValueError:
            pass
        else:
            raise AssertionError("Changed result accepted")
        grade(
            [empty],
            Path(tmp) / "empty",
            lambda: (_ for _ in ()).throw(AssertionError("Unexpected engine")),
        )
    print(
        "KREL OK, 50/50, cross-panel links, no cross-question submission, empty document, schema retry"
    )


async def stdio(root):
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-B",
            "-m",
            "icd_mcp.v4.server",
            "--assets",
            str(root),
            "--document",
            str(EXAMPLES / "questions.json"),
            "--profile",
            "krel",
        ],
        cwd=str(EXAMPLES.parents[1]),
        env={"CUDA_VISIBLE_DEVICES": "", "PYTHONHASHSEED": "0", "LANG": "C.UTF-8"},
    )
    async with Client(params, cache=None) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert names == set(TOOLS) | {"verification_context"}
        for name in sorted(names):
            args = {"query_id": "Q1"}
            if name in ("index", "check", "guideline"):
                args.update(codes=["M25.561"])
            elif name != "verification_context":
                args.update(code="M25.561")
            reply = await client.call_tool(name, args)
            assert not reply.is_error and reply.structured_content["status"] == "ok"
            assert reply.structured_content["automatic_action"] is False
    print("v4 stdio OK, 8 tools")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--stdio", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run tests without -O")
    root = args.assets.resolve()
    lib = Library(root)
    await run(lib)
    await krel(lib)
    if args.stdio:
        await stdio(root)


if __name__ == "__main__":
    asyncio.run(main())
