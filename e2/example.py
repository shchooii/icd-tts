"""Deterministic synthetic example. Run with python -m e2.example."""

import json
from pathlib import Path

from .pipeline import plan_document, prepare, requests

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "synthetic"


def example():
    text = (EXAMPLE / "note.txt").read_text(encoding="utf-8")
    replies = json.loads((EXAMPLE / "findings.json").read_text(encoding="utf-8"))
    findings, chunks = [], []
    for (group, messages, schema), reply in zip(requests(text), replies, strict=True):
        entries = json.loads(messages[1]["content"])["entries"]
        fields = schema["properties"]["findings"]["items"]["properties"]
        ids = fields["sources"]["items"]["enum"]
        if group != reply["group"] or ids != list(entries):
            raise ValueError("Unexpected group or schema")
        for finding in reply["findings"]:
            if not set(finding["sources"]) <= set(ids):
                raise ValueError("Synthetic source outside its input group")
        chunks.append({"group": group, "ids": ids})
        findings.extend(reply["findings"])
    panels, audit, keys = plan_document(text, findings)
    return {
        "entries": prepare(text),
        "chunks": chunks,
        "questions": {
            key: {**panel, **{k: audit["queries"][key][k]
                             for k in ("sources", "auto", "terms", "rank_keys")}}
            for key, panel in panels.items()
        },
        "search_keys": keys,
        "repairs": audit["repairs"],
        "counts": audit["counts"],
    }


def main():
    actual = example()
    expected = json.loads((EXAMPLE / "expected.json").read_text(encoding="utf-8"))
    if actual != expected:
        raise SystemExit("Mismatch with examples/synthetic/expected.json")
    print("Synthetic example OK")
    print(f"{len(actual['entries'])} entries, {len(actual['chunks'])} requests, "
          f"{len(actual['questions'])} questions, {len(actual['search_keys'])} searches")
    for key, panel in actual["questions"].items():
        print(key, ", ".join(panel["sources"]), "->", " | ".join(panel["terms"]))


if __name__ == "__main__":
    main()
