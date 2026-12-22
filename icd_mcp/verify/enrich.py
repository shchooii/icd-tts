"""Read-only view of FY2022 MCP v2 hierarchy and compare_codes results.

The caller supplies every same-category pair for *one* question. Quote offsets
are zero-based within that question, as in v2. No model, generated diagnosis,
clinical decision or inference from an unmatched term is used here.
"""

from itertools import combinations


def _item(items, a, b):
    item = items[a, b]
    if item.get("code", a) != a:
        raise ValueError("Unexpected primary candidate")
    if item.get("evidence_count", len(item["evidence"])) != len(item["evidence"]):
        raise ValueError("Incomplete evidence pages")
    return item


def _record_path(paths, nodes, expected):
    if not nodes or nodes[-1]["code"] != expected:
        raise ValueError("Mismatched FY2022 hierarchy path")
    previous = paths.setdefault(expected, nodes)
    if previous != nodes:
        raise ValueError("Inconsistent hierarchy paths")


def _branches(paths):
    # Keep each real fork only once. An intermediate child has its own title
    # and a list of candidate descendants. Leaf titles are in the input list.
    tree = {}
    for code, nodes in paths.items():
        for node, edge in zip(nodes, nodes[1:]):
            parent = node["code"]
            children = tree.setdefault(parent, dict(parent=parent, title=node["title"], branches={}))[
                "branches"
            ]
            child = edge["code"]
            if code == child:
                children[child] = [code]
            else:
                branch = children.setdefault(child, dict(title=edge["title"], codes=[]))
                branch["codes"].append(code)
    return [v for v in tree.values() if len(v["branches"]) > 1]


def _axis(axes, raw, a, b):
    key = raw["axis"], raw["question"]
    axis = axes.setdefault(key, dict(axis=key[0], question=key[1], values={}, quote_indices={}))
    for code in (a, b):
        for label in ("values", "quote_indices"):
            value = raw[label][code]
            if axis[label].setdefault(code, value) != value:
                raise ValueError("Inconsistent comparison evidence")
        if len(raw["values"][code]) != len(raw["quote_indices"][code]):
            raise ValueError("Unaligned values and citations")
    if raw["scope"] == "contrast":
        axis.setdefault("contrast", {}).setdefault(raw["reason"], []).append([a, b])
    elif raw["scope"] == "partial":
        axis.setdefault("partial", []).append([a, b])
    else:
        raise ValueError("Unknown comparison scope")


def enhance_pairs(codes, hierarchy_by_pair, compare_by_pair):
    """Group without losing v2 pair scopes, values or citation offsets."""
    families = {}
    for code in codes:
        group = families.setdefault(code[:3], [])
        if code in group:
            raise ValueError("Duplicate query candidate")
        group.append(code)

    result = []
    for family, group in families.items():
        if len(group) < 2:
            continue
        paths, axes, no_axis, ambiguous = {}, {}, [], []
        for a, b in combinations(group, 2):
            h = _item(hierarchy_by_pair, a, b)
            if len(h["evidence"]) != 1 or h["reason"] != "same_category":
                raise ValueError("Missing same-category hierarchy evidence")
            e = h["evidence"][0]
            _record_path(paths, e["code_path"], a)
            _record_path(paths, e["peer_path"], b)
            comp = _item(compare_by_pair, a, b)
            if not comp["evidence"]:
                if comp["reason"] != "no_axis":
                    raise ValueError("Missing comparison evidence")
                no_axis.append([a, b])
                continue
            if len(comp["evidence"]) != 1 or comp["evidence"][0]["peer"] != b:
                raise ValueError("Mismatched comparison pair")
            data = comp["evidence"][0]
            if data["reason"] == "ambiguous":
                ambiguous.append([a, b])
            for raw in data["axes"]:
                _axis(axes, raw, a, b)
        packet = dict(
            family=family,
            source="FY2022 hierarchy + compare_codes",
            hierarchy=_branches(paths),
            axes=list(axes.values()),
        )
        if no_axis:
            packet["no_axis"] = no_axis if axes else "all_pairs"
        if ambiguous:
            packet["ambiguous_pairs"] = ambiguous
        result.append(packet)
    return result
