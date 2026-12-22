"""Offline evaluation. Verify the complete result set before opening labels."""

import argparse
import json
from collections import Counter
from pathlib import Path

import numpy as np

from e2.generation import read

from ..verify.verify_server import canon
from .run import checked


def summarize(docs, truth, by_model):
    labels = {(d, c) for d in docs for c in truth[d]}
    draws = np.random.default_rng(42).integers(0, len(docs), size=(10000, len(docs)))
    pairs = {}
    samples = {}
    metrics = {}
    changes = {}
    for name, sub in by_model.items():
        s = pairs[name] = {(d, c) for d in docs for c in sub[d]}
        hit = len(s & labels)
        fp = len(s - labels)
        fn = len(labels - s)
        num = np.array([200.0 * len(set(sub[d]) & truth[d]) for d in docs])
        den = np.array([len(sub[d]) + len(truth[d]) for d in docs])
        n = num[draws].sum(1)
        b = den[draws].sum(1)
        values = samples[name] = np.divide(n, b, out=np.zeros_like(n), where=b != 0)
        metrics[name] = dict(
            tp=hit,
            fp=fp,
            fn=fn,
            p=100 * hit / max(1, len(s)),
            r=100 * hit / max(1, len(labels)),
            f1=200 * hit / max(1, len(s) + len(labels)),
            ci=np.percentile(values, [2.5, 97.5]).tolist(),
        )
    for name in by_model:
        if name == "MCP":
            continue
        add = pairs["MCP"] - pairs[name]
        rem = pairs[name] - pairs["MCP"]
        changes[name] = dict(
            tp_gained=len(add & labels),
            tp_lost=len(rem & labels),
            fp_added=len(add - labels),
            fp_removed=len(rem - labels),
            delta=metrics["MCP"]["f1"] - metrics[name]["f1"],
            ci=np.percentile(samples["MCP"] - samples[name], [2.5, 97.5]).tolist(),
        )
    return dict(documents=len(docs), gold=len(labels), metrics=metrics, changes=changes)


def codes_by_doc(rows, docs):
    if set(rows) != set(docs) or not all(isinstance(v, list) for v in rows.values()):
        raise ValueError("Expected exactly one code array per document, including empty submissions")
    return {d: {canon(c) for c in rows[d]} for d in docs}


def evaluate(records, labels, baseline, split=None, *, targets=None, comparisons=None):
    """Aggregate on document-code pairs. Use one set of paired draws for each split."""
    docs = list(records)
    gold = codes_by_doc(labels, docs)
    previous = codes_by_doc(baseline, docs)
    current = codes_by_doc({d: r["submitted"] for d, r in records.items()}, docs)
    pools = codes_by_doc({d: r["pool"] for d, r in records.items()}, docs)
    if not all(current[d] <= pools[d] for d in docs):
        raise ValueError("Unbound submission")
    arms = {"baseline": previous, "MCP": current}
    for name, raw in (comparisons or {}).items():
        if name in arms:
            raise ValueError("Duplicate reference arm")
        arms[name] = codes_by_doc(raw, docs)
    groups = dict(split or {})
    if groups and (
        Counter(d for group in groups.values() for d in group) != Counter(docs)
        or "all" in groups
        or not all(groups.values())
    ):
        raise ValueError("Groups must partition the same document set")
    groups["all"] = docs
    estimates = {}
    for name, group in groups.items():
        stats = summarize(group, gold, arms)
        missed = {d: (gold[d] & pools[d]) - previous[d] for d in group}
        stats["coverage"] = dict(
            candidates=sum(len(pools[d]) for d in group),
            included=sum(len(gold[d] & pools[d]) for d in group),
            missed_by_baseline=sum(len(missed[d]) for d in group),
            recovered=sum(len(missed[d] & current[d]) for d in group),
        )
        usage = Counter()
        tools = {}
        for d in group:
            usage.update(records[d]["usage"])
            usage["prepare_seconds"] += records[d]["prepare_seconds"]
            for tool, cost in records[d]["tools"].items():
                tools.setdefault(tool, Counter()).update(cost)
        stats["usage"] = dict(usage)
        stats["host_tools"] = tools
        for label, subset in (targets or {}).items():
            if not set(subset) <= set(docs):
                raise ValueError("Unknown target document")
            pairs = {(d, canon(c)) for d in group for c in subset.get(d, [])}
            if any(c not in gold[d] - previous[d] for d, c in pairs):
                raise ValueError("Recovery target must be a missed reference code")
            stats.setdefault("recovery", {})[label] = dict(
                total=len(pairs), recovered=sum(c in current[d] for d, c in pairs)
            )
        estimates[name] = stats
    return estimates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("results", "baseline", "gold", "split", "targets", "comparisons"):
        parser.add_argument("--" + name, type=Path, required=name in ("results", "baseline", "gold"))
    args = parser.parse_args()
    rows = checked(args.results, "results")
    records = {row["doc"]: row for row in rows}
    split = read(args.split) if args.split else None
    baseline = read(args.baseline)
    comparisons = read(args.comparisons) if args.comparisons else None
    report = evaluate(
        records,
        read(args.gold),
        baseline,
        split,
        targets=read(args.targets) if args.targets else None,
        comparisons=comparisons,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
