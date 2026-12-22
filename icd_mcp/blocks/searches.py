"""Question-level projections of the frozen public reference search routes."""

import re
from collections import defaultdict
from math import log

# final2/final3 tools.py and optional_tools.py, frozen/title_filter.py.
TITLE_PAGE = 5
PASSAGE_LIMIT = 400


def terms(query):
    return list(dict.fromkeys(re.findall(r"[a-z0-9]+", query.lower())))


_FUNCTION = set("a an the of in for to at is as and or by on it this that are does be from".split())
_GENERIC = set(
    """left right bilateral unilateral unspecified other specified unknown
    NOS NEC with without stage type level initial subsequent encounter sequela
    acute chronic mild moderate severe primary secondary personal family history
    status disease disorder condition due any diagnosis code codes coding
    episode site part presence absence complications complication unspecified""".lower().split()
)


def _anchors(words):
    return {w for w in words if w.isalpha() and len(w) > 1} - _GENERIC - _FUNCTION


# Lexical search alternatives, never an inference that the alternatives apply.
# In particular postoperative does not establish a hemorrhage.
_ALIASES = (
    ("postoperative", "postprocedural", "postsurgical"),
    ("exertion", "exertional"),
    ("dyspnoea", "dyspnea", "shortness of breath"),
    ("decrease", "decreased", "reduced"),
    ("sensation", "sensory"),
    ("replacement", "prosthetic", "artificial"),
    ("anemia", "anaemia"),
    ("hemorrhage", "haemorrhage"),
    ("edema", "oedema"),
    ("htn", "hypertension"),
    ("ckd", "chronic kidney disease"),
    ("copd", "chronic obstructive pulmonary disease"),
    ("gerd", "gastroesophageal reflux disease"),
    ("mi", "myocardial infarction"),
    ("dm", "diabetes mellitus"),
)
_NORMAL = {value: group[0] for group in _ALIASES for value in group}
_PHRASES = [(v, k) for v, k in _NORMAL.items() if " " in v]


def _lexical(text):
    value = " ".join(terms(text))
    for phrase, token in _PHRASES:
        value = re.sub(r"\b" + phrase + r"\b", token, value)
    return frozenset(_NORMAL.get(t, t) for t in value.split() if t not in _FUNCTION)


class TitleSearch:
    """FableDoc._rank without candidate affinity. A question has no anchor code."""

    def __init__(self, book, xml, wording):
        self.entries = []
        self.postings = defaultdict(list)

        def add(raw, field, text):
            features = _lexical(text)
            for word in features:
                self.postings[word].append(len(self.entries))
            self.entries.append((raw, field, set(terms(text)), features))

        for raw, title in book.items():
            add(raw, "title", title)
        for raw, node in xml.items():
            if raw in book:
                for field in ("includes", "inclusionTerm"):
                    for item in node.findall(field + "/note"):
                        add(raw, field, wording(item))

    def first_page(self, term):
        features = _lexical(term)
        content = _anchors(features) or features
        ids = set().union(*(self.postings.get(w, ()) for w in content))
        raw = set(terms(term)) - _FUNCTION
        weights = {
            w: log((1 + len(self.entries)) / (1 + len(self.postings.get(w, ()))))
            for w in sorted(features)
        }
        best = {}
        for i in sorted(ids):
            key, field, literal, seen = self.entries[i]
            score = (
                features <= seen,
                sum(v for w, v in weights.items() if w in seen),
                raw <= literal,
                -len(seen - features),
                field == "title",
            )
            if key not in best or score > best[key]:
                best[key] = score
        ranked = sorted(sorted(best), key=best.get, reverse=True)
        return ranked[:TITLE_PAGE], len(ranked) > TITLE_PAGE


# frozen/focus.py, frozen/legacy_views.py. Preserve the exceptions for with/without.
def tokens(text):
    return re.findall("[a-z0-9]+", text.lower())


GENERIC = set(
    "a the of and or in to for on at is from with without use none unspecified other code notes diagnosis rule condition disease type disorder unspecified excludes excludes1 excludes2 includes inclusionterm patient current additional".split()
)
STOP = GENERIC | set(
    "how does when should can what was which where if who are as be do with this may has it have be being clinical admission determine related apply inpatient".split()
)


def words(s):
    return set(tokens(s)) - (STOP - {"without", "with"})


class Guidelines:
    """AdvisoryDoc exact heading and focused_guideline coherent topic rankings."""

    def __init__(self, sections):
        if len({row["section"] for row in sections}) != 453:
            raise ValueError("Incorrect FY2022 guideline index")
        self.sections = []
        for row in sections:
            if row["heading_only"]:
                continue
            heading = row["heading"]
            short = re.sub(r"^\s*(?:[A-Za-z]|[0-9]+)[.)]\s+", "", heading)
            exact = (set(tokens(heading)), set(tokens(short)))
            body = row["body"]
            # Keep exact source offsets. Never stitch unrelated parts of the PDF.
            bounds = [0] + [m.end() for m in re.finditer(r"(?<=[.!?])\s+|\n\n+", body)]
            bounds += [len(body)]
            sentences = [set(tokens(body[a:b])) for a, b in zip(bounds, bounds[1:])]
            self.sections.append((row["section"], exact, words(heading), body, bounds, sentences))

    def rank(self, term):
        literal, query = set(tokens(term)), words(term)
        if not literal:
            return []
        matches = []
        for section, exact, heading, body, bounds, sentences in self.sections:
            if literal in exact or term.strip().upper() == section:
                tier = 0
            elif not query:
                continue
            elif query == heading:
                tier = 1
            elif query <= heading:
                tier = 2
            elif any(query <= sentence for sentence in sentences):
                tier = 3
            else:
                continue
            # Select the first best-matching sentence, just as in the earlier
            # short() excerpt. Break tied sections in official source order.
            anchor = max(range(len(sentences)), key=lambda i: len(sentences[i] & (query or literal)))
            matches.append((tier, section, body, bounds, anchor))
        return sorted(matches, key=lambda x: x[0])

    def lookup(self, term, size):
        ranked = self.rank(term)
        if not ranked:
            return None, False
        excerpts = []
        for _, section, body, bounds, anchor in ranked[:2]:
            excerpts.append([section, body, bounds, anchor, anchor + 1])

        def render():
            return [
                dict(section=section, text=body[bounds[left] : bounds[right]].strip())
                for section, body, bounds, left, right in excerpts
            ]

        # Start at the matching sentences, then grow contiguous passages, sharing
        # the common budget between sections. Do not fill space with unrelated hits.
        block = render()
        if size(block) > PASSAGE_LIMIT:
            if len(excerpts) > 1:
                excerpts.pop()
                block = render()
            if size(block) > PASSAGE_LIMIT:
                raise ValueError("FY2022 sentence exceeds the guideline block limit")

        while True:
            advanced = False
            for span in excerpts:
                for edge, delta in [(4, 1), (3, -1)]:
                    if 0 <= span[edge] + delta < len(span[2]):
                        span[edge] += delta
                        candidate = render()
                        if size(candidate) <= PASSAGE_LIMIT:
                            block = candidate
                            advanced = True
                        else:
                            span[edge] -= delta
            if not advanced:
                break
        clipped = any(left != 0 or right != len(bounds) - 1 for _, _, bounds, left, right in excerpts)
        return block, clipped or len(ranked) > len(block)
