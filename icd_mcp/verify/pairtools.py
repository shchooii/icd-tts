"""Pair-scoped, read-only FY2022 reference checks. No patient or prediction inputs."""

import hashlib
import re
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

PINS = {
    "icd10cm_tabular_2022.xml": "a75ebed3efc3d61a6641593fb575a1972c92cdef83eaa397990a428eda226248",
    "icd10cm_order_2022.txt": "6fd40ef6ab4860d3299578bf15fa7e2dba17d271efc3929c56b3353a45f22cc7",
}
DEP = ("codeFirst", "codeAlso", "useAdditionalCode")
TOOLS = ("read_rule", "hierarchy", "check_dependencies")
CODE = r"[A-Z][0-9][A-Z0-9](?:\.[A-Z0-9]{0,4})?"
REF = re.compile(
    r"(?<![A-Za-z0-9])("
    + CODE
    + r")(?:\s*(?:-{1,2}|to|through)\s*("
    + CODE
    + r")-?|(-))?(?![A-Za-z0-9])"
)
POS = re.compile(r"\b(?:digits?|characters?|[4-7]th)\b", re.I)
DASHES = str.maketrans("–—‑", "---")


def _dot(s):
    return s[:3] + ("." + s[3:] if len(s) > 3 else "")


def _qualifier(text, raw, stem):
    """Check explicit positional qualifiers on a matched ICD target. Unknown fails closed."""
    if not POS.search(text):
        return dict(status="none")
    t = text.translate(DASHES).lower()
    m = re.search(r"final characters?\s+-?([a-z0-9]+)\b", t)
    if m and re.fullmatch("[0-9]+", m[1]):
        required = m[1]
        observed = raw[-len(required) :]
        pos = "suffix"
    elif re.search(r"fifth to sixth characters?\b", t):
        m = re.search(r"fifth to sixth characters?\s+([0-9]{2})\b", t)
        if not m:
            return dict(status="unresolved")
        pos = "5-6"
        required = m[1]
        observed = raw[4:6]
    else:
        m = re.search(
            r"\b(fifth or sixth|fifth or six|fifth|5th|sixth|6th|seventh|7th|fourth|4th)[ -]+character\s+([0-9a-z](?:-[0-9a-z])?(?: or [0-9a-z])?)\b",
            t,
        )
        if not m:
            return dict(status="unresolved")
        spec, required = m.groups()
        if " or " in spec:
            # Fifth/sixth intent values live at the end of the printed diagnosis
            # stem. Testing either digit blindly treats a subtype as intent.
            pos = len(stem)
            if pos not in (5, 6) or not raw.startswith(stem):
                return dict(status="unresolved", required=required)
        else:
            pos = {
                "fourth": 4,
                "4th": 4,
                "fifth": 5,
                "5th": 5,
                "sixth": 6,
                "6th": 6,
                "seventh": 7,
                "7th": 7,
            }[spec]
        observed = raw[pos - 1 : pos]
    if not observed:
        return dict(status="unresolved", position=pos, required=required)
    allowed = required.upper().split(" OR ")
    ok = any(
        (x == observed or (len(x) == 3 and x[1] == "-" and x[0] <= observed <= x[2])) for x in allowed
    )
    return dict(
        status="matched" if ok else "mismatch",
        position=pos,
        required=required.upper(),
        observed=observed,
    )


def _targets(text, prefix, bill):
    for m in REF.finditer(text.translate(DASHES)):
        a, b = (v.replace(".", "") if v else "" for v in m.groups()[:2])
        if b:
            if a in prefix and b in prefix and a <= b:
                yield "range", a, b, m[0]
        elif a in prefix:
            yield ("prefix" if m[3] or a not in bill else "code"), a, "", m[0]


def _matches(raw, target):
    k, a, b, _ = target
    if k == "range":
        return raw >= a and raw[: len(b)] <= b
    if k == "prefix":
        return raw.startswith(a)
    return raw == a


def prepare(root):
    """Read the pinned edition only."""
    path = Path(root).resolve()
    return _prepare(path)


@lru_cache(maxsize=1)
def _prepare(path):
    for name, sig in PINS.items():
        if hashlib.sha256((path / name).read_bytes()).hexdigest() != sig:
            raise ValueError("FY2022 source checksum mismatch")
    order = (path / "icd10cm_order_2022.txt").read_text(encoding="cp1252").splitlines()
    bill = {z[6:13].strip(): z[77:].strip() for z in order if z[14] == "1"}
    prefix = {c[:j] for c in bill for j in range(3, len(c) + 1)}
    tree = ET.parse(path / "icd10cm_tabular_2022.xml")
    parents = {c: n for n in tree.iter() for c in n if c.tag in ("chapter", "section", "diag")}

    def label(n):
        if n.tag == "chapter":
            return "CHAPTER:" + n.findtext("name")
        if n.tag == "section":
            return "SECTION:" + n.attrib["id"]
        return n.findtext("name")

    def text(v):
        return " ".join(" ".join(v.itertext()).split())

    labels = {n: label(n) for n in parents}
    nodes = {k.replace(".", ""): n for n, k in labels.items() if n.tag == "diag"}
    descriptions = {labels[n]: n.findtext("desc") or "" for n in parents}
    directives = {}
    for n, key in labels.items():
        by = {}
        for group in n:
            fld = group.tag
            if fld not in (*DEP, "excludes1"):
                continue
            if fld == "excludes1" and n.tag != "diag":
                continue
            context = []
            for v in group:
                line = text(v)
                ranges = tuple(_targets(line, prefix, bill))
                if ranges:
                    by.setdefault(fld, []).append((line, tuple(context), ranges))
                else:
                    context.append(line)
        if by:
            directives[key] = by
    paths = {}
    stems = {}
    for raw in bill:
        stem = (
            raw
            if raw in nodes
            else next(
                raw[:j]
                for j in range(6, 2, -1)
                if raw[:j].ljust(6, "X") == raw[:6] and raw[:j] in nodes
            )
        )
        n = nodes[stem]
        chain = []
        while n in parents:
            chain.append(labels[n])
            n = parents[n]
        if stem != raw:
            chain.insert(0, _dot(raw))
        paths[_dot(raw)] = tuple(reversed(chain))
        stems[_dot(raw)] = stem
    titles = {_dot(k): v for k, v in bill.items()}
    assert len(paths) == len(titles) == 72750
    return SimpleNamespace(
        paths=paths,
        stems=stems,
        titles=titles,
        descriptions=descriptions,
        directives=directives,
        pins=PINS,
    )


def _rule_evidence(ctx, src, dst, fields, direction):
    raw = dst.replace(".", "")
    for owner in reversed(ctx.paths[src]):
        table = ctx.directives.get(owner, {})
        for f in fields:
            for line, context, targets in table.get(f, ()):
                for target in targets:
                    if not _matches(raw, target):
                        continue
                    check = _qualifier(line, raw, ctx.stems[dst])
                    if len(targets) > 1 and check["status"] != "none":
                        check = dict(status="unresolved", reason="ambiguous_qualifier_scope")
                    eligible = check["status"] in ("none", "matched")
                    scope = "direct" if owner == src else "ancestor"
                    yield dict(
                        source_code=owner,
                        scope=scope,
                        direction=direction,
                        from_code=src,
                        to_code=dst,
                        field=f,
                        text=line,
                        context=list(context),
                        target=target[3],
                        match=target[0],
                        qualifier=check,
                        applies_to_target=eligible,
                        applicability="clinical_review_required",
                        automatic_action=False,
                    )


def _hierarchy(ctx, code, peer):
    def path(c):
        return [
            dict(code=k, title=ctx.titles.get(k) or ctx.descriptions.get(k, "")) for k in ctx.paths[c]
        ]

    family = code[:3] == peer[:3]
    flags = [bool(re.search(r"\bunspecified\b", ctx.titles[x], re.I)) for x in (code, peer)]
    side = {
        (False, False): "neither",
        (True, False): "code",
        (False, True): "peer",
        (True, True): "both",
    }[tuple(flags)]
    return dict(
        state="support" if family else "unknown",
        reason="same_category" if family else "different_category",
        evidence=[
            dict(
                source_code=code,
                scope="category",
                field="hierarchy",
                direction="both",
                from_code=code,
                to_code=peer,
                text=ctx.titles[code],
                peer_title=ctx.titles[peer],
                target=peer,
                match="same_category" if family else "different_category",
                qualifier=dict(status="none"),
                unspecified_side=side,
                code_path=path(code),
                peer_path=path(peer),
                applicability="structural_only",
                automatic_action=False,
            )
        ],
    )


def inspect_pair(ctx, tool, code, peer):
    """state describes an explicit pair-level signal, never a submission decision."""
    if tool not in TOOLS:
        raise ValueError("Unsupported pair tool")
    if code not in ctx.titles or peer not in ctx.titles:
        return dict(state="unknown", reason="invalid_code", evidence=[])
    if code == peer:
        return dict(state="unknown", reason="same_code", evidence=[])
    if tool == "hierarchy":
        return _hierarchy(ctx, code, peer)
    excl = tool == "read_rule"
    evidence = list(_rule_evidence(ctx, code, peer, ("excludes1",) if excl else DEP, "code_to_peer"))
    if excl:
        evidence.extend(_rule_evidence(ctx, peer, code, ("excludes1",), "peer_to_code"))
    valid = [r for r in evidence if r["applies_to_target"]]
    if valid:
        reason = (
            "excludes1_target"
            if excl
            else (
                "direct_dependency"
                if any(r["scope"] == "direct" for r in valid)
                else "ancestor_dependency"
            )
        )
        return dict(state="conflict" if excl else "support", reason=reason, evidence=evidence)
    reason = "no_explicit_target"
    if evidence:
        reason = (
            "qualifier_unresolved"
            if any(r["qualifier"]["status"] == "unresolved" for r in evidence)
            else "qualifier_mismatch"
        )
    return dict(state="unknown", reason=reason, evidence=evidence)
