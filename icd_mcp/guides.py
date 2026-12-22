"""Build, validate and optionally cache both archived FY2022 guide editions."""

import argparse
import hashlib
import json
import re
import subprocess
from bisect import bisect_right
from pathlib import Path

from .assets import pinned

OLD_HASH = "07965cb5c352de5dcd15377248105d98d9fb4d5bcbb80004dc1d80cc16374bb7"
GUIDE_HASH = "632d739ecf7bb35875aba30dba88ed64090d381dc1c16e58c6edcbe77b4daf87"
RESTORED = {"I.C.9.A.2", "I.C.9.A.3", "I.C.10.D", "I.C.13.D"}


def require(test, label):
    if not test:
        raise ValueError(label)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def key(text):
    return re.sub("[^a-z0-9]", "", text.lower())


class CMGuidelines:
    def __init__(self, path):
        from pypdf import PdfReader

        self.reader = PdfReader(path)
        self.sections = {}
        self._outline(self.reader.outline, "")

    def _page(self, index):
        return self.reader.pages[index].extract_text() or ""

    def _outline(self, nodes, parent):
        last = parent
        for pos, item in enumerate(nodes, 1):
            if isinstance(item, list):
                self._outline(item, last)
                continue
            title = " ".join(item.title.split())
            if not parent:
                top = re.match(r"Section\s+(IV|I{1,3})\b", title, re.I)
                if top:
                    last = top[1].upper()
                elif title == "Appendix I":
                    last = "APPENDIX1"
                elif title.startswith("Present on Admission"):
                    last = "POA"
                else:
                    last = "COVER" if pos == 1 else f"REF{pos}"
            else:
                child = re.match(r"\(?([a-z]|[0-9]+|i{1,3}|iv)[.)]\s", title, re.I)
                if child:
                    last = f"{parent}.{child[1].upper()}"
            # Some FY2020 headings have a paragraph bookmark before the child
            # list. Keep the paragraph readable without replacing the heading.
            key = last if not parent or child else f"{last}.REF{pos}"
            page = self.reader.get_destination_page_number(item)
            if page is None or page < 0 or key in self.sections:
                raise ValueError("Ambiguous or missing CM bookmark location")
            self.sections[key] = (page, title)


def legacy(g):
    pages = []
    starts = []
    text = ""
    for i in range(g.sections["I"][0], g.sections["IV"][0] + 1):
        starts.append(len(text))
        pages.append(i + 1)
        text += (
            "\n".join(
                line
                for line in g._page(i).splitlines()
                if not line.strip().startswith(("ICD-10-CM Official Guidelines", "Page ", "FY 2022"))
            )
            + "\n"
        )
    positions = [m.start() for m in re.finditer("[a-z0-9]", text, re.I)]
    clean = key(text)
    assert len(clean) == len(positions)
    matches = []
    ambiguous = []
    for code, (page, label) in g.sections.items():
        if not (code.split(".")[0] in ["I", "II", "III"] or code == "IV"):
            continue
        first = pages.index(page + 1)
        lo = starts[first]
        hi = starts[first + 1] if first + 1 < len(pages) else len(text)
        pos = [
            positions[m.start()]
            for m in re.finditer(re.escape(key(label)), clean)
            if lo <= positions[m.start()] < hi
        ]
        if len(pos) != 1:
            ambiguous.append((code, page + 1))
            continue
        matches.append((pos[0], code, page + 1, label))
    matches.sort()
    parts = []
    for (a, k, p, h), (b, k2, p2, h2) in zip(matches, matches[1:]):
        if k == "IV" or a == b:
            continue
        # If a bookmark has no reliable boundary, return a heading only for affected material.
        end = pages[bisect_right(starts, b - 1) - 1]
        uncertain = any(p <= v <= end for _, v in ambiguous)
        parts.append(
            dict(
                section=k,
                heading=h,
                pages=[p, end],
                body=text[a:b].strip() if not uncertain else "",
                boundary="uncertain" if uncertain else "exact",
                following=k2,
            )
        )
    return parts, ambiguous


def repaired(guide, pdf, old):
    anchors = [
        (code, p + 1, h)
        for code, (p, h) in guide.sections.items()
        if code.split(".")[0] in ("I", "II", "III") or code == "IV"
    ]
    require(anchors[0][0] == "I" and anchors[-1][0] == "IV", "Expected I–III and IV sentinel")
    pages = (
        subprocess.check_output(["pdftotext", "-layout", "-enc", "UTF-8", str(pdf), "-"])
        .decode()
        .split("\f")
    )
    lines = []
    for p in range(anchors[0][1], anchors[-1][1] + 1):
        rows = [s.strip() for s in pages[p - 1].splitlines() if s.strip()]
        require(
            [key(s) for s in rows[-3:]]
            == ["icd10cmofficialguidelinesforcodingandreporting", "fy2022", f"page{p}of115"],
            "Footer mismatch on page " + str(p),
        )
        lines.extend((p, s) for s in rows[:-3])
    # Normalizing a whole page into a continuous stream turns mid-sentence text
    # into false duplicate headings. Match only at the start of a rendered line.
    # The next matching bookmark closes each interval, even on the same page.
    starts = []
    for code, p, title in anchors:
        token = key(title)
        hits = []
        for i, (page, line) in enumerate(lines):
            if page != p or not key(line) or not token.startswith(key(line)):
                continue
            joined = ""
            for j in range(i, len(lines)):
                joined += key(lines[j][1])
                if len(joined) >= len(token):
                    if joined == token:
                        hits.append(i)
                    break
        require(len(hits) == 1, f"Unresolved header {code} page {p} hits={hits}")
        starts.append(hits[0])
    require(starts == sorted(set(starts)) and starts[0] == 0, "Non-monotone guide")
    rows = []
    for i, (code, p, title) in enumerate(anchors[:-1]):
        span = lines[starts[i] : starts[i + 1]]
        body = "\n".join(" ".join(line.split()) for _, line in span)
        rows.append(
            dict(
                section=code,
                heading=title,
                pages=[p, span[-1][0]],
                body=body,
                boundary="exact",
                following=anchors[i + 1][0],
                heading_only=key(body) == key(title),
            )
        )
    ids = [r["section"] for r in rows]
    require(
        len(rows) == len(set(ids)) == 453 and set(ids) - old.keys() == RESTORED,
        "Unexpected section count",
    )
    require([c for c in ids if c in old] == list(old), "Legacy ID or order changed")
    require(
        " ".join(" ".join(r["body"].split()) for r in rows)
        == " ".join(" ".join(line.split()) for _, line in lines[: starts[-1]]),
        "Body coverage failure",
    )
    checked = 0
    for r in rows:
        code = r["section"]
        r["children"] = [c for c in ids if c.rpartition(".")[0] == code]
        require(not r["heading_only"] or r["children"], "Empty leaf " + code)
        if code in old and old[code]["boundary"] == "exact":
            require(key(r["body"]) == key(old[code]["body"]), "Changed legacy content " + code)
            checked += 1
    require(checked == 434, "Reference mismatch")
    return rows


def load_guides(root, *, updated=False, save=False):
    """Validate even pre-built files. Never overwrite an existing cache."""
    root = Path(root).resolve()
    cache = root / ("guide_v2.json" if updated else "guide.json")
    expected = GUIDE_HASH if updated else OLD_HASH
    if cache.exists():
        raw = cache.read_bytes()
        require(digest(raw) == expected, f"Unexpected guide file {cache.name}")
        return json.loads(raw)
    pdf = pinned(root, "10cmguidelines-FY2022-April 1 update 2-3-22.pdf")
    guide = CMGuidelines(pdf)
    if updated:
        old = load_guides(root)
        rows = repaired(guide, pdf, {row["section"]: row for row in old})
    else:
        rows, _ = legacy(guide)
    raw = (json.dumps(rows, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    require(digest(raw) == expected, "Guide regeneration mismatch for " + cache.name)
    if save:
        with cache.open("xb") as stream:
            stream.write(raw)
    return rows


def sections(root):
    exact = {
        r["section"]: r for r in load_guides(root) if r["boundary"] == "exact" and r["body"].strip()
    }
    require(len(exact) == 434, "Unexpected original guide coverage")
    return exact


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    args = parser.parse_args()
    for updated in (False, True):
        rows = load_guides(args.assets, updated=updated, save=True)
        print(
            "guide_v2.json" if updated else "guide.json",
            len(rows),
            "sections,",
            sum(r["boundary"] == "exact" for r in rows),
            "exact",
        )
