"""Synthetic isolation and behavior test against a real FY2022 verification subprocess."""

import argparse
import asyncio
import hashlib
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path

from mcp import Client, MCPError, StdioServerParameters

BASE = Path(__file__).resolve().parent
SERVER = BASE / "verify_server.py"
TOOLS = ("index", "check", "compare_codes", "read_rule", "hierarchy", "check_dependencies", "guideline")


def q(qid, name, codes, quote=None):
    return dict(doc="synth-A", q=qid, search=name, concept=name, codes=codes, quotes=[quote or name])


CASES = [
    q("q1", "Hypertensive heart failure", ["I11.0", "I11.9", "I10"]),
    q("q2", "Heart failure", ["I50.9"]),
    q("q3", "Otalgia", ["H92.01", "H92.02", "H92.09"], "Right ear pain."),
    q("q4", "Otalgia", ["H92.01", "H92.02"], "Right and left ear pain."),
    q("q5", "Diabetes mellitus", ["E11.9", "E11.65", "E11.22"]),
    q("q6", "Cholera", ["A00.9", "A00.0"]),
    q("q7", "AbsentSyntheticTerm", ["A00.9"]),
    q("q8", "Hypertension", ["I10", "I11.0", "I11.9"]),
    q("q9", "Depression", ["F32.9", "F32.A"]),
]


def params(path):
    return StdioServerParameters(
        command=sys.executable,
        args=[
            "-B",
            "-u",
            "-m",
            "icd_mcp.verify.verify_server",
            "--assets",
            str(assets),
            "--document",
            str(path),
        ],
        cwd=str(BASE.parents[1]),
        env=dict(
            CUDA_VISIBLE_DEVICES="",
            HF_HUB_OFFLINE="1",
            TRANSFORMERS_OFFLINE="1",
            WANDB_MODE="disabled",
            DO_NOT_TRACK="1",
            TOKENIZERS_PARALLELISM="false",
            PYTHONHASHSEED="0",
            PYTHONDONTWRITEBYTECODE="1",
            LANG="C.UTF-8",
        ),
    )


async def run(file):
    def digest():
        return hashlib.sha256(SERVER.read_bytes()).hexdigest()

    stamp = digest()
    data = dict(
        description="Synthetic verification only",
        server_sha256=stamp,
        documents=1,
        questions=CASES,
        llm=0,
        gpu=0,
        embeddings=0,
        events=[],
    )
    log = data["events"]
    counts = Counter()
    failures = []
    async with Client(params(file), cache=None) as c:
        data["protocol"] = str(c.protocol_version)
        api = (await c.list_tools()).tools
        assert {t.name for t in api} == set(TOOLS)
        data["schemas"] = {
            t.name: dict(description=t.description, input=t.input_schema, output=t.output_schema)
            for t in api
        }
        print("tools/list received", flush=True)

        async def call(test, tool, qid, expect="ok", **kw):
            args = dict(query_id=qid, **kw)
            try:
                res = await c.call_tool(tool, args)
            except MCPError as error:
                if expect != "protocol_error":
                    raise
                res = None
                obj = dict(status="protocol_error", code=error.error.code, detail=error.error.message)
            if res is None:
                pass
            elif res.is_error:
                obj = dict(
                    status="protocol_error",
                    detail=" ".join(getattr(v, "text", "") for v in res.content),
                )
            else:
                obj = res.structured_content
            status = obj["status"]
            result = "reused" if obj.get("reused") else status
            counts[result] += 1
            if result != expect and not (expect == "protocol_error" and result == "invalid_request"):
                failures.append([test, expect, result])
            if status != "protocol_error":
                assert obj["automatic_action"] is False and obj["query_id"] == qid
                for it in obj["items"]:
                    assert it["state"] in {"support", "unknown", "conflict"} and it["title"]
                    assert CASES[int(qid[1:]) - 1]["codes"][it["rank"] - 1] == it["code"]
            log.append(dict(test=test, tool=tool, args=args, result=result, response=obj))
            print(
                test,
                result,
                obj.get("reason"),
                [(x["state"], x["reason"], x["evidence_count"]) for x in obj.get("items", [])],
                flush=True,
            )
            return obj

        a = await call("group_dedup", "check", "q1", codes=["I11.0", "i110", "I11.9"])
        assert len(a["items"]) == 2 and a["items"][0]["state"] == "support"
        b = await call("group_cache", "check", "q1", "reused", codes=["I11.0", "I11.9"])
        assert b["items"] == a["items"]
        await call(
            "document_argument", "check", "q1", "protocol_error", codes=["I11.0"], document="synth-B"
        )
        await call("outside_question_id", "check", "missing", "invalid_request", codes=["I11.0"])
        await call("outside_pool", "check", "q1", "invalid_request", codes=["I50.9"])
        await call("malformed_code", "check", "q1", "invalid_request", codes=["@@"])
        await call("empty_query_batch", "index", "q1", "invalid_request", codes=[])
        await call("absent_term", "index", "q7", "no_information", codes=["A00.9"])
        await call("absent_term_cache", "index", "q7", "reused", codes=["A00.9"])
        a = await call("main_path", "index", "q6", codes=["A00.9"])
        assert a["items"][0]["state"] == "support"
        a = await call("conditional_path", "index", "q9", codes=["F32.9"])
        assert a["items"][0]["state"] == "unknown"
        if a["items"][0]["next_page"]:
            b = await call("next_page", "index", "q9", codes=["F32.9"], page=a["items"][0]["next_page"])
            assert b["items"][0]["evidence"] != a["items"][0]["evidence"]
        else:
            failures.append(["missing_next_page"])
        await call("bad_page", "index", "q9", "invalid_request", codes=["F32.9"], page=9999)
        for qid, source, peer, expected in [
            ("q3", "H92.01", "H92.02", "support"),
            ("q3", "H92.02", "H92.01", "conflict"),
            ("q4", "H92.01", "H92.02", "unknown"),
        ]:
            obj = await call("contrast_" + expected, "compare_codes", qid, code=source, peer=peer)
            if obj["items"][0]["state"] != expected:
                failures.append(["contrast_" + expected])
        await call("same_family", "hierarchy", "q3", code="H92.01", peer="H92.09")
        await call(
            "outside_peer_query",
            "hierarchy",
            "q3",
            "invalid_request",
            code="H92.01",
            peer="H92.09",
            peer_query="other-document",
        )
        for n in ["read_rule", "check_dependencies"]:
            a = await call(n + "_list", n, "q1", code="I11.0")
            if a.get("items") and a["items"][0]["evidence"]:
                ref = a["items"][0]["evidence"][0]["reference"]
                b = await call(n + "_detail", n, "q1", code="I11.0", reference=ref)
                assert all(v["reference"] == ref for v in b["items"][0]["evidence"])
                await call(n + "_mismatched", n, "q1", "invalid_request", code="I10", reference=ref)
            else:
                failures.append([n, "no_reference"])
            await call(n + "_invalid", n, "q1", "invalid_request", code="I11.0", reference="fake")
        await call(
            "cross_query_dep", "check_dependencies", "q1", code="I11.0", peer="I50.9", peer_query="q2"
        )
        a = await call("guideline_list", "guideline", "q5", codes=["E11.9"])
        if a.get("items") and a["items"][0]["evidence"]:
            section = a["items"][0]["evidence"][0]["section"]
            b = await call("guideline_detail", "guideline", "q5", codes=["E11.9"], section=section)
            assert all(e["section"] == section for e in b["items"][0]["evidence"])
        else:
            failures.append(["no_section"])
        await call(
            "bad_section", "guideline", "q5", "invalid_request", codes=["E11.9"], section="invalid"
        )
    assert digest() == stamp
    data.update(counts=dict(total=len(log), **counts), failures=failures)
    print(data["counts"], failures, flush=True)
    if failures:
        raise ValueError("unexpected responses")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--assets", required=True, type=Path)
    assets = parser.parse_args().assets.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "doc.json"
        p.write_text(json.dumps(CASES))
        asyncio.run(run(p))
