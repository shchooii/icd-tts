"""Read-only, code-bound FY2022 instruction lists and transparent detail references."""

import hashlib
import xml.etree.ElementTree as ET
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

from . import pairtools

TOOLS = ("read_rule", "check_dependencies")
FIELDS = (
    "notes",
    "includes",
    "inclusionTerm",
    "excludes1",
    "excludes2",
    "sevenChrDef",
    "sevenChrNote",
    "visualImpairment",
    *pairtools.DEP,
)


def prepare(root):
    return _prepare(Path(root).resolve())


def _text(n):
    return " ".join(" ".join(n.itertext()).split())


def _cells(n):
    """Preserve order, column names, and row boundaries of a visual acuity entry."""
    return [{"name": c.tag, "value": _cells(c) if len(c) else _text(c)} for c in n]


@lru_cache(maxsize=1)
def _prepare(root):
    pair = pairtools.prepare(root)
    path = root / "icd10cm_tabular_2022.xml"
    data = path.read_bytes()
    sig = hashlib.sha256(data).hexdigest()
    if sig != pair.pins[path.name]:
        raise ValueError("FY2022 Tabular checksum mismatch")
    source = ET.fromstring(data)
    rules = {}
    for n in source.iter():
        if n.tag not in ("diag", "section", "chapter"):
            continue
        key = (
            "CHAPTER:" + n.findtext("name")
            if n.tag == "chapter"
            else "SECTION:" + n.attrib["id"]
            if n.tag == "section"
            else n.findtext("name")
        )
        by = {}
        for group in n:
            if group.tag not in FIELDS:
                continue
            char = None
            for v in group:
                line = {"text": _text(v), "type": v.tag}
                if group.tag == "sevenChrDef":
                    # An unlettered note immediately following an extension belongs to it.
                    char = v.get("char", char)
                    assert char is not None
                    line["character"] = char
                elif group.tag == "visualImpairment":
                    line["cells"] = _cells(v)
                by.setdefault(group.tag, []).append(line)
        if by:
            rules[key] = by
    return SimpleNamespace(
        paths=pair.paths, stems=pair.stems, titles=pair.titles, rules=rules, version=sig, pins=pair.pins
    )


def _groups(ctx, tool, code):
    selected = (
        pairtools.DEP
        if tool == "check_dependencies"
        else tuple(v for v in FIELDS if v not in pairtools.DEP)
    )
    raw = code.replace(".", "")
    extension = raw[-1] if len(raw) == 7 and raw != ctx.stems[code] else None
    # Preserve all printed sources. Never silently resolve divergent definitions.
    definitions = [
        (
            n,
            tuple(
                v["text"]
                for v in ctx.rules.get(n, {}).get("sevenChrDef", ())
                if v["character"] == extension
            ),
        )
        for n in reversed(ctx.paths[code])
        if "sevenChrDef" in ctx.rules.get(n, {})
    ]
    distinct = {text for n, text in definitions if text}
    ext_owner = definitions[0][0] if definitions else None
    for source in reversed(ctx.paths[code]):
        for field, rows in ctx.rules.get(source, {}).items():
            if field not in selected:
                continue
            if field == "sevenChrDef":
                rows = [r for r in rows if r["character"] == extension]
                if not rows:
                    continue
            ref = (
                "rule_"
                + hashlib.sha256(
                    "|".join([ctx.version, tool, code, source, field]).encode()
                ).hexdigest()[:24]
            )
            info = dict(
                code=code,
                reference=ref,
                field=field,
                source_code=source,
                scope="direct" if code == source else "ancestor",
                count=len(rows),
                automatic_action=False,
                applicability="clinical_review_required",
            )
            if field in ("sevenChrDef", "sevenChrNote"):
                info.update(
                    nearest_source=ext_owner,
                    is_nearest=source == ext_owner,
                    ambiguous=len(distinct) > 1,
                    definition_sources=[n for n, lines in definitions if lines],
                )
            yield info, rows


def inspect_code(ctx, tool, code, reference=None):
    """Resolve handles on the same tool and code. No default coding decisions."""
    if tool not in TOOLS:
        raise ValueError("Unsupported instruction tool")
    if code not in ctx.titles:
        if reference is not None:
            raise ValueError("Invalid rule reference")
        return dict(state="unknown", reason="invalid_code", evidence=[])
    evidence = []
    for info, rows in _groups(ctx, tool, code):
        if reference is None:
            # One preview per group. Full lines are never sliced in the detail response.
            first = rows[0]
            preview = first["text"]
            if len(preview) > 160:
                preview = preview[:157].rsplit(" ", 1)[0] + "…"
            item = dict(
                info,
                text=preview,
                complete=len(rows) == 1 and preview == first["text"] and "cells" not in first,
            )
            if "character" in first:
                item["character"] = first["character"]
            evidence.append(item)
        elif reference == info["reference"]:
            return dict(
                state="unknown",
                reason="rule_detail",
                evidence=[dict(info, line=i, **deepcopy(row)) for i, row in enumerate(rows, 1)],
            )
    if reference is not None:
        raise ValueError("Invalid rule reference")
    return dict(
        state="unknown",
        reason="rule_overview" if evidence else "no_applicable_rules",
        evidence=evidence,
    )
