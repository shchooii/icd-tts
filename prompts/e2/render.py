"""Render E2 prompts from numbered entries. No model calls, note files or logs."""

import json
import re
from itertools import zip_longest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SYSTEM = (HERE / "extract_v2b.txt").read_text(encoding="utf-8")
SCHEMA = (HERE / "extract_e2.schema.template.json").read_text(encoding="utf-8")
RETRIEVAL = (HERE / "retrieval_qwen3.txt").read_text(encoding="utf-8")
SECTION = {
    "PMH": "history", "PSH": "history", "SH": "history",
    "HPI": "hpi", "Hospital course": "course",
    "Discharge diagnoses": "diagnoses", "Medications": "medications",
    "Other": "other",
}
SKIP = {"FH", "Physical exam", "Review of systems", "Allergies", "Labs and imaging"}
HISTORY = "personal history of "


def e2_requests(entries):
    """Yield (group, messages, schema) in first-seen group order for one note."""
    groups = {}
    for key, entry in entries.items():
        section = entry["section_metadata"]
        if section in SKIP:
            continue
        if section not in SECTION:
            raise ValueError("Expected a normalized section label")
        row = {"section_metadata": section, "text": entry["text"]}
        groups.setdefault(SECTION[section], []).append((key, row))

    for group, rows in groups.items():
        for start in range(0, len(rows), 80):
            chunk = dict(rows[start:start + 80])
            schema = json.loads(SCHEMA)
            fields = schema["properties"]["findings"]["items"]["properties"]
            fields["sources"]["items"]["enum"] = list(chunk)
            payload = json.dumps({"entries": chunk}, ensure_ascii=False, separators=(",", ":"))
            messages = [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": payload},
            ]
            yield group, messages, schema


def search_terms(search, state):
    """Return the primary term followed by the optional second retrieval term."""
    if state == "resolved" and search.startswith(HISTORY) and search[len(HISTORY):].strip():
        return [search, search[len(HISTORY):]]
    return [search]


def retrieval_prompt(term):
    """Apply to each search term, using the raw template for title replacements."""
    return RETRIEVAL.format(query=re.sub(r"\s+", " ", term.strip()))


def merge_top100(rankings):
    """Interleave one or two ranked lists, skipping duplicate codes."""
    if len(rankings) not in (1, 2):
        raise ValueError("Expected one or two rankings")
    seen = {}
    for pair in zip_longest(*rankings):
        for code in pair:
            if code is not None:
                seen[code] = None
                if len(seen) == 100:
                    return list(seen)
    return list(seen)
