"""Bind Extract citations to the note. No generative rewriting or fuzzy matching."""

import copy
import re

from ..common import digest, norm
from ..discovery import DISCOVERY
from ..doc_mcp import canonical_name


def anchors(text, quote):
    if not quote.strip():
        return ()
    pattern = r"\s+".join(re.escape(w) for w in quote.split())
    return tuple((m.start(), m.end()) for m in re.finditer(pattern, text, re.I))


def tagged(d, q):
    out = []
    for i, v in enumerate(q["evidence"], 1):
        span = v["span"]
        matches = anchors(d["text"], span)
        z = dict(v, id="E" + str(i), location="unlocated")
        if len(matches) == 1:
            a, b = matches[0]
            z.update(location="unique", offsets=[a, b], exact_source=d["text"][a:b])
        elif matches:
            z.update(location="ambiguous", possible_offsets=matches)
        out.append(z)
    return out


def lines(text):
    parts = [v for v in re.split(r"(?<=[.!?])(?=[ \t])|(?<=\n)", text) if v]
    assert "".join(parts) == text
    return {f"s_{i:04d}": s for i, s in enumerate(parts, 1)}


def packet(d, q, b, *, profile="original"):
    note = lines(d["text"])
    ev = tagged(d, q)
    ids = [e["id"] for e in ev if e["location"] == "unique"] + [k for k, s in note.items() if s.strip()]
    if not ids or (profile == "original" and len(q["candidates"]) != 30):
        raise ValueError("Missing note or unexpected original candidate count")
    if profile == "krel":
        codes = [norm(c) for c in q["candidates"]]
        if not codes or len(set(codes)) != len(codes) or any(c not in b for c in codes):
            raise ValueError("Expected unique FY2022 candidate codes from one nonempty pool")
        q = dict(q, candidates=codes)
    return dict(
        note=note, query=q["query"], citations=ev, ranked={c: b[c] for c in q["candidates"]}
    ), ids


def canonical(name, args):
    a = copy.deepcopy(args)
    for k in ("code", "other"):
        if k in a:
            a[k] = norm(a[k].rstrip("-"))
    if name == "compare_codes":
        a["code"], a["other"] = sorted((a["code"], a["other"]))
    if name in DISCOVERY or name == "search_guideline":
        a.setdefault("page", 1)
    if "term" in a:
        a["term"] = " ".join(a["term"].lower().split())
    if "keywords" in a:
        a["keywords"] = canonical_name(a["keywords"])
    return a


def key(name, a):
    return digest([name, sorted(a.items())])
