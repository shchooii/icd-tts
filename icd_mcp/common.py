"""Frozen distinctions, normalizers and JSON conventions shared by agent and server."""

import hashlib
import json
import re
from collections import Counter


def raw(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


def digest(x):
    return hashlib.sha256(raw(x).encode()).hexdigest()


def norm(z):
    return z.upper().replace(".", "")


def obj(**fields):
    return dict(type="object", properties=fields, required=list(fields), additionalProperties=False)


def enum(*args):
    return dict(type="string", enum=list(args))


def charge(ev):
    total = Counter()
    for j, e in enumerate(ev):
        total.update(
            model_calls=e["calls"],
            failed_requests=int(e["status"] != "ok"),
            retries=int(j > 0),
            model_seconds=e["seconds"],
            **{k: e[k] for k in ["input_tokens", "cached_tokens", "output_tokens", "thinking_tokens"]},
        )
        if j:
            total.update(
                retry_input=e["input_tokens"],
                retry_output=e["output_tokens"],
                retry_cached=e["cached_tokens"],
            )
        if e["status"] != "ok":
            total["error_" + e["status"]] += 1
        if j and e["status"] == "ok":
            total["recovered"] += 1
    return total


RULES = ["includes", "inclusionTerm", "excludes1", "excludes2", "notes", "sevenChrDef", "sevenChrNote"]
LABELS = {
    "laterality": (
        r"right and left|left and right|bilateral|unilateral|right|left|unspecified side",
        "Which side is documented for the affected structure?",
    ),
    "course": (
        r"acute on chronic|acute and chronic|acute|subacute|chronic|recurrent|persistent|paroxysmal|intermittent|permanent",
        "Which time course is documented for this episode?",
    ),
    "stage": (
        r"(?:stage|grade|class|degree) (?:[0-9]+[a-z]?|[ivx]+|one|two|three|four|five|unspecified)|end stage",
        "Which stage, grade or class is explicitly documented for this condition?",
    ),
    "severity": (
        r"moderately severe|mild|moderate|severe|profound|complete|incomplete|partial",
        "Which severity is explicitly supported for the same finding?",
    ),
    "site": (
        r"anterior|posterior|proximal|distal|lateral|medial|central|upper|lower|shoulder|elbow|wrist|hand|knee|hip|ankle|foot|cervical|lumbar|thoracic|sacral|unspecified site",
        "Which structure and location does the finding involve?",
    ),
    "encounter": (
        r"initial encounter(?: for [^,]+)?|subsequent encounter(?: for [^,]+)?|sequela",
        "Which encounter phase and any stated healing qualifier apply to this event?",
    ),
    "type": (
        r"type (?:[0-9]+[a-z]?|[ivx]+|one|two|unspecified)|combined systolic and diastolic|systolic|diastolic",
        "Which subtype is documented for the same concept?",
    ),
    "complication": (
        r"(?:with(?:out)?|complicated by|due to|associated with) [^,]+",
        "Is the named complication or causal link actually supported for this condition? Do not infer a link from co-occurrence.",
    ),
    "status": (
        r"personal history of|family history of|long term \(current\) use of|presence of|dependence on|in remission|in exacerbation",
        "Does the note establish the indicated status and timing for the same person and event?",
    ),
    "morphology": (
        r"nondisplaced|displaced|open|closed|traumatic|nontraumatic",
        "Which documented morphology or mechanism applies to the same lesion?",
    ),
    "specificity": (
        r"other specified|unspecified|not elsewhere classified|not otherwise specified|other",
        "Does the source name a specific subtype? Distinguish missing detail from a stated alternative.",
    ),
}


def tokens(text):
    return re.findall("[a-z0-9]+", text.lower())


def clean_phrase(text):
    return " ".join(tokens(text))


GENERIC = set(
    "a the of and or in to for on at is from with without use none unspecified other code notes diagnosis rule condition disease type disorder unspecified excludes excludes1 excludes2 includes inclusionterm patient current additional".split()
)


def clause(row):
    return row.get("term") or row.get("text") or row.get("description", "")


KREL = {"codeFirst": "code_first", "useAdditionalCode": "use_additional_code", "codeAlso": "code_also"}
STOP = GENERIC | set(
    "how does when should can what was which where if who are as be do with this may has it have be being clinical admission determine related apply inpatient".split()
)


def words(s):
    return set(tokens(s)) - (STOP - {"without", "with"})


def narrow_compare(a, b, book):
    if not b or a == b:
        return {}
    headings = {a: book[a], b: book[b]}
    out = {}
    for axis, (pat, question) in LABELS.items():
        rx = re.compile(r"\b(?:" + pat + r")\b", re.I)
        spans = {k: [m.group() for m in rx.finditer(v)] for k, v in headings.items()}
        if [i.lower() for i in spans[a]] == [i.lower() for i in spans[b]]:
            continue
        same = len({clean_phrase(rx.sub(" ", v)) for v in headings.values()}) == 1
        if not same and a[:3] != b[:3]:
            continue
        scope = "contrast" if same and all(spans.values()) else "partial"
        out[axis] = dict(
            axis=axis,
            question=question,
            qualifiers=spans,
            scope=scope,
            caution="An unmentioned qualifier is unknown. Check other distinctions separately.",
        )
    return out


def tool(name, description, properties, required=()):
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
    }
