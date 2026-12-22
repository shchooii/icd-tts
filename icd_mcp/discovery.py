"""Paged access to official FY2022 index, title and hierarchy. No vector backend."""

import re
from collections import Counter

from .common import norm


def choice(*names):
    return dict(type="string", enum=list(names))


TEXT = dict(type="string", minLength=1)
DISCOVERY = {
    "index": dict(kind=choice("main", "drug", "neoplasm", "external"), term=TEXT),
    "subterms": dict(entry_id=TEXT),
    "titles": dict(field=choice("title", "inclusion"), term=TEXT),
    "hierarchy": dict(code=TEXT, direction=choice("parents", "children", "siblings")),
}
DESCRIPTIONS = {
    "index": "Find an official index entry or specialty table by a short documented term.",
    "subterms": "Follow one previously returned index entry to its direct subterms.",
    "titles": "Find official titles or inclusion terms containing every search word. Specify the documented modifier for a narrower lookup.",
    "hierarchy": "Inspect parents, children or siblings of a proposed or returned code.",
}
PAGE = 5


def codes_in(items):
    for r in items:
        for v in [r, *r.get("fields", []), *r.get("cells", [])]:
            z = v.get("code")
            if z and isinstance(z, str) and not z.endswith("-"):
                yield norm(z.strip())


def locate(name, a):
    if name == "index":
        return ("index", a["kind"], dict(query=a["term"]))
    if name == "subterms":
        return ("index", "subterms", dict(parent_id=a["entry_id"]))
    if name == "titles":
        return ("titles", a["field"], dict(query=a["term"]))
    return ("hierarchy", a["direction"], dict(code=a["code"]))


def browse(doc, name, a):
    # A page only advances the upstream cursor if no buffered results remain.
    # The outer document cache serves exact page replays across queries.
    group, action, args = locate(name, a)
    key = (group, action, tuple(sorted(args.items())))
    pages = doc.buffers.setdefault(key, dict(rows=[], next_page=1))
    start = (a["page"] - 1) * PAGE
    backend = doc.backend
    backend.calls = Counter()
    backend.rows = 0
    try:
        while start + PAGE > len(pages["rows"]) and pages["next_page"] is not None:
            page = pages["next_page"]
            z = backend.rpc(group, action, **args, **({"page": page} if page > 1 else {}))
            rows = z["results"]
            if (group, action) == ("hierarchy", "parents"):
                rows = [
                    dict(
                        code=v, description=backend.rpc("hierarchy", "check", code=v).get("description")
                    )
                    for r in rows
                    for v in [norm(r["code"])]
                    if re.fullmatch("[A-Z][0-9][A-Z0-9]{1,5}", v)
                ]
            if group == "hierarchy":
                rows = [r for r in rows if norm(r.get("code", "")) != a["code"]]
            nxt = z.get("next_page")
            if nxt is not None and nxt <= page:
                raise RuntimeError("upstream cursor failed to advance")
            pages["rows"].extend(rows)
            pages["next_page"] = nxt
    finally:
        doc.ledger["source_rpc"] += sum(backend.calls.values())
    rows = pages["rows"][start : start + PAGE]
    more = len(pages["rows"]) > start + PAGE or pages["next_page"] is not None
    return dict(
        status="ok" if rows else "no_information",
        source="FY2022 ICD-10-CM " + group,
        action=action,
        items=rows,
        page=a["page"],
        next_page=a["page"] + 1 if more else None,
    )
