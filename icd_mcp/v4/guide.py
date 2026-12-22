"""Evidence links for FY2022 guidelines. No decisions from mere keyword hits."""

import re
from collections import defaultdict
from functools import lru_cache

from ..guides import GUIDE_HASH as GUIDE_SHA
from ..guides import load_guides

SOURCE = "ICD-10-CM Official Guidelines for Coding and Reporting FY 2022"
# These are surface cues. Their labels do not assert that a condition applies.
_CUES = {
    "trigger": r"\b(?:if|when|whenever|in (?:the )?(?:presence|absence) of|for (?:an? |the )?(?:patient|case|encounter|admission)s?|both|provided that|in cases? (?:of|where)|[a-z]+ with [a-z]+ (?:conditions?|disease))\b",
    "default": r"\b(?:defaults?|presum(?:e[ds]?|ption)|assum(?:e[ds]?|ption)|unless otherwise (?:noted|specified|documented)|in the absence of further (?:detail|information))\b",
    "exception": r"\b(?:except(?:ion|ions)?|unless|other than|however|unrelated|not (?:related|associated|due) to|instead|exclud(?:e[ds]?|ing)|do(?:es)? not (?:use|code|assign|apply|report)|(?:may|should|must|can) not (?:be )?(?:use|cod|assign|report)|only (?:if|when)|rather than|contraindicated)\w*",
    "instruction": r"\b(?:assign(?:ed|ment)?|use (?:an? |the )?(?:additional )?code|(?:coded|reported|sequenced) (?:as|separately|first)|sequence|additional codes?|(?:should|may|must) be (?:coded|assigned|reported|used))\b",
}
PATTERNS = {k: re.compile(v, re.I) for k, v in _CUES.items()}
# Exact sentence offsets are shared with the original FY2022 MCP index.
BOUNDARY = re.compile(r"(?<=[.!?])\s+|\n\n+")
CODE = re.compile(r"(?<![a-zA-Z0-9])([A-Z][0-9][A-Z0-9](?:\.[A-Z0-9]{1,4})?)(?![a-zA-Z0-9])")


@lru_cache(maxsize=1)
def source_sections(root):
    rows = load_guides(root, updated=True)
    book = {item["section"]: item for item in rows}
    if not len(rows) == len(book) == 453 or not all(item["boundary"] == "exact" for item in rows):
        raise ValueError("Unverified FY2022 section boundaries")
    return book


@lru_cache(maxsize=None)
def _sentences(root, section):
    row = source_sections(root)[section]
    body = row["body"]
    ends = [(m.start(), m.end()) for m in BOUNDARY.finditer(body)] + [(len(body), len(body))]
    start = 0
    lines = {}
    for i, (end, nxt) in enumerate(ends):
        text = body[start:end]
        flat = " ".join(text.split())
        roles = [role for role, rx in PATTERNS.items() if rx.search(flat)]
        if flat:
            lines[i] = dict(
                sentence_index=i,
                start=start,
                end=end,
                text=text,
                roles=roles,
                printed_codes=list(dict.fromkeys(CODE.findall(text))),
            )
        start = nxt
    return lines


class Guidelines:
    """All data belongs to one document. Match evidence and applicability are separate."""

    def __init__(self, data, root):
        self.root = root
        self.data = data
        self.refs = {}
        self.links = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
        self.by_section = defaultdict(set)
        self.quote_links = defaultdict(set)
        self.position = {q: i for i, q in enumerate(data)}
        for q, row in data.items():
            for code in row["codes"]:
                entries = defaultdict(list)
                item = row["by"]["guideline"][code]
                if item.get("code", code) != code or item.get(
                    "evidence_count", len(item["evidence"])
                ) != len(item["evidence"]):
                    raise ValueError("Incomplete or mismatched guideline response")
                for hit in item["evidence"]:
                    sec = hit["section"]
                    source = source_sections(self.root)[sec]
                    sentence = _sentences(self.root, sec)[hit["sentence_index"]]
                    if source["heading_only"] or any(
                        hit[k] != sentence[k] for k in ("start", "end", "text")
                    ):
                        raise ValueError("Guideline text or position mismatch")
                    mode = hit["match"]
                    if (
                        mode not in ("code", "category", "topic")
                        or (mode == "code" and hit["printed"] != code)
                        or (mode == "category" and hit["printed"] != code[:3])
                        or (mode != "topic" and hit["printed"] not in sentence["printed_codes"])
                    ):
                        raise ValueError("Unverified guideline link")
                    entries[sec].append(hit)
                    relation = mode + (" " + hit["printed"] if hit["printed"] else "")
                    self.links[sec][q][relation].add(code)
                    self.by_section[sec].add(q)
                    if hit["quote_indices"]:
                        self.quote_links[sec].add(q)
                self.refs[q, code] = entries

    def _other(self, sec, qid):
        return sorted(self.by_section[sec] - {qid}, key=self.position.get)

    def view(self, qid, code):
        item = self.data[qid]["by"]["guideline"][code]
        sections = {}
        for sec, hits in self.refs[qid, code].items():
            source = source_sections(self.root)[sec]
            lines = _sentences(self.root, sec)
            matched = {h["sentence_index"] for h in hits}
            modes = list(dict.fromkeys(h["match"] for h in hits))
            # The same source section can contain several unrelated instructions.
            # Retain its full text and mark exactly which sentence matched the request.
            cues = [
                dict(line, matched_sentence=i in matched) for i, line in lines.items() if line["roles"]
            ]
            rel = {
                q: {k: sorted(cs) for k, cs in self.links[sec][q].items()}
                for q in self._other(sec, qid)
            }
            sections[sec] = dict(
                section=sec,
                heading=source["heading"],
                pages=source["pages"],
                body=source["body"],
                match_types=modes,
                quoted_term_link=any(h["quote_indices"] for h in hits),
                matches=[
                    {
                        k: h[k]
                        for k in (
                            "match",
                            "printed",
                            "sentence_index",
                            "start",
                            "end",
                            "text",
                            "quote_indices",
                            "sentence_keys",
                            "heading_keys",
                            "keywords",
                        )
                        if k in h
                    }
                    for h in hits
                ],
                cues=cues,
                unlocated_cues=[
                    k
                    for k in ("trigger", "default", "exception")
                    if not any(k in line["roles"] for line in cues)
                ],
                other_question_references=rel,
                other_questions_with_quoted_term=[q for q in rel if q in self.quote_links[sec]],
            )
        return dict(
            code=code,
            title=item["title"],
            source=SOURCE,
            source_sha256=GUIDE_SHA,
            state="unknown",
            automatic_action=False,
            reason=item["reason"],
            sections=sections,
            scope="Printed references and lexical cues only. Check applicability in the record.",
        )

    def brief(self, qid):
        """Group relevant printed sentences once. Detail covers all hits and section context."""
        picked = defaultdict(lambda: defaultdict(set))
        for c in self.data[qid]["codes"]:
            for sec, hits in self.refs[qid, c].items():
                for h in hits:
                    i = h["sentence_index"]
                    line = _sentences(self.root, sec)[i]
                    if (
                        h["match"] == "code"
                        or (h["match"] == "category" and h["quote_indices"])
                        or (
                            h["match"] == "topic"
                            and h["quote_indices"]
                            and h["sentence_keys"]
                            and h["heading_keys"]
                            and line["roles"]
                        )
                    ):
                        picked[sec][i].add(h["match"] + " " + (h["printed"] or c))
        out = {}
        for sec, ids in picked.items():
            lines = _sentences(self.root, sec)
            targets = {x.split(" ", 1)[1] for links in ids.values() for x in links}
            # Include exceptions and defaults for the same printed target, and
            # unnumbered ones in this section, without assigning them to patients.
            relevant = {
                i
                for i, line in lines.items()
                if set(line["roles"]) & {"exception", "default"}
                and (
                    not line["printed_codes"]
                    or any(
                        x == t or x[:3] == t or t[:3] == x
                        for x in line["printed_codes"]
                        for t in targets
                    )
                )
            }
            entries = [
                {
                    "cues": lines[i]["roles"],
                    "text": lines[i]["text"],
                    **({"mentions": sorted(ids[i])} if i in ids else {"context_only": True}),
                }
                for i in sorted(set(ids) | relevant)
            ]
            links = [q for q in self._other(sec, qid) if q in self.quote_links[sec]]
            out[sec] = dict(heading=source_sections(self.root)[sec]["heading"], passages=entries)
            if links:
                out[sec]["other_queries_with_quoted_term_same_section"] = links
        return out
