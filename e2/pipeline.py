"""One admission at a time. IDs are assigned before the E2 section filter."""

from prompts.e2.render import e2_requests

from .align import segments
from .questions import one_document

ON = {
    "include_kinds": ["condition", "symptom", "status", "medication"],
    "use_model_search": True,
    "dual_search_resolved": True,
}


def prepare(text):
    """Build the original s_XXXX mapping, preserving whitespace within each span."""
    return {'s_'+str(n+1).zfill(4):dict(section_metadata=s.section,text=text[s.start:s.stop])
            for n,s in enumerate(segments(text))}


def requests(text):
    """Yield (group, chat messages, dynamic JSON schema) for this note."""
    yield from e2_requests(prepare(text))


def plan_document(text, findings, *, length_failed=False):
    """Map group-ordered findings to question panels, their audit and search keys."""
    # An empty model response still allows PMH completion. A failed context does not.
    if length_failed:
        return {}, {"queries": {}}, {}
    panels, audit = one_document(text, findings, ON)
    keys = {}
    for row in audit["queries"].values():
        for term in row["terms"]:
            if term not in keys:
                keys[term] = "r" + str(len(keys) + 1)
        row["rank_keys"] = [keys[term] for term in row["terms"]]
    return panels, audit, keys
