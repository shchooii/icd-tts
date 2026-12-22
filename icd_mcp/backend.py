"""Local FY2022 official resources for the ten-tool document server."""

import re
import sqlite3
from collections import Counter
from functools import cached_property

from .assets import pinned
from .guides import sections
from .indexes import Indexes
from .tabular import Tabular, _rules

TERMS = ("includes", "inclusionTerm")


def _page(rows, page, size):
    start = (page - 1) * size
    return {
        "page": page,
        "total": len(rows),
        "results": rows[start : start + size],
        "next_page": page + 1 if start + size < len(rows) else None,
    }


def _cm_rules(entry, action):
    """Keep the two term fields separate from coding instructions at every level."""
    code = entry["code"]
    if action == "terms":
        # Inherited inclusionTerm is kept separately in the original response.
        # Walk the path to preserve nearest-first order even for terms-only headings.
        groups = {item["source"]: dict(item["rules"]) for item in entry["ancestor_rules"]}
        for item in entry["ancestor_inclusion_terms"]:
            groups.setdefault(item["source"], {})["inclusionTerm"] = item["terms"]
        groups[code] = entry["direct_rules"]
        return [
            {"scope": scope, "field": field, "term": value, "inherited": scope != code}
            for scope in [code, *reversed(entry["path"][:-1])]
            for field in TERMS
            for value in groups.get(scope, {}).get(field, ())
        ]

    sources = (
        [(code, entry["direct_rules"])]
        if action == "direct"
        else [(item["source"], item["rules"]) for item in entry["ancestor_rules"]]
    )
    rows = []
    for scope, rules in sources:
        for field, values in rules.items():
            if field in TERMS:
                continue
            for value in values:
                # sevenChrDef can mix prose and {character, description} entries.
                data = value if isinstance(value, dict) else {"text": value}
                rows.append({"scope": scope, "field": field, **data})
    return rows


def terms(query):
    return list(dict.fromkeys(re.findall(r"[a-z0-9]+", query.lower())))


class ReferenceLibrary:
    """Share immutable public references between documents in one sequential host."""

    def __init__(self, root):
        self.tabular = Tabular(
            pinned(root, "icd10cm_tabular_2022.xml"), pinned(root, "icd10cm_order_2022.txt")
        )
        self.book = self.tabular.titles
        if self.tabular.year != "2022" or len(self.book) != 72750:
            raise ValueError("Incomplete FY2022 code table")
        self.guide = sections(root)
        self.indexes = Indexes(
            {
                kind: pinned(root, f"icd10cm_{stem}_2022.xml")
                for kind, stem in [
                    ("alphabetical", "index"),
                    ("external", "eindex"),
                    ("drug", "drug"),
                    ("neoplasm", "neoplasm"),
                ]
            }
        )
        self.calls = Counter()
        self.rows = 0

    def document(self):
        from .doc_mcp import Doc

        return Doc(self.book, self.guide, self)

    @cached_property
    def titles(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE VIRTUAL TABLE titles USING fts5(code UNINDEXED, title)")
        db.executemany("INSERT INTO titles VALUES (?, ?)", self.book.items())
        return db

    def _titles(self, query, page):
        words = terms(query)
        if not words or query.rstrip().endswith("*"):
            raise ValueError("Expected a term, not a prefix")
        # Same FY2022 FTS database and backend block size as search_titles().
        # Restrict the SQL match before pagination. No other field or Flat search.
        db = self.titles
        expr = " AND ".join('"' + word + '"' for word in words)
        (total,) = db.execute("SELECT count(*) FROM titles WHERE titles MATCH ?", (expr,)).fetchone()
        offset = (page - 1) * 20
        rows = db.execute(
            "SELECT code,title FROM titles WHERE titles MATCH ? ORDER BY rank,code LIMIT 20 OFFSET ?",
            (expr, offset),
        ).fetchall()
        return dict(
            results=[dict(code=k[:3] + "." + k[3:] if len(k) > 3 else k, title=v) for k, v in rows],
            next_page=page + 1 if offset + len(rows) < total else None,
        )

    @cached_property
    def cm_terms(self):
        entries = []
        for code, node in self.tabular.elements.items():
            if code == "ROOT":
                continue
            rules = _rules(node)
            for field in ("includes", "inclusionTerm"):
                for term in rules.get(field, []):
                    entry = {
                        "code": code,
                        "heading": node.findtext("desc"),
                        "field": field,
                        "term": term,
                        "valid": code.replace(".", "") in self.tabular.titles,
                    }
                    entries.append((set(re.findall(r"\w+", term.casefold())), entry))
        return entries

    def _index(self, action, args, page):
        kind = action
        if action == "subterms":
            edition, kind, position = args["parent_id"].split(":")
            if edition != "2022":
                raise ValueError("Wrong index edition")
        name = "alphabetical" if kind == "main" else kind
        if action == "subterms":
            packet = self.indexes.direct_subterms(name, int(position), page)
        else:
            packet, _ = self.indexes.search(name, args["query"], page, positions=True)
        for row in packet["results"]:
            row["entry_id"] = f"2022:{kind}:{row.pop('position')}"
            row.pop("subterms_preview", None)
        return packet

    def rpc(self, group, action, page=1, **args):
        self.calls[group + "." + action] += 1
        if group == "index":
            return self._index(action, args, page)
        if group == "titles":
            if action == "title":
                return self._titles(args["query"], page)
            query = set(re.findall(r"\w+", args["query"].casefold()))
            if not query:
                raise ValueError("Missing inclusion search words")
            return _page([item for tokens, item in self.cm_terms if query <= tokens], page, 20)
        entry = self.tabular.verify(args["code"])
        if not entry["found"]:
            raise ValueError("Missing Tabular code")
        if group == "rules":
            ancestors = []
            for code in reversed(entry["path"][:-1]):
                terms = _rules(self.tabular.elements[code]).get("inclusionTerm")
                if terms:
                    ancestors.append(dict(source=code, terms=terms))
            entry["ancestor_inclusion_terms"] = ancestors
            return _page(_cm_rules(entry, action), page, 20)
        if action == "check":
            return entry
        if action == "parents":
            return _page([dict(code=c) for c in entry["path"][:-1]], page, 20)
        parent = entry["path"][-2] if len(entry["path"]) > 1 else "ROOT"
        key = parent if action == "siblings" else entry["code"]
        rows = self.tabular.children(key)[0]["children"]
        return _page([row for row in rows if row["code"] != entry["code"]], page, 20)

    def fetch(self, group, action, **args):
        packet = self.rpc(group, action, **args)
        rows = list(packet["results"])
        while packet.get("next_page") is not None:
            packet = self.rpc(group, action, page=packet["next_page"], **args)
            rows.extend(packet["results"])
        return rows
