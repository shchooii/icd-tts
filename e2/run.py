"""Run E2 and Flat, with one active request. Input and output stay local."""
import argparse
from collections import Counter
import csv
import importlib.metadata
import multiprocessing as mp
import os
from pathlib import Path
import sys
import time

from .flat import Flat, catalog
from .generation import Engine, digest, generate, read, write
from .pipeline import ON, plan_document, requests
from prompts.e2.render import merge_top100

LLM = "Qwen3-8B/b968826d9c46dd6066d109eabc6255188de91218"
EMB = "Qwen3-Embedding-8B/1d8ad4ca9b3dd8059ad90a75d4983776a23d44af"


def documents(path):
    csv.field_size_limit(sys.maxsize)
    with path.open(encoding="utf-8-sig") as f:
        rows = csv.DictReader(f)
        if "text" not in (rows.fieldnames or []):
            raise ValueError("Expected an unlabeled CSV with a text column")
        if set(rows.fieldnames) & {"ground_truth", "labels", "gold"}:
            raise ValueError("Use the label-free input CSV")
        notes = {str(i): r["text"] for i, r in enumerate(rows)}
    if not notes or not all(x and x.strip() for x in notes.values()):
        raise ValueError("Missing note text")
    return notes


def extract(model_path, notes, out):
    t = time.monotonic()
    totals = Counter(unresolved=0)
    model = Engine(model_path)
    findings, origins, failures, length = {}, {}, {}, []
    for doc, text in notes.items():
        findings[doc], origins[doc] = [], []
        for idx, (group, messages, schema) in enumerate(requests(text)):
            key = f"{doc}_{idx}_{group}"
            values, status = generate(model, messages, schema, out / "events" / key, totals)
            if status != "ok":
                failures[key] = status
                if status in {"length", "context"} and doc not in length:
                    length.append(doc)
            findings[doc].extend(values)
            origins[doc].extend([group] * len(values))
        if doc in length:
            findings[doc], origins[doc] = [], []
        print(f"Extraction {int(doc)+1}/{len(notes)}", flush=True)
    totals.update(total_tokens=totals["input_tokens"] + totals["output_tokens"], wall_seconds=time.monotonic()-t)
    write(out / "extraction.json", dict(findings=findings, origin=origins, length_docs=length,
          failures=failures, usage=totals, source_hash=digest(notes)))


def plan(notes, extraction):
    if digest(notes) != extraction["source_hash"]:
        raise ValueError("Extraction and input differ")
    groups, audit, terms = {}, {}, {}
    for doc, text in notes.items():
        groups[doc], audit[doc], terms[doc] = plan_document(
            text, extraction["findings"][doc], length_failed=doc in extraction["length_docs"]
        )
    return groups, audit, terms


def retrieve(index, plans, out):
    groups, audit, terms = plans
    usage = index.build_titles()
    ranks, top, pools = {}, {}, {}
    for doc, queries in groups.items():
        ranks[doc], top[doc], pools[doc] = {}, {}, {}
        for term, key in terms[doc].items():
            cost = Counter()
            codes = index.rank(term, cost)
            ranks[doc][key] = dict(search=term, codes=codes, usage=cost)
            peak = max(usage["max_query_tokens"], cost["max_query_tokens"])
            usage.update(cost)
            usage["max_query_tokens"] = peak
        for q, panel in queries.items():
            keys = audit[doc]["queries"][q]["rank_keys"]
            codes = merge_top100([ranks[doc][key]["codes"] for key in keys])
            if len(codes) != 100 or len(set(codes)) != 100:
                raise ValueError("Invalid Top-100")
            panel["pool"] = pools[doc][q] = codes[:10]
            top[doc][q] = codes
            usage.update(questions=1, searches=len(keys))
        print(f"Retrieval {int(doc)+1}/{len(groups)}", flush=True)
    usage["reused_query_vectors"] = usage["searches"] - usage["embedding_calls"]
    usage["total_embedding_tokens"] = usage["embedding_tokens"] + usage["title_input_tokens"]
    usage["total_embedding_calls"] = usage["embedding_calls"] + usage["title_embedding_batches"]
    write(out / "ranks.json", dict(lists=ranks, usage=usage, book=index.book))
    write(out / "arms.json", {"on": dict(groups=groups, audit=audit, config=ON)})
    write(out / "top100.json", top)
    write(out / "top10.json", pools)
    return usage


def main():
    os.umask(0o077)
    if not __debug__:
        raise RuntimeError("Run with Python assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notes", type=Path, required=True, help="Local unlabeled CSV with a text column")
    parser.add_argument("--models", type=Path, help="Root of the pinned model directories")
    parser.add_argument("--assets", type=Path, help="Root of the KREL public assets")
    parser.add_argument("--out", type=Path, help="New private output directory")
    parser.add_argument("--check", action="store_true", help="CPU preflight only")
    parser.add_argument("--extraction", type=Path, help="Reuse an extraction.json produced here")
    parser.add_argument("--questions-only", action="store_true", help="Stop before Flat retrieval")
    args = parser.parse_args()
    if not args.questions_only and not args.assets:
        parser.error("Flat retrieval requires --assets")
    if not args.check and (not args.out or args.out.exists()):
        parser.error("--out must be a new directory")
    os.environ.update(
        HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
        DO_NOT_TRACK="1", WANDB_MODE="disabled", VLLM_NO_USAGE_STATS="1",
        VLLM_USE_FLASHINFER_SAMPLER="0", VLLM_WORKER_MULTIPROC_METHOD="spawn",
        TOKENIZERS_PARALLELISM="false", VLLM_LOGGING_LEVEL="WARNING",
        VLLM_HOST_IP="127.0.0.1", GLOO_SOCKET_IFNAME="lo", NCCL_SOCKET_IFNAME="lo",
    )
    device = os.environ.setdefault("CUDA_VISIBLE_DEVICES", "1")
    os.environ.setdefault("CUDA_DEVICE_ORDER", "PCI_BUS_ID")
    os.environ.setdefault("PYTORCH_ALLOC_CONF", "expandable_segments:True")
    t = time.monotonic()
    required = set()
    models = []
    if not args.extraction:
        models.append(LLM)
        required.update(["torch", "vllm", "transformers", "xgrammar", "jsonschema"])
    if not args.questions_only:
        models.append(EMB)
        required.update(["torch", "transformers", "numpy", "accelerate"])
    if models and not args.models:
        parser.error("Provide --models for inference")
    if models and not args.check and ("," in device or not device):
        parser.error("Expose one GPU at a time")
    versions = {k: importlib.metadata.version(k) for k in sorted(required)}
    for name in models:
        model = args.models / name
        if not (model / "tokenizer.json").is_file() or not any(model.glob("*.safetensors")):
            raise ValueError("Missing tokenizer or weights for " + name)
        cfg = read(model / "config.json")
        if name == LLM and cfg["max_position_embeddings"] != 40960:
            raise ValueError("Unexpected extraction context")
    if not args.questions_only:
        lookup = catalog(args.assets)
    notes = documents(args.notes)
    n = sum(1 for text in notes.values() for _ in requests(text))
    if args.extraction:
        saved = read(args.extraction)
        if saved["source_hash"] != digest(notes):
            raise ValueError("Different input or order")
    print("Preflight OK", len(notes), "documents", n, "extraction groups", versions, flush=True)
    if args.check:
        return
    out = args.out.resolve()
    out.mkdir(mode=0o700, parents=True)
    if args.extraction:
        write(out / "extraction.json", saved)
    else:
        # Release the extraction model and CUDA state before starting the encoder.
        proc = mp.get_context("spawn").Process(target=extract, args=(args.models / LLM, notes, out))
        proc.start()
        proc.join()
        if proc.exitcode != 0:
            raise RuntimeError("Extraction failed. Inspect this run on the private host.")
    ex = read(out / "extraction.json")
    groups, audit, terms = plan(notes, ex)
    count = sum(map(len, groups.values()))
    write(out / "questions.json", dict(groups=groups, audit=audit, terms=terms))
    usage = None
    if not args.questions_only:
        t2 = time.monotonic()
        index = Flat(args.models / EMB, lookup)
        usage = retrieve(index, (groups, audit, terms), out)
        usage["wall_seconds"] = time.monotonic() - t2
    write(out / "usage.json", dict(
        versions=versions, documents=len(notes), questions=count,
        reused_extraction=bool(args.extraction), extraction=ex["usage"],
        flat=usage, wall_seconds=time.monotonic() - t,
    ))
    print(count, "questions.", ex["usage"]["unresolved"], "unresolved extraction requests.")


if __name__ == "__main__":
    main()
