"""Evidence triage for a reviewed subset of FY2022 guidelines.

Every result is scoped to the supplied questions, never the whole medical record.
Codes below are references printed in FY2022, not learned mappings or patient overrides.
"""

import re
from collections import defaultdict
from functools import lru_cache

from .guide import source_sections

CLUES = {
    "diabetes": r"\b(?:diabetes(?: mellitus)?|DM(?:[12])?|T[12]DM)\b",
    "type1": r"\b(?:type\s*(?:1|I|one)\s*(?:diabetes|DM)|(?:diabetes(?: mellitus)?|DM)\s*(?:type\s*)?(?:1|I|one)|T1DM)\b",
    "type2": r"\b(?:type\s*(?:2|II|two)\s*(?:diabetes|DM)|(?:diabetes(?: mellitus)?|DM)\s*(?:type\s*)?(?:2|II|two)|T2DM)\b",
    "other_type": r"\b(?:secondary diabetes|diabetes insipidus|gestational diabetes|drug[- ]induced diabetes|diabetes (?:mellitus )?due to|prediabet\w*|pregnan\w*)\b",
    "insulin": r"\binsulin\b(?! (?:resistance|level|receptor|assay))",
    "hypertension": r"\b(?:hypertension|HTN)\b",
    "secondary": r"\b(?:pulmonary|portal|intracranial|ocular|secondary|gestational|renovascular) (?:arterial )?(?:hypertension|htn)\b",
    "heart_failure": r"\b(?:heart failure|CHF|HFrEF|HFpEF)\b",
    "ckd": r"\b(?:chronic kidney disease|CKD)\b",
}
CLUES = {k: re.compile(v, re.I) for k, v in CLUES.items()}
UNCERTAIN = re.compile(
    r"\b(no|not|never|den(?:y|ies|ied)|negative|absent|without|query|suspect\w*|ruled? out|possible|unlikely|history of|family|father|mother|uncle|sister|brother|resolved|former|hx of|r/o|h/o)\b|\?",
    re.I,
)
UNRELATED = re.compile(r"\b(?:unrelated|not (?:related|associated|due)(?: to)?|independent of)\b", re.I)
TEMP = re.compile(
    r"\b(?:temporar(?:y|ily)|inpatient only|during (?:this |the )?(?:admission|stay) only|short[- ]term)\b",
    re.I,
)
ONGOING = re.compile(
    r"\b(?:long[- ]term|chronic|home (?:medication|insulin)|uses? insulin (?:at home|daily)|on insulin (?:at home|for years))\b",
    re.I,
)


@lru_cache(None)
def source(root, section):
    x = source_sections(root)[section]
    if not x["body"].strip() or x["heading_only"]:
        raise ValueError("No guideline body")
    return {k: x[k] for k in ("section", "heading", "pages", "body")}


class Policy:
    def __init__(self, qs, dist, root):
        self.root = root
        self.qs = qs
        self.dist = dist
        self.signals = defaultdict(set)
        self.positions = defaultdict(list)
        for q, x in qs.items():
            family = bool(re.search(r"\b(?:family history|FH|FHX)\b", x.get("section", ""), re.I))
            for j, s in enumerate(x["quotes"], 1):
                code = f"{q}#{j}"
                self.positions[code] = [q, j]
                flags = {k for k, rx in CLUES.items() if rx.search(s)}
                if not flags:
                    continue
                if "insulin" in flags:
                    if TEMP.search(s):
                        flags.add("temporary")
                    if ONGOING.search(s):
                        flags.add("ongoing")
                if UNRELATED.search(s) and flags & {"hypertension", "heart_failure", "ckd"}:
                    flags.add("unrelated")
                for k in flags:
                    self.signals["any_" + k].add(code)
                    if family or UNCERTAIN.search(s):
                        self.signals["review_" + k].add(code)
                    else:
                        self.signals[k].add(code)
        self.ready = self._document_rules()

    def _document_rules(self):
        s = self.signals
        results = []

        def add(sec, state, keys, question, targets, required, exception=None):
            for section in sec:
                source(self.root, section)
            traces = {k: sorted(s["any_" + k]) for k in keys if s["any_" + k]}
            marked = {k: sorted(s["review_" + k]) for k in keys if s["review_" + k]}
            results.append(
                dict(
                    sections=sec,
                    state=state,
                    trace=traces,
                    review_cues=marked,
                    targets=targets,
                    review=question,
                    required=required,
                    exception=exception,
                )
            )

        if s["any_diabetes"]:
            blocked = not s["diabetes"] or s["any_other_type"] or s["review_diabetes"]
            typed = s["any_type1"] or s["any_type2"]
            state = (
                "conflicting_type"
                if s["any_type1"] and s["any_type2"]
                else "context_review"
                if blocked
                else "type_already_stated"
                if typed
                else "conditional_default"
            )
            add(
                ["I.C.4.A.2"],
                state,
                ["diabetes", "type1", "type2", "other_type"],
                "Check E11 only if type is absent in the complete record. Insulin does not establish type 1.",
                ["E11"],
                "Diabetes mellitus and no documented type in the complete record.",
                "A documented type or another form of diabetes overrides this default.",
            )
            if s["any_insulin"]:
                state = (
                    "context_review"
                    if blocked or s["any_type1"] or s["review_insulin"]
                    else "conflicting_duration"
                    if s["temporary"] and s["ongoing"]
                    else "temporary_exception_review"
                    if s["temporary"]
                    else "ongoing_use_review"
                    if s["ongoing"]
                    else "duration_unknown"
                )
                add(
                    ["I.C.4.A.3"],
                    state,
                    ["diabetes", "type1", "type2", "insulin", "ongoing", "temporary", "other_type"],
                    "Review long-term insulin status and diabetes type. Temporary inpatient control can preclude this status.",
                    ["Z79.4", "E11"],
                    "Verify ongoing use and applicability to the documented diabetes type.",
                    "Check temporary use for control of type 2 during this encounter.",
                )
        if s["any_hypertension"] and (s["any_heart_failure"] or s["any_ckd"]):
            keys = ["hypertension", "heart_failure", "ckd", "unrelated", "secondary"]
            heart = bool(s["any_heart_failure"])
            kidney = bool(s["any_ckd"])
            prefix = "I13" if kidney and heart else "I11" if heart else "I12"
            sections = (
                ["I.C.9.A"]
                + (["I.C.9.A.1"] if heart else [])
                + (["I.C.9.A.2"] if kidney else [])
                + (["I.C.9.A.3"] if kidney and heart else [])
            )
            state = (
                "unrelated_exception_review"
                if s["any_unrelated"]
                else "context_review"
                if s["any_secondary"] or any(s["review_" + k] for k in keys)
                else "conditional_combination"
            )
            add(
                sections,
                state,
                keys,
                "Check "
                + prefix
                + " only for the same patient and applicable conditions. Verify secondary detail separately.",
                [prefix] + (["I50"] if heart else []) + (["N18"] if kidney else []),
                "Verify systemic hypertension and the documented heart failure or chronic kidney disease.",
                "An explicit unrelated finding requires separate review. Check combined heart and kidney involvement.",
            )
        return results

    def matching(self, q):
        return [
            v
            for v in self.ready
            if any(z.split("#")[0] == q for ids in v["trace"].values() for z in ids)
            or any(c.startswith(p) for c in self.qs[q]["codes"] for p in v["targets"])
        ]

    def assess(self, q, c, idx, check, links):
        results = []
        for v in self.matching(q):
            if not (
                any(c.startswith(p) for p in v["targets"])
                or any(x.startswith(q + "#") for ids in v["trace"].values() for x in ids)
            ):
                continue
            results.append(dict(v, target_match=any(c.startswith(p) for p in v["targets"])))

        def add(sec, state, review, **kw):
            results.append(dict(sections=[sec], state=state, review=review, **kw))

        if idx["default_for_matched_heading"]:
            add(
                "I.A.18",
                "conditional_default",
                "Check the matched main term. Documented modifiers or specific applicable instructions take priority.",
            )
        if any(t["field"] == "inclusionTerm" and t["quote_matches"] for t in check["evidence"]):
            add(
                "I.A.11",
                "inclusion_link",
                "Check the condition, source scope and assertion. The list is not exhaustive.",
            )
        if re.search(r"\bunspecified\b", check["title"], re.I):
            add(
                "I.A.9.B",
                "specificity_review",
                "Verify whether the record supports a more specific choice. Missing detail in these excerpts is inconclusive.",
            )
        if re.search(r"\b(?:right|left|bilateral|unspecified side)\b", check["title"], re.I):
            sides = {
                m.group().lower()
                for t in self.qs[q]["quotes"]
                for m in re.finditer(r"\b(?:right|left|bilateral)\b", t, re.I)
            }
            add(
                "I.B.13",
                "clarify_side"
                if len(sides) > 1
                else "check_documented_side"
                if sides
                else "side_unknown",
                "Confirm the side of this condition and encounter. Check for bilateral involvement or inconsistent statements.",
                observed_terms=sorted(sides),
            )
        for fld, sec, state, review in [
            (
                "excludes1",
                "I.A.12.A",
                "potential_exclusion",
                "Verify common clinical meaning and check the unrelated-conditions exception.",
            ),
            (
                "excludes2",
                "I.A.12.B",
                "coexistence_permitted",
                "Separate conditions can coexist if both independently supported.",
            ),
            (
                "useAdditionalCode",
                "I.B.7",
                "additional_code_review",
                "Check the target detail and the scope of this instruction.",
            ),
        ]:
            tool = "check_dependencies" if fld == "useAdditionalCode" else "read_rule"
            if any(
                rule["field"] == fld and any(p != c for p in matched)
                for rule, src, matched, _, _ in links.out[tool, c]
            ):
                add(sec, state, review)
        return dict(
            scope="FY2022 rule evidence in supplied quotations only. No automatic code action.",
            checks=results,
            source_sections={
                k: source(self.root, k) for k in sorted({s for v in results for s in v["sections"]})
            },
        )

    def brief(self, q):
        return [
            dict(
                sections=v["sections"],
                state=v["state"],
                trace=v["trace"],
                review_cues=v["review_cues"],
                review=v["review"],
            )
            for v in self.matching(q)
        ]
