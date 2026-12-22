"""CPU-only checks using official reference files and fictional examples."""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import Client, StdioServerParameters

from .agent.run import review
from .backend import ReferenceLibrary
from .doc_mcp import TOOLS, QueryMCP
from .verify.verify_server import Document, Invalid, Library

PROJECT = Path(__file__).resolve().parents[1]
EXAMPLES = PROJECT / "examples" / "mcp"


def parameters(module, root, *extra):
    return StdioServerParameters(
        command=sys.executable,
        args=["-B", "-m", module, "--assets", str(root), *map(str, extra)],
        cwd=str(PROJECT),
        env=dict(CUDA_VISIBLE_DEVICES="", PYTHONHASHSEED="0", LANG="C.UTF-8"),
    )


async def discovery(root):
    params = parameters("icd_mcp.server", root, "--candidates", EXAMPLES / "codes.json")
    async with Client(params, cache=None) as client:
        listing = {t.name for t in (await client.list_tools()).tools}
        assert listing == {t["name"] for t in TOOLS}
        used = set()

        async def ask(name, expected="ok", **kwargs):
            result = await client.call_tool(name, kwargs)
            assert not result.is_error, name
            reply = result.structured_content
            assert reply["status"] == expected, (name, reply["status"])
            used.add(name)
            return reply

        await ask("read_rule", "invalid_id", reference="unknown")
        await ask("check_rules", "invalid_id", code="I10")
        await ask("check_rules", code="E11.22")
        links = await ask("check_dependencies", code="E11.22")
        direct = next(
            i for i in links["items"] if i["scope"] == "direct" and i["field"] == "useAdditionalCode"
        )
        rule = await ask("read_rule", reference=direct["reference"])
        assert rule["instruction"]["statements"]
        await ask("search_guideline", "ambiguous_arguments", keywords="laterality")
        section = (await ask("search_guideline", keywords="13 laterality"))["items"][0]["section"]
        assert section == "I.B.13"
        assert (await ask("read_guideline", section=section))["body"]
        diff = await ask("compare_codes", code="M25.561", other="M25.562", axis="laterality")
        assert diff["scope"] == "contrast"
        main = await ask("index", kind="main", term="Abdomen")
        children = await ask("subterms", entry_id=main["items"][0]["entry_id"])
        assert children["items"]
        for kind, term in [("drug", "aspirin"), ("neoplasm", "lung"), ("external", "fall")]:
            assert (await ask("index", kind=kind, term=term))["items"]
        titles = await ask("titles", field="title", term="pain in right knee")
        assert titles["items"][0]["code"] == "M25.561"
        await ask("titles", "already_queried", field="title", term="pain in right knee")
        await ask("titles", field="inclusion", term="hypertension")
        others = await ask("hierarchy", code="M25.561", direction="siblings")
        assert "M25.562" in {row["code"] for row in others["items"]}
        assert listing == used
    print("Discovery OK, 10 tools and four index types")


async def context(root):
    params = parameters("icd_mcp.verify.context_tool", root, "--document", EXAMPLES / "questions.json")
    async with Client(params, cache=None) as client:
        assert [t.name for t in (await client.list_tools()).tools] == ["verification_context"]
        for row in json.loads((EXAMPLES / "questions.json").read_bytes()):
            reply = await client.call_tool("verification_context", {"query_id": row["q"]})
            packet = reply.structured_content
            assert packet["codes"] == row["codes"] and packet["families"]
            assert packet["automatic_action"] is False
    print("E2 verification context OK")


def width(root):
    library = Library(root)
    codes = list(library.book)[:50]
    row = dict(
        doc="synthetic",
        q="Q",
        codes=codes,
        search="Cholera",
        concept="Cholera",
        quotes=["Fictional example of cholera."],
    )
    try:
        Document(library, [row])
    except Invalid as exc:
        assert str(exc) == "invalid_candidate_pool"
    else:
        raise AssertionError("Unexpected change to default E2 validation")
    doc = Document(library, [row], profile="krel")
    for tool in ("index", "check", "guideline"):
        response = doc.invoke(tool, "Q", codes)
        assert [r["code"] for r in response["items"]] == codes
    print("KREL width OK, 50 of 50 candidates retained")


def blocks(root, tokenizer):
    from .blocks.client import Client as BlockClient
    from .blocks.cm_settings import SYSTEM, VERSION
    from .blocks.collect import collect
    from .blocks.prompt import packet

    unit = dict(
        code="E11.22",
        concept="diabetes mellitus",
        search="diabetes mellitus",
        description="Type 2 diabetes mellitus with diabetic chronic kidney disease",
        evidence=["Type 2 diabetes mellitus with chronic kidney disease was documented."],
    )
    with BlockClient(root, tokenizer) as client:
        out, events = collect(client, unit)
        assert len(events) >= 5 and packet(out, "all")[0]["reference"]["entry"]
        assert (
            client.call("titles", system=SYSTEM, version=VERSION, term="pain in right knee")["status"]
            == "ok"
        )
    print("Reference blocks OK, 6 tools")


class ScriptedDecoder:
    """Exercise lookup, schema recovery, review and merge without a model."""

    def __init__(self):
        self.calls = 0

    def infer(self, messages, schema, mode):
        self.calls += 1
        data = json.loads(messages[1]["content"])
        base = dict(
            decoding=mode,
            status="ok",
            calls=0,
            seconds=0,
            input_tokens=0,
            output_tokens=0,
            cached_tokens=0,
            thinking_tokens=0,
        )
        if self.calls == 1:
            return dict(base, parsed={})
        if self.calls == 2:
            assert mode == "sample"
            request = dict(
                tool="compare_codes",
                need="Check side",
                queries=["Q1"],
                evidence=["s_0001"],
                arguments=dict(code="M25561", other="M25562", axis="laterality"),
            )
            answer = dict(action="lookup", requests=[request])
        elif "anyOf" in schema:
            answer = dict(action="ready", basis="settled", reason="Evidence reviewed")
        elif "reviews" in schema["properties"]:
            answer = dict(
                action="decide",
                reviews={
                    k: dict(verdict="keep", evidence=["s_0001"], reason="Synthetic")
                    for k in data["candidate_titles"]
                },
            )
        else:
            answer = dict(action="decide", selected=[], unresolved=[])
            if "Q1" in data["groups"]:
                answer["selected"].append(dict(code="M25561", queries=["Q1"], evidence=["s_0001"]))
            if "set_review" in schema["properties"]:
                answer["set_review"] = "Synthetic"
            if "effects" in schema["properties"]:
                answer["effects"] = {"Q1.R1": dict(use="supports", reason="Side confirmed")}
        return dict(base, parsed=answer)


def agent(root):
    library = ReferenceLibrary(root)
    doc = library.document()
    a = QueryMCP(doc, "one", ["E11.22"])
    b = QueryMCP(doc, "two", ["E11.22"])
    item = a.call("check_dependencies", dict(code="E11.22"))["items"][0]
    assert b.call("read_rule", dict(reference=item["reference"]))["status"] == "invalid_id"
    assert b.call("check_dependencies", dict(code="E11.22"))["other_query"]
    data = json.loads((EXAMPLES / "agent.json").read_bytes())
    data["queries"][0]["candidates"].extend(list(library.book)[:47])
    with TemporaryDirectory() as tmp:
        result = review(ScriptedDecoder(), library, data, Path(tmp) / "run", profile="krel")
    assert result["pred"] == ["M25561"] and result["backend"]["executed"] == 1
    assert len(result["query_steps"][0]["available_codes"]) == 50
    print("Agent OK, scripted decisions and one real reference lookup")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--tokenizer", type=Path, help="Also test archived reference blocks")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run tests without -O")
    root = args.assets.resolve()
    agent(root)
    width(root)
    asyncio.run(discovery(root))
    asyncio.run(context(root))
    if args.tokenizer:
        blocks(root, args.tokenizer)


if __name__ == "__main__":
    main()
