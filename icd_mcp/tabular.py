"""Read a single official ICD-10-CM Tabular List and its annual code list."""

import re
from pathlib import Path
from xml.etree import ElementTree as ET

CM_CODE = re.compile(r"[A-Z][0-9][A-Z0-9](?:\.?[A-Z0-9]{1,4})?", re.ASCII)
RULE_FIELDS = {
    "notes",
    "includes",
    "inclusionTerm",
    "excludes1",
    "excludes2",
    "codeFirst",
    "useAdditionalCode",
    "codeAlso",
    "sevenChrDef",
    "sevenChrNote",
    "visualImpairment",
}


def _display(raw):
    return raw[:3] + "." + raw[3:] if len(raw) > 3 else raw


def _text(node):
    return " ".join(" ".join(node.itertext()).split())


def _rules(element):
    fields = {}
    for group in element:
        if group.tag not in RULE_FIELDS:
            continue
        values = fields.setdefault(group.tag, [])
        if group.text and group.text.strip():
            values.append(" ".join(group.text.split()))
        for child in group:
            value = _text(child)
            if child.tag == "extension":
                values.append({"character": child.attrib["char"], "description": value})
            elif value:
                values.append(value)
            if child.tail and child.tail.strip():
                values.append(" ".join(child.tail.split()))
    return fields


def _terminal_titles(path):
    titles = {}
    with Path(path).open(encoding="cp1252") as lines:
        for line in lines:
            if not line.strip():
                continue
            if line[:5].isdigit():  # CMS order file has a sequence, code and billable flag.
                code, flag = line[6:13].strip(), line[14]
                if flag == "0":
                    continue
                if flag != "1":
                    raise ValueError("Malformed CM order-file billable flag.")
                title = line[77:].strip() or line[16:76].strip()
            else:  # CMS complete-code file lists only billable entries.
                code, title = line.strip().split(maxsplit=1)
            if not CM_CODE.fullmatch(code):
                raise ValueError("Malformed official CM code.")
            titles[code.replace(".", "")] = title
    return titles


class Tabular:
    def __init__(self, path, order_path=None):
        self.root = ET.parse(path).getroot()
        if self.root.tag != "ICD10CM.tabular":
            raise ValueError("Expected a CMS ICD-10-CM Tabular List XML.")
        self.year = self.root.findtext("version")
        self.titles = _terminal_titles(order_path) if order_path is not None else None
        self.parents = {}
        self.elements = {"ROOT": self.root}
        for parent in self.root.iter():
            for child in parent:
                if child.tag in ("chapter", "section", "diag"):
                    self.parents[child] = parent
                    self.elements[self._key(child)] = child

    @staticmethod
    def _key(node):
        if node.tag == "chapter":
            return "CHAPTER:" + node.findtext("name")
        if node.tag == "section":
            return "SECTION:" + node.attrib["id"]
        return node.findtext("name")

    def _resolve(self, value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Expected an ICD-10-CM code or hierarchy identifier.")
        key = value.strip().upper()
        if CM_CODE.fullmatch(key):
            key = _display(key.replace(".", ""))
        node = self.elements.get(key)
        if node is None:
            node = self.elements.get(("CHAPTER:" if key.isdigit() else "SECTION:") + key)
        if node is not None:
            return key, node, False
        plain = key.replace(".", "")
        if (
            self.titles is not None
            and CM_CODE.fullmatch(key)
            and len(plain) == 7
            and plain in self.titles
        ):
            for size in range(6, 2, -1):
                prefix = plain[:size]
                if prefix.ljust(6, "X") != plain[:6]:
                    continue
                base = self.elements.get(_display(prefix))
                if base is not None and key in self._extensions(base):
                    return key, base, True
        return key, None, False

    def _lineage(self, node):
        while node is not self.root:
            yield node
            node = self.parents[node]

    def _extensions(self, node):
        if self.titles is None or node.tag != "diag" or node.find("diag") is not None:
            return []
        stem = self._key(node).replace(".", "")
        if len(stem) > 6:
            return []
        for ancestor in self._lineage(node):
            defs = ancestor.find("sevenChrDef")
            if defs is not None:
                candidates = [
                    stem.ljust(6, "X") + item.attrib["char"] for item in defs.findall("extension")
                ]
                return [_display(c) for c in candidates if c in self.titles]
        return []

    def _item(self, node, extension=None):
        if node is self.root:
            return {"code": "ROOT", "description": "ICD-10-CM", "kind": "root", "billable": False}
        code = extension or self._key(node)
        raw = code.replace(".", "")
        return {
            "code": code,
            "description": self.titles[raw] if extension else node.findtext("desc", ""),
            "kind": "extension" if extension else node.tag,
            "billable": (None if self.titles is None else raw in self.titles)
            if node.tag == "diag"
            else False,
        }

    def children(self, code):
        key, node, extended = self._resolve(code)
        if node is None:
            return {"status": "not_found", "code": key, "children": []}, set()
        children = []
        if not extended:
            children = [self._item(child) for child in node if child in self.parents]
            children.extend(self._item(node, c) for c in self._extensions(node))
        return (
            {
                "status": "ok",
                "parent": self._item(node, key if extended else None),
                "children": children,
            },
            {entry["code"] for entry in children if entry["kind"] in ("diag", "extension")},
        )

    def verify(self, code):
        key, node, extended = self._resolve(code)
        if node is None:
            return {"status": "not_found", "found": False, "code": key}
        lineage = list(self._lineage(node))
        inherited = []
        for ancestor in lineage if extended else lineage[1:]:
            fields = _rules(ancestor)
            fields.pop("inclusionTerm", None)
            if fields:
                inherited.append({"source": self._key(ancestor), "rules": fields})
        return {
            "status": "ok",
            "found": True,
            **self._item(node, key if extended else None),
            "direct_rules": {} if extended else _rules(node),
            "ancestor_rules": inherited,
            "path": [self._key(a) for a in reversed(lineage)] + ([key] if extended else []),
        }
