"""Pinned FY2022 order, tabular and main Alphabetic Index resources. Server use only."""

import hashlib
import json
import re
from collections import defaultdict
from functools import cached_property
from pathlib import Path
from xml.etree import ElementTree as ET

from tokenizers import Tokenizer

from .. import indexes
from ..assets import HASHES
from ..guides import load_guides
from ..index_entries import identifiers
from .cm_settings import VERSION
from .searches import Guidelines, TitleSearch


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def pinned(path, digest):
    if sha256(path.read_bytes()) != digest:
        raise ValueError(f"Incorrect reference digest: {path.name}")
    return path


MAX_ENTRY_TOKENS = 200
MAX_NOTES_TOKENS = 400
MAX_ENTRIES = 10
MAX_FAMILY = 30
TYPES = {
    "excludes1": "excludes1",
    "excludes2": "excludes2",
    "codeFirst": "code_first",
    "useAdditionalCode": "use_additional",
    "codeAlso": "code_also",
    "sevenChrNote": "seventh_character",
    "sevenChrDef": "seventh_character",
}
CODE = re.compile(r"[A-Z][0-9][A-Z0-9](?:[.]?[A-Z0-9]{1,4})?")


def dotted(raw):
    return raw if len(raw) <= 3 else raw[:3] + "." + raw[3:]


def wording(element):
    return " ".join(" ".join(element.itertext()).split())


def xml_key(node):
    return node.findtext("name").replace(".", "")


class Alphabetical:
    """The frozen matcher and renderer, with a word posting list to skip impossible hits."""

    def __init__(self, path):
        self.headers, self.entries = indexes.Indexes({"alphabetical": path})._load("alphabetical")
        self.postings = defaultdict(list)
        for entry in self.entries:
            for word in set(entry.full_key.split()):
                self.postings[word].append(entry)

    def matches(self, query):
        parts = [indexes._words(s) for s in query.split(">")]
        if not all(parts):
            return
        tokens = parts[0].split()
        # Every match in the main index contains every query word in its printed path.
        candidates = min((self.postings.get(w, ()) for p in parts for w in p.split()), key=len)
        scored = []
        for entry in candidates:
            score = indexes._match(entry, parts, tokens, "alphabetical")
            if score is not None:
                scored.append((score, len(entry.path), entry))
        scored.sort(key=lambda item: item[:2])
        for _, _, entry in scored:
            yield indexes._render(entry, self.headers)[0]

    def rows(self, term):
        followed = set()
        for row in self.matches(term):
            yield row
            for ref in row["references"]:
                if ref["relation"] != "see":
                    continue
                path = " > ".join(p.strip() for p in ref["target"].split(",") if p.strip())
                if path and path.casefold() not in followed:
                    followed.add(path.casefold())
                    yield from self.matches(path)  # do not follow a second see


class Edition:
    def __init__(self, assets, tokenizer):
        pins = HASHES

        def source(stem, suffix="xml"):
            name = f"icd10cm_{stem}_{VERSION}.{suffix}"
            return pinned(Path(assets) / name, pins[name])

        self.index_path = source("index")
        self.tok = Tokenizer.from_file(
            str(
                pinned(
                    Path(tokenizer), "aeb13307a71acd8fe81861d94ad54ab689df773318809eed3cbe794b4492dae4"
                )
            )
        )
        if self.tok.truncation is not None or self.tok.padding is not None:
            raise ValueError("Unexpected tokenizer configuration")

        self.descriptions = {}
        self.billable = set()
        with source("order", "txt").open(encoding="cp1252") as stream:
            for line in stream:
                if not line.strip():
                    continue
                raw, flag, title = line[6:13].strip(), line[14], line[77:].strip()
                if (
                    raw in self.descriptions
                    or not title
                    or flag not in {"0", "1"}
                    or not CODE.fullmatch(raw)
                ):
                    raise ValueError("Malformed order file")
                self.descriptions[raw] = title
                if flag == "1":
                    self.billable.add(raw)
        root = ET.parse(source("tabular")).getroot()
        if root.findtext("version") != VERSION:
            raise ValueError("Wrong tabular version")
        self.parents = {
            x: parent
            for parent in root.iter()
            for x in parent
            if x.tag in {"chapter", "section", "diag"}
        }
        self.xml = {xml_key(node): node for node in root.iter("diag")}
        if (
            len(self.billable) != 72750
            or len(self.descriptions) != 95528
            or len(self.xml) != 45157
            or self.descriptions.keys() - self.billable != self.xml.keys() - self.billable
        ):
            raise ValueError("Order and tabular files disagree")

        # Resolve virtual seventh-character leaves to the tabular stem, including
        # X padding. Keep the official ordering of billable codes in each category.
        self.nodes = self.xml.copy()
        self.categories = defaultdict(list)
        for raw in self.descriptions:
            if raw not in self.billable:
                continue
            self.categories[raw[:3]].append(raw)
            if raw not in self.xml:
                base = next(
                    (
                        raw[:n]
                        for n in range(6, 2, -1)
                        if raw[:n].ljust(6, "X") == raw[:6] and raw[:n] in self.xml
                    ),
                    None,
                )
                if len(raw) != 7 or base is None:
                    raise ValueError("Unresolved seventh character")
                self.nodes[raw] = self.xml[base]
        self.guide = Guidelines(load_guides(assets, updated=True))

    @cached_property
    def alphabetical(self):
        return Alphabetical(self.index_path)

    @cached_property
    def title_search(self):
        book = {c: title for c, title in self.descriptions.items() if c in self.billable}
        return TitleSearch(book, self.xml, wording)

    def resolve(self, code):
        value = "".join(code.upper().split())
        raw = value.replace(".", "")
        return raw if CODE.fullmatch(value) and raw in self.billable else None

    def describe(self, key):
        return dict(code=dotted(key), description=self.descriptions[key])

    def hierarchy(self, code):
        raw = self.resolve(code)
        if raw is None:
            return None, False
        family = self.categories[raw[:3]]
        i = family.index(raw)
        other = [j for j in range(len(family)) if j != i]
        nearest = sorted(other, key=lambda j: (abs(j - i), j))[:MAX_FAMILY]
        return [self.describe(family[j]) for j in sorted(nearest)], len(other) > MAX_FAMILY

    def index(self, term):
        entries, seen = [], set()
        for row in self.alphabetical.rows(term):
            for value in identifiers(row):
                raw = value.replace(".", "").removesuffix("-")
                # Preserve every explicit marker even when its stem coincides
                # with a billable entry. Never expose a category as a bare code.
                code = value
                if raw not in self.billable and not value.endswith("-"):
                    code = dotted(raw) + (".-" if len(raw) == 3 else "-")
                key = (row["path"], code)
                if key in seen:
                    continue
                seen.add(key)
                if len(entries) == MAX_ENTRIES:
                    return entries, True
                entries.append(dict(path=row["path"], code=code, description=self.descriptions[raw]))
        return entries, False

    def notes(self, raw):
        node = self.nodes[raw]
        extension = raw[-1] if len(raw) == 7 and raw not in self.xml else None
        while node.tag in {"diag", "section", "chapter"}:
            if node.tag == "diag":
                key = xml_key(node)
                level = (
                    "code"
                    if key == raw and raw in self.billable
                    else "category"
                    if len(key) == 3
                    else "subcategory"
                )
            else:
                level = "block" if node.tag == "section" else "chapter"
            for group in node:
                if group.tag not in TYPES:
                    continue
                active = None
                for child in group:
                    text = wording(child)
                    if group.tag == "sevenChrDef":
                        # An unlettered note belongs to the preceding definition.
                        active = child.get("char", active)
                        if extension is not None and active != extension:
                            continue
                        text = f"{active}: {text}"
                    yield dict(level=level, type=TYPES[group.tag], text=text)
            node = self.parents[node]

    def size(self, response):
        return len(self.tok.encode(compact(response), add_special_tokens=False).ids)

    def check(self, code):
        raw = self.resolve(code)
        if raw is None:
            return None, False
        block = dict(category=self.describe(raw[:3]), inclusion_terms=[])
        truncated = False
        for item in self.nodes[raw].findall("inclusionTerm/note"):
            block["inclusion_terms"].append(wording(item))
            if self.size(block) > MAX_ENTRY_TOKENS:
                block["inclusion_terms"].pop()
                truncated = True
        if self.size(block) > MAX_ENTRY_TOKENS:
            raise ValueError("Required category exceeds entry budget")
        return block, truncated

    def read_rule(self, code):
        raw = self.resolve(code)
        if raw is None:
            return None, False
        block, truncated = [], False
        for note in self.notes(raw):
            block.append(note)
            if self.size(block) > MAX_NOTES_TOKENS:
                block.pop()
                truncated = True
        return block, truncated

    def titles(self, term):
        keys, more = self.title_search.first_page(term)
        return [self.describe(k) for k in keys], more

    def guideline(self, term):
        return self.guide.lookup(term, self.size)
