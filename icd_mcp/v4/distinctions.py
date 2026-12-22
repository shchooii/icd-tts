"""FY2022 paths and coding distinctions with question-level provenance."""

import re
from collections import defaultdict
from itertools import takewhile

from ..verify import compguide
from ..verify.enrich import enhance_pairs


def branches(tree):
    children = defaultdict(set)
    for path in tree.paths.values():
        for parent, child in zip(path, path[1:]):
            children[parent].add(child)
    return children


BLOCK = re.compile(
    r"\b(no|not|denies|denied|negative for|ruled? out|suspected|possible|family history|mother|father|brother|sister|resolved|unlikely|remote|hx of|history of|without)\b",
    re.I,
)


def label(s):
    return " ".join(re.findall("[a-z0-9]+", s.lower()))


def common(a, b):
    return tuple(i for i, j in takewhile(lambda p: p[0] == p[1], zip(a, b)))


class Distinctions:
    def __init__(self, data, questions, lib):
        self.data = data
        self.qs = questions
        self.tree, self.table, self.children = lib.pair, lib.context, lib.branches
        self.positions = defaultdict(list)
        self.norm = {}
        self.anchor = {}
        self.flags = {}
        self.other = defaultdict(list)
        self.by_family = defaultdict(list)
        for q, row in questions.items():
            for c in row["codes"]:
                self.positions[c].append(q)
                if c not in self.by_family[c[:3]]:
                    self.by_family[c[:3]].append(c)
            self.norm[q] = [compguide._norm(self.table["abbr"], v) for v in row["quotes"]]
            self.flags[q] = [
                bool(BLOCK.search(v))
                or bool(re.match(r"^(fh|family history)\b", row.get("section", ""), re.I))
                for v in row["quotes"]
            ]
            keys = {compguide._norm(self.table["abbr"], row[x]) for x in ("concept", "search")}
            self.anchor[q] = {k for k in keys if k and any(compguide._has(s, k) for s in self.norm[q])}
        for q in questions:
            self.other[q] = [p for p in questions if p != q and self.anchor[q] & self.anchor[p]]
        self._hit = {}

    def node(self, k):
        return dict(code=k, title=self.tree.titles.get(k) or self.tree.descriptions.get(k, ""))

    def attr(self, q, axis, value):
        key = (q, axis, value)
        if key in self._hit:
            return self._hit[key]
        word = compguide._norm(self.table["abbr"], value)

        def match(k):
            return [i for i, s in enumerate(self.norm[k], 1) if word and compguide._has(s, word)]

        local = match(q)
        cross = {p: m for p in self.other[q] if (m := match(p))}
        caution = [i for i in local if self.flags[q][i - 1]]
        state = (
            "generic_label"
            if axis == "specificity" or "unspecified" in value.lower()
            else "context_review"
            if local and (caution or not self.anchor[q])
            else "quoted_value"
            if local
            else "other_question_only"
            if cross
            else "unresolved"
        )
        result = dict(
            value=value,
            state=state,
            quote_numbers=local,
            context_review=caution,
            same_term_elsewhere=cross,
            external_review_required=bool(cross),
        )
        self._hit[key] = result
        return result

    def difference(self, q, c, peer):
        entries = compguide._entries(self.table, c, peer)
        items = []
        for name, scope, question, values in entries:
            conditions = {k: [self.attr(q, name, v) for v in vv] for k, vv in values.items()}
            states = {
                k: (
                    "no_explicit_attribute"
                    if not vv
                    else "context_review"
                    if any(v["state"] == "context_review" for v in vv)
                    else "generic_label"
                    if all(v["state"] == "generic_label" for v in vv)
                    else "lexical_match"
                    if all(v["state"] == "quoted_value" for v in vv)
                    else "needs_evidence"
                )
                for k, vv in conditions.items()
            }
            matched = [k for k, s in states.items() if s == "lexical_match"]
            signal = (
                "partial"
                if scope != "contrast"
                else "both_mentioned"
                if len(matched) > 1
                else "context_review"
                if "context_review" in states.values()
                else "one_sided_text_match"
                if matched
                else "unresolved"
            )
            items.append(
                dict(
                    axis=name,
                    question=question,
                    scope=scope,
                    conditions=conditions,
                    condition_states=states,
                    signal=signal,
                    still_needed={
                        k: [
                            v["value"]
                            for v in vv
                            if v["state"] not in ("quoted_value", "generic_label")
                        ]
                        for k, vv in conditions.items()
                    },
                )
            )
        # For differences outside the registered axes return the official title segments.
        # Never infer that a fragment alone is sufficient to code a condition.
        import difflib

        x, y = [self.tree.titles[k].split() for k in (c, peer)]
        fragments = {c: [], peer: []}
        for op, i, j, k, stop in difflib.SequenceMatcher(a=x, b=y, autojunk=False).get_opcodes():
            if op != "equal":
                if i < j:
                    fragments[c].append(" ".join(x[i:j]))
                if k < stop:
                    fragments[peer].append(" ".join(y[k:stop]))
        return dict(
            peer=peer,
            peer_title=self.tree.titles[peer],
            peer_queries=self.positions[peer],
            scope="within_question" if peer in self.qs[q]["codes"] else "document_review_only",
            axes=items,
            official_title_differences=fragments,
            resolution="review_title"
            if not items
            else "review_partial"
            if any(a["scope"] == "partial" for a in items)
            else "review_conflict"
            if any(a["signal"] in ("both_mentioned", "context_review") for a in items)
            else "needs_evidence"
            if any(a["signal"] == "unresolved" for a in items)
            else "check_consistency",
        )

    def view(self, tool, q, c, peer=None):
        if c not in self.qs[q]["codes"]:
            raise ValueError("outside_question")
        others = [p for p in self.by_family[c[:3]] if p != c]
        if peer is not None:
            if peer not in others:
                raise ValueError("not_same_document_family")
            others = [peer]
        path = self.tree.paths[c]
        result = dict(
            tool=tool,
            code=c,
            title=self.tree.titles[c],
            query_ids=self.positions[c],
            query_id=q,
            source="FY2022 Tabular List and official titles",
            automatic_action=False,
        )
        if tool == "compare_codes":
            result.update(
                comparisons=[self.difference(q, c, p) for p in others],
                note="One-based quote numbers. Verify the same patient, condition, time and assertion. Missing evidence is unresolved.",
            )
            return result
        if tool != "hierarchy":
            raise ValueError("bad_tool")
        forks = {}
        for p in others:
            path2 = self.tree.paths[p]
            both = common(path, path2)
            if not both:
                raise ValueError("missing_category")
            parent = both[-1]
            branch = forks.setdefault(
                parent,
                dict(
                    common_ancestor=self.node(parent),
                    candidate_branch=self.node(path[len(both)]),
                    alternatives=[],
                ),
            )
            attrs = compguide._entries(self.table, c, p)
            branch["alternatives"].append(
                dict(
                    **self.node(p),
                    query_ids=self.positions[p],
                    relationship="siblings" if path[-2] == path2[-2] else "different_branches",
                    branch=self.node(path2[len(both)]),
                    attributes=[dict(axis=n, question=t, values=v, scope=s) for n, s, t, v in attrs],
                )
            )
        return dict(
            result,
            path=[self.node(x) for x in path],
            forks=list(forks.values()),
            official_siblings=[
                dict(
                    **self.node(x),
                    candidate_queries=self.positions.get(x, []),
                    candidate=bool(self.positions.get(x)),
                )
                for x in sorted(self.children[path[-2]] - {c})
            ],
            scope="Reference branches only. Codes outside this question are not local submission options.",
        )

    def brief(self, q):
        row = self.data[q]
        shapes = enhance_pairs(
            row["codes"],
            {(a, b): h for a, b, h, v in row["pairs"]},
            {(a, b): v for a, b, h, v in row["pairs"]},
        )
        hierarchy = {}
        compare = {}
        for g in shapes:
            for fork in g["hierarchy"]:
                children = {
                    node + " " + info["title"]: info["codes"]
                    for node, info in fork["branches"].items()
                    if isinstance(info, dict)
                }
                leaves = [node for node, info in fork["branches"].items() if isinstance(info, list)]
                if leaves:
                    children["children"] = leaves
                hierarchy[fork["parent"] + " " + fork["title"]] = children
            for ax in g["axes"]:
                states = {}
                for code, values in ax["values"].items():
                    for value in values:
                        hit = self.attr(q, ax["axis"], value)
                        key = hit["state"] + " " + value
                        if hit["quote_numbers"]:
                            key += " @" + ",".join(map(str, hit["quote_numbers"]))
                        if hit["same_term_elsewhere"]:
                            key += " review " + ",".join(hit["same_term_elsewhere"])
                        bucket = states.setdefault(key, [])
                        if code not in bucket:
                            bucket.append(code)
                if states:
                    title = g["family"] + " " + ax["question"]
                    if ax.get("partial"):
                        title += " (partial)"
                    compare[title] = states
        # Include the branch in the document even if only one local candidate exists.
        relations = {}
        local = set(row["codes"])
        for code in row["codes"]:
            path = self.tree.paths[code]
            for p in self.by_family[code[:3]]:
                if p in local:
                    continue
                anchor = common(path, self.tree.paths[p])[-1]
                if anchor != path[-2]:
                    continue
                relations.setdefault(anchor + " " + self.node(anchor)["title"], {})[p] = self.positions[
                    p
                ]
        if relations:
            hierarchy["other_query_branches_for_review"] = relations
        return hierarchy, compare
