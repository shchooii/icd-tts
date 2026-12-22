"""Alphabetic Index code markers, including category prefixes ending in .-."""

import re


def identifiers(item):
    for x in (item, *item.get("fields", []), *item.get("cells", [])):
        raw = x.get("value") or x.get("code")
        if type(raw) is str and re.fullmatch(
            r"[A-Z][0-9][0-9A-Z](?:(?:[.][0-9A-Z]{1,4})?-?|[.]-)", raw.upper()
        ):
            yield raw.upper()
