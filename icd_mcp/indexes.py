"""Navigation of the official ICD-10-CM alphabetical, external cause, drug and neoplasm XML."""

import re
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

PAGE_SIZE = 10
KINDS = {"alphabetical", "external", "drug", "neoplasm"}
CODE = re.compile(r"[A-Z][0-9][0-9A-Z](?:\.[0-9A-Z]{1,4})?")
CODE_FIELDS = {"code", "manif", "subcat", "seecat"}


def _text(node):
    return " ".join(" ".join(node.itertext()).split())


def _words(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold(), flags=re.UNICODE))


@dataclass
class Entry:
    node: ET.Element
    path: tuple
    keys: tuple
    heads: tuple
    full_key: str


def _entries(node, path=(), keys=(), heads=()):
    title = node.find("title")
    if title is None:
        raise ValueError("Index term has no title")
    term = _text(title)
    path = (*path, term)
    keys = (*keys, _words(term))
    head = (title.text or term).split(",", 1)[0]
    heads = (*heads, _words(head))
    yield Entry(node, path, keys, heads, " ".join(keys))
    for child in node.findall("term"):
        yield from _entries(child, path, keys, heads)


def _part_match(term, title):
    return " " + term + " " in " " + title + " "


def _match(entry, parts, tokens, kind):
    """Drill one level at a time, then fall back to literal-word site/title searches."""
    keys = entry.keys
    if len(parts) > 1:
        heads = entry.heads
        # The neoplasm table has a single root shared by every anatomical site.
        if kind == "neoplasm" and not _part_match(parts[0], keys[0]):
            keys = keys[1:]
            heads = heads[1:]
        if len(keys) not in (len(parts), len(parts) + 1):
            return None
        if all(_part_match(part, key) for part, key in zip(parts, keys)):
            return (len(keys) - len(parts), sum(part != head for part, head in zip(parts, heads)))
        return None
    query = parts[0]
    if query in (entry.heads[-1], keys[-1]):
        return (0,)
    if _part_match(query, keys[-1]):
        return (1,)
    if len(keys) > 1 and _part_match(query, keys[-2]):
        return (2,)
    if all(_part_match(token, entry.full_key) for token in tokens):
        return (3,)
    return None


def _render(entry, headers):
    fields, cells, references, codes = [], [], [], set()
    for child in entry.node:
        if child.tag in {"title", "term"}:
            continue
        value = _text(child)
        if child.tag in {"see", "seeAlso"}:
            references.append({"relation": child.tag, "target": value})
            continue
        if child.tag in CODE_FIELDS or child.tag == "cell":
            # A terminal hyphen denotes an incomplete reference. Preserve it as
            # printed and leave the decision about any billable extension to navigation.
            code = value.upper() if CODE.fullmatch(value.upper()) else None
            if code is not None:
                codes.add(code)
            target = {"value": value, "code": code}
            if child.tag == "cell":
                column = int(child.attrib["col"])
                cells.append({"column": column, "meaning": headers[column], **target})
            else:
                fields.append({"field": child.tag, **target})
    children = entry.node.findall("term")
    return {
        "path": " > ".join(entry.path),
        "fields": fields,
        "cells": cells,
        "references": references,
        "subterm_count": len(children),
        "subterms_preview": [_text(child.find("title")) for child in children[:PAGE_SIZE]],
    }, codes


class Indexes:
    """Lazy per-edition XML indexes with stateless, one-based page navigation."""

    def __init__(self, files: dict[str, Path]):
        self.files = dict(files)
        self.cache = {}
        self.positions = {}

    def _load(self, kind):
        if kind not in KINDS or kind not in self.files:
            raise ValueError(f"Unknown or unconfigured index: {kind}")
        if kind not in self.cache:
            root = ET.parse(self.files[kind]).getroot()
            if root.tag != "ICD10CM.index":
                raise ValueError(f"Unexpected ICD-10-CM index format: {kind}")
            headers = {int(h.attrib["col"]): _text(h) for h in root.findall("indexHeading/head")}
            if (kind in {"drug", "neoplasm"}) != bool(headers):
                raise ValueError(f"Unexpected column structure: {kind}")
            entries = [e for n in root.findall("letter/mainTerm") for e in _entries(n)]
            if not entries:
                raise ValueError(f"Empty ICD-10-CM index: {kind}")
            self.cache[kind] = headers, entries
        return self.cache[kind]

    def _positions(self, kind):
        # Equal printed paths can point to different children. Identify each XML
        # node by its position in the pinned file, never by a display string.
        if kind not in self.positions:
            _, entries = self._load(kind)
            self.positions[kind] = {entry.node: n for n, entry in enumerate(entries, 1)}
        return self.positions[kind]

    def direct_subterms(self, kind, position, page=1):
        headers, entries = self._load(kind)
        if not 1 <= position <= len(entries) or page < 1:
            raise ValueError("Use an entry_id from this index and a positive page.")
        parent = entries[position - 1]
        children = parent.node.findall("term")
        start = (page - 1) * PAGE_SIZE
        positions = self._positions(kind)
        rows = []
        for node in children[start : start + PAGE_SIZE]:
            ordinal = positions[node]
            row, _ = _render(entries[ordinal - 1], headers)
            rows.append({**row, "position": ordinal})
        return {
            "index": kind,
            "parent_path": " > ".join(parent.path),
            "source_file": Path(self.files[kind]).name,
            "columns": [{"column": k, "meaning": v} for k, v in headers.items()],
            "page": page,
            "total": len(children),
            "results": rows,
            "next_page": page + 1 if start + PAGE_SIZE < len(children) else None,
        }

    def search(self, kind, term, page=1, *, positions=False):
        if not isinstance(term, str) or not term.strip():
            raise ValueError("Provide a non-empty index term")
        if type(page) is not int or page < 1:
            raise ValueError("page must be a positive integer")
        parts = [_words(s) for s in term.split(">")]
        if not all(parts):
            raise ValueError("Each index path component must contain a word")
        headers, entries = self._load(kind)
        tokens = parts[0].split()
        matches = []
        for entry in entries:
            score = _match(entry, parts, tokens, kind)
            if score is not None:
                matches.append((score, len(entry.path), entry))
        matches.sort(key=lambda item: item[:2])  # Retain source order to resolve ties.
        start = (page - 1) * PAGE_SIZE
        rows, discovered = [], set()
        for _, _, entry in matches[start : start + PAGE_SIZE]:
            row, codes = _render(entry, headers)
            if positions:
                row["position"] = self._positions(kind)[entry.node]
            rows.append(row)
            discovered.update(codes)
        return {
            "index": kind,
            "query": term,
            "source_file": Path(self.files[kind]).name,
            "columns": [{"column": k, "meaning": v} for k, v in headers.items()],
            "page": page,
            "total": len(matches),
            "next_page": page + 1 if start + PAGE_SIZE < len(matches) else None,
            "results": rows,
        }, discovered
