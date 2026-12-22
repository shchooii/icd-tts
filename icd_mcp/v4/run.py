"""Prepare private document inputs on CPU and grade them in a separate serial process."""

import argparse
import asyncio
import os
from collections import Counter
from pathlib import Path

from jsonschema import Draft202012Validator

from e2.generation import TOK, Engine, next_mode, read, write

from ..common import digest, raw
from ..verify.verify_server import canon
from .plan import build, layout, schema
from .server import Library


def store(folder, name, records):
    write(folder / (name + ".json"), records)
    write(folder / (name + ".sha256.json"), dict(digest=digest(records), documents=len(records)))


def checked(folder, name):
    seal = read(folder / (name + ".sha256.json"))
    data = read(folder / (name + ".json"))
    if (
        not data
        or len(data) != seal["documents"]
        or digest(data) != seal["digest"]
        or len({row["doc"] for row in data}) != len(data)
    ):
        raise ValueError("Missing, duplicate or changed document")
    return data


def messages(job):
    return [dict(role="system", content=job["prompt"]), dict(role="user", content=raw(job["payload"]))]


def count_prompt(tokenizer, job):
    # The same Qwen3 Thinking preflight template as the E2 v4 input audit.
    chat = "".join(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in messages(job))
    return len(tokenizer.encode(chat + "<|im_start|>assistant\n", add_special_tokens=False).ids)


async def prepare_documents(documents, lib, folder, profile, tokenizer=None):
    if not documents or len({d["doc"] for d in documents}) != len(documents):
        raise ValueError("Expected distinct documents")
    plans = []
    for doc in documents:
        layout(doc, lib, profile)
    folder.mkdir(parents=True, mode=0o700, exist_ok=False)
    totals = Counter()
    for doc in documents:
        plan = await build(doc, lib, profile=profile)
        for job in plan["jobs"]:
            if tokenizer is not None:
                job["prompt_len"] = count_prompt(tokenizer, job)
                totals["at_context_limit"] += int(job["prompt_len"] >= TOK)
        plans.append(plan)
        totals.update(
            documents=1,
            empty=int(not plan["pool"]),
            candidates=len(plan["pool"]),
            panels=len(plan["jobs"]),
            host_calls=sum(v["calls"] for v in plan["tools"].values()),
        )
    store(folder, "plans", plans)
    return totals


def infer(model, job, folder):
    """Persist every attempt, including invalid model output. No tool proposal is executed."""
    prompt = messages(job)
    validator = Draft202012Validator(job["schema"])
    attempts = []
    usage = Counter()
    while (mode := next_mode(attempts)) is not None:
        event = model.infer(prompt, job["schema"], mode)
        if "prompt_len" in job and job["prompt_len"] != event["prompt_len"]:
            raise ValueError("Tokenizer or prompt mismatch")
        if event["status"] == "ok" and not validator.is_valid(event["parsed"]):
            event = dict(event, status="schema")
        retry = bool(attempts)
        failed = event["status"] != "ok"
        attempts.append(event)
        write(folder / f"{len(attempts)}.json", event)
        usage.update(retries=int(retry), failures=int(failed))
        usage["status_" + event["status"]] += 1
        for k in (
            "calls",
            "input_tokens",
            "output_tokens",
            "thinking_tokens",
            "cached_tokens",
            "seconds",
        ):
            usage[k] += event[k]
            if retry:
                usage["retry_" + k] += event[k]
            if failed:
                usage["failed_" + k] += event[k]
    final = attempts[-1]
    usage["unresolved"] = int(final["status"] != "ok")
    return final["parsed"] if final["status"] == "ok" else None, usage


def project(job, answer):
    """Do not let a peer, guideline code, or free-text proposal become a submission."""
    questions = job["payload"]["questions"]
    if answer is not None:
        Draft202012Validator(schema(questions)).validate(answer)
    rows = {}
    for q, view in questions.items():
        record = answer["questions"][q] if answer is not None else None
        rows[q] = dict(
            ys=[canon(c) for c, v in record["grades"].items() if v == "Y"] if record else [],
            proposals=record["requests"] if record else [],
            unresolved=record is None,
            axis=bool(view["mcp_fy2022"].get("compare_codes")),
        )
    return rows


def grade(plans, output, factory):
    """The factory is called only if the run contains a nonempty panel."""
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    results = []
    model = None
    totals = Counter()
    for index, plan in enumerate(plans):
        usage = Counter()
        rows = {}
        pool = plan["pool"]
        seen = set()
        for number, job in enumerate(plan["jobs"]):
            views = job["payload"]["questions"]
            if set(views) & set(rows) or job["schema"] != schema(views):
                raise ValueError("Duplicate question or inconsistent schema")
            seen.update(canon(c) for x in views.values() for c in x["candidates"])
            if not seen.issubset(pool):
                raise ValueError("Candidate outside original document")
            if model is None:
                model = factory()
            answer, counts = infer(model, job, output / "attempts" / str(index) / str(number))
            rows.update(project(job, answer))
            usage.update(counts)
        if seen != set(pool) or len(pool) != len(seen):
            raise ValueError("Incomplete candidate coverage")
        selected = sorted({c for row in rows.values() for c in row["ys"]})
        usage.update(
            proposals=sum(len(row["proposals"]) for row in rows.values()),
            model_tool_calls=0,
            panels=len(plan["jobs"]),
            empty=int(not pool),
        )
        results.append(
            dict(
                doc=plan["doc"],
                profile=plan["profile"],
                input_hash=digest(plan),
                pool=pool,
                submitted=selected,
                questions=rows,
                usage=usage,
                tools=plan["tools"],
                prepare_seconds=plan["prepare_seconds"],
            )
        )
        totals.update(usage)
    store(output, "results", results)
    return totals


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("--assets", type=Path, required=True)
    prep.add_argument("--profile", choices=["e2", "krel"], required=True)
    prep.add_argument("--input", type=Path, required=True)
    prep.add_argument("--output", type=Path, required=True)
    prep.add_argument("--tokenizer", type=Path)
    predict = commands.add_parser("grade")
    predict.add_argument("--plan", type=Path, required=True)
    predict.add_argument("--model", type=Path, required=True)
    predict.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run reference validation without -O")
    if args.command == "prepare":
        data = read(args.input)
        tokenizer = None
        if args.tokenizer:
            from tokenizers import Tokenizer

            tokenizer = Tokenizer.from_file(str(args.tokenizer))
            if tokenizer.truncation is not None or tokenizer.padding is not None:
                raise ValueError("Tokenizer must preserve the entire prompt")
        summary = asyncio.run(
            prepare_documents(
                data if isinstance(data, list) else [data],
                Library(args.assets),
                args.output,
                args.profile,
                tokenizer,
            )
        )
    else:
        summary = grade(checked(args.plan, "plans"), args.output, lambda: Engine(args.model))
    print(raw(summary))


if __name__ == "__main__":
    main()
