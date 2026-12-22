"""Collect the original five evidence blocks, with an explicit search fallback."""

from .cm_settings import SYSTEM, VERSION

BLOCKS = {
    "entry": "check",
    "notes": "read_rule",
    "family": "hierarchy",
    "index": "index",
    "guideline": "guideline",
}


def collect(client, unit):
    blocks, events = {}, []
    for name, tool in BLOCKS.items():
        field = "code" if name in ("entry", "notes", "family") else "search"
        while True:
            key = "code" if field == "code" else "term"
            result = client.call(tool, system=SYSTEM, version=VERSION, **{key: unit[field]})
            events.append(dict(tool=tool, source=field, result=result))
            if result["status"] == "ok":
                blocks[name] = result["block"]
            elif result["status"] != "empty":
                raise ValueError("Reference lookup failed for " + name)
            elif name == "index" and field == "search":
                field = "concept"
                continue
            break
    if "entry" not in blocks:
        raise ValueError("Missing FY2022 entry")
    return dict(unit, blocks=blocks), events
