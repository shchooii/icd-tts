"""Serial host for the original query, shortlist and admission-review stages."""

import argparse
import os
from pathlib import Path

from jsonschema import Draft202012Validator

from e2.generation import Engine, read, write

from ..backend import ReferenceLibrary
from .decision import Admission


def advance(model, stage, folder):
    """Keep the archived agent recovery policy separate from E2 generation."""
    while stage.answer is None:
        messages, schema = stage.packet()
        validator = Draft202012Validator(schema)
        events = []
        for mode in ("greedy", "sample"):
            event = model.infer(messages, schema, mode)
            if event["status"] == "ok" and not validator.is_valid(event["parsed"]):
                event = dict(event, status="schema", parsed=None)
            write(folder / stage.tag / str(len(stage.events)) / (mode + ".json"), event)
            events.append(event)
            if event["status"] not in ("repetition", "parse_error", "schema"):
                break
        stage.advance(events)


def review(model, library, data, output, *, arm="D", profile="original"):
    """Process one admission. All saved events and results are private."""
    if not data["queries"]:
        raise ValueError("No query. The host must record this document separately.")
    task = Admission(data, data["queries"], library.book, library.guide, library, arm, profile=profile)
    output = Path(output)
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    for stage in task.queries:
        advance(model, stage, output)
    for stage in task.review():
        advance(model, stage, output)
    advance(model, task.merge(), output)
    result = task.result()
    write(output / "result.json", result)
    return result


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--document", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--profile", choices=["original", "krel"], default="original")
    parser.add_argument("--arm", choices=["B", "D"], default="D")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Use a new private output directory")
    data = read(args.document)
    if not data["queries"]:
        parser.error("Empty document pool. Record separately without starting a model.")
    library = ReferenceLibrary(args.assets)
    review(Engine(args.model), library, data, args.output, arm=args.arm, profile=args.profile)


if __name__ == "__main__":
    main()
