"""Source segmentation and legacy matching for discharge notes.

No ICD vocabulary, annotations or candidate ranks are needed. All character
offsets refer to the unmodified local note, with exclusive stop coordinates.
"""
from collections import Counter
from difflib import SequenceMatcher
from dataclasses import dataclass
import re

MIN_COVERAGE = .60
WORD = re.compile(r"[A-Za-z0-9]+")
HEADER = re.compile(r"^\s*([A-Za-z][A-Za-z /&()'-]*):\s*$")
BULLET = re.compile(r"^\s*(?:[-*•#]+|\d+[.)])\s*")
SECTION = {
    'past medical history':'PMH', 'pmh':'PMH', 'medical history':'PMH',
    'past surgical history':'PSH', 'surgical history':'PSH', 'psh':'PSH',
    'family history':'FH', 'fh':'FH', 'social history':'SH',
    'history of present illness':'HPI', 'hpi':'HPI',
    'brief hospital course':'Hospital course', 'hospital course':'Hospital course',
    'discharge diagnosis':'Discharge diagnoses', 'discharge diagnoses':'Discharge diagnoses',
    'medications': 'Medications',
    'medications on admission': 'Medications',
    'admission medications': 'Medications',
    'home medications': 'Medications',
    'current medications': 'Medications',
    'medications at home': 'Medications',
    'discharge medications': 'Medications',
    'medications on discharge': 'Medications',
    'medications on transfer': 'Medications',
    'medications on transfer to icu': 'Medications',
    'medication list': 'Medications',
    'meds': 'Medications',
    'discharge meds': 'Medications',
    'meds on admission': 'Medications',
    'medications prior to admission': 'Medications',
    'outpatient medications': 'Medications',
    'medications at discharge': 'Medications',
    'pertinent results': 'Labs and imaging',
    'laboratory data': 'Labs and imaging',
    'labs': 'Labs and imaging',
    'laboratory results': 'Labs and imaging',
    'pertinent labs': 'Labs and imaging',
    'pertinent lab results': 'Labs and imaging',
    'lab results': 'Labs and imaging',
    'laboratory studies': 'Labs and imaging',
    'pertinent laboratory data': 'Labs and imaging',
    'pertinent laboratory results': 'Labs and imaging',
    'laboratory values': 'Labs and imaging',
    'imaging': 'Labs and imaging',
    'imaging studies': 'Labs and imaging',
    'imaging results': 'Labs and imaging',
    'radiology': 'Labs and imaging',
    'radiology results': 'Labs and imaging',
    'diagnostic studies': 'Labs and imaging',
    'diagnostic results': 'Labs and imaging',
    'results': 'Labs and imaging',
    'radiographic studies': 'Labs and imaging',
    'laboratory and radiology results': 'Labs and imaging',
    'lab data': 'Labs and imaging',
    'physical exam': 'Physical exam',
    'physical examination': 'Physical exam',
    'admission physical exam': 'Physical exam',
    'physical exam on admission': 'Physical exam',
    'admission exam': 'Physical exam',
    'exam': 'Physical exam',
    'physical examination on admission': 'Physical exam',
    'discharge exam': 'Physical exam',
    'discharge physical exam': 'Physical exam',
    'physical exam on discharge': 'Physical exam',
    'allergy': 'Allergies',
    'allergies': 'Allergies',
    'drug allergies': 'Allergies',
    'allergies and adverse reactions': 'Allergies',
    'clinical course': 'Hospital course',
    'course in hospital': 'Hospital course',
    'hospital course by problem': 'Hospital course',
    'brief summary of hospital course': 'Hospital course',
    'hospital course by system': 'Hospital course',
    'inpatient course': 'Hospital course',
    'course of hospitalization': 'Hospital course',
    'review of systems': 'Review of systems',
    'ros': 'Review of systems',
    'review of system': 'Review of systems',
    'systems review': 'Review of systems',
}
ABBR = {'HTN':'hypertension', 'HLD':'hyperlipidemia', 'COPD':'chronic obstructive pulmonary disease',
        'GERD':'gastroesophageal reflux disease','DM':'diabetes mellitus',
        'DM2':'type 2 diabetes mellitus','T2DM':'type 2 diabetes mellitus',
        'CHF':'congestive heart failure','CAD':'coronary artery disease',
        'CKD':'chronic kidney disease', 'AKI':'acute kidney injury',
        'OSA':'obstructive sleep apnea','PVD':'peripheral vascular disease',
        'DVT':'deep vein thrombosis','BPH':'benign prostatic hyperplasia',
        'UTI':'urinary tract infection','AFIB':'atrial fibrillation',
        'CVA':'cerebrovascular accident','TIA':'transient ischemic attack'}
HISTORY = re.compile(r"\b(?:remote|resolved|quit|former|prior|previous(?:ly)?|h/o|hx of|history of|in remission|in (?:19|20)\d\d)\b",re.I)
STATUS = re.compile(r"\b(?:s/p|status post|postoperative|implant(?:ed)?|prosthe\w+|replacement)\b",re.I)
SKIP = re.compile(r"^(?:none\b|no\b|denies\b|noncontributory|negative\b|n/?a\b|unknown\b|not available|unremarkable|see (?:above|below)|family history)",re.I)

def tokens(s):
    return WORD.findall(s.casefold())

def coverage(phrase, evidence):
    terms=Counter(tokens(phrase))
    return sum((terms & Counter(tokens(' '.join(evidence)))).values())/max(1,sum(terms.values()))

@dataclass(frozen=True)
class Span:
    start: int
    stop: int
    section: str

def segments(text):
    """Join hard-wrapped prose or bullet continuations, keeping source offsets."""
    items=[]
    section='Other'
    block=[]
    def flush():
        if not block:
            return
        a,b=block[0][0],block[-1][1]
        block.clear()
        if section in ('PMH','PSH'):
            items.append(Span(a,b,section))
            return
        p=a
        for m in re.finditer(r'(?<=[.!?])\s+(?=[A-Z#])',text[a:b]):
            if re.search(r'\b(?:Dr|Mrs?|Ms|vs|Pt|No|St|Hx|[0-9]+)\.$',text[p:a+m.start()],re.I):
                continue
            items.append(Span(p,a+m.start(),section))
            p=a+m.end()
        if b>p:
            items.append(Span(p,b,section))
    for line in re.finditer(r'[^\r\n]*(?:\r?\n|$)',text):
        value=line[0].strip()
        head=HEADER.fullmatch(value)
        if head or not tokens(value):
            flush()
            if head:
                name=' '.join(head[1].lower().split())
                section=SECTION.get(name,'Other')
            continue
        a=line.start()+len(line[0])-len(line[0].lstrip())
        if block:
            previous=text[slice(*block[-1])]
            first=text[slice(*block[0])]
            bare_list=section in ('PMH','PSH') and not BULLET.match(first)
            continuation=previous.endswith((',', ';','/','-')) or re.search(r'\b(?:and|with|for|of|to|due to)$',previous,re.I)
            if BULLET.match(value) or re.match(r'^[a-zA-Z ]{1,32}:',value) or (bare_list and not continuation) or previous.endswith(('.', '!', '?')):
                flush()
        block.append((a,a+len(value)))
    flush()
    return items

def one_typo(a,b):
    # A long medical word with a single insertion, deletion or substitution.
    if min(len(a),len(b))<7 or not a.isalpha() or not b.isalpha() or abs(len(a)-len(b))>1:
        return False
    if len(a)==len(b):
        return sum(x!=y for x,y in zip(a,b))==1
    if len(a)>len(b):
        a,b=b,a
    return any(a==b[:i]+b[i+1:] for i in range(len(b)))

def match(text,spans,row):
    """Choose by content first. An existing ID only breaks ties among matches."""
    phrase=row['concept']
    wanted=tokens(phrase)
    old=row['verbatim']
    candidates=[]
    if not wanted:
        return [],False
    def put(parts,exact,typo=False):
        evidence=[text[s.start:s.stop] for s in parts]
        if not evidence:
            return
        copied=any(x in y for x in old if tokens(x) and not HEADER.fullmatch(x) for y in evidence)
        prefer=parts[0].section=='PMH' and row.get('role')=='history'
        score=(exact,coverage(phrase,evidence),parts[0].section!='FH',prefer,copied,-sum(map(len,evidence)),-parts[0].start)
        candidates.append((score,parts,typo))
    # A literal phrase can cross a forced newline or sentence boundary.
    words=list(WORD.finditer(text))
    document=[m[0].lower() for m in words]
    for i,x in enumerate(document):
        if x!=wanted[0] or i+len(wanted)>len(words):
            continue
        right=i+len(wanted)
        chunk=document[i:right]
        if chunk==wanted:
            typo=False
        elif len(chunk)>1 and sum(a!=b for a,b in zip(chunk,wanted))==1 and all(
                a==b or one_typo(a,b) for a,b in zip(chunk,wanted)):
            typo=True
        else:
            continue
        parts=[s for s in spans if s.stop>words[i].start() and s.start<words[right-1].end()]
        if parts and parts[0].start<=words[i].start() and parts[-1].stop>=words[right-1].end() and len({s.section for s in parts})==1:
            put(parts,not typo,typo)
    if not candidates:
        # Gaps inside an otherwise verbatim concept. Keep only the source
        # sentences containing ordered matching runs, never the intervening note.
        blocks=SequenceMatcher(None,wanted,document,autojunk=False).get_matching_blocks()
        touched=set()
        for run in blocks:
            if run.size<2:
                continue
            a,b=words[run.b].start(),words[run.b+run.size-1].end()
            touched.update(s for s in spans if s.start<b and s.stop>a)
        if touched:
            put([s for s in spans if s in touched],False)
        for span in spans:
            if coverage(phrase,[text[span.start:span.stop]])>=MIN_COVERAGE:
                put([span],False)
    if not candidates:
        return [],False
    _,parts,typo=max(candidates,key=lambda x:x[0])
    return parts,typo

def clean_entity(phrase):
    """Detach care-plan prose. The full text remains available to the verifier."""
    name=BULLET.sub('',phrase.strip())
    name=re.split(r'\s+[-–—]\s+|[:;]|\s+\b(?:initially|treated with|started on|taking|given|received|held|continued on|managed with|treated for|on admission|requiring|which|who|was|were|had been|will be|due to medication)\b',name,1,flags=re.I)[0]
    if re.search(r'\b(?:the )?patient (?:had|has|developed|reported)\b',name,re.I):
        name=re.split(r'\b(?:the )?patient (?:had|has|developed|reported)\s+(?:an?\s+)?',name,flags=re.I)[-1]
    name=re.sub(r'\[\*\*.*?\*\*\]', '', name)
    name=re.sub(r'\s*\(on\s+[\d/-]+\).*$', '',name,flags=re.I)
    name=re.split(r',\s+|\s+(?:with history of|on (?:this|her|his|a|the)|at this|in the)\s+',name,1,flags=re.I)[0]
    name=re.sub(r"^(?:the )?patient(?:'s)? (?:has |had |reported |presented with |with |was admitted for )?",'',name,flags=re.I)
    name=re.sub(r'^(?:PMH(?: of)?|history of|past medical history of|h/o|hx of)\s+','',name,flags=re.I)
    name=re.sub(r'^[\w-]+\s+for\s+(?:his|her|the)\s+', '', name,flags=re.I)
    name=re.split(r'\s+(?:and (?:his|her)|not (?:in|for|affecting) this patient)\b',name,1,flags=re.I)[0]
    name=re.sub(r'\s+(?:on|taking)\s+(?:[\w-]+(?:pril|sartan|olol|statin|formin|pine)|\S+\s+\d+\s*mg)\b.*$','',name,flags=re.I)
    return ' '.join(name.split()).strip(" .,;:-")

def hint(phrase):
    signals=[]
    if HISTORY.search(phrase):
        signals.append('Check history or resolution wording and whether treatment ended.')
    if STATUS.search(phrase):
        signals.append('Check postprocedure status or device presence.')
    return ' '.join(signals) or 'Assess ongoing disease, including chronic conditions. Check for explicit resolution.'

def old_locations(text,spans,row):
    result=[]
    for quote in row['verbatim']:
        a=text.find(quote)
        if a<0:
            raise ValueError('Unverified original quote')
        result.append(Span(a,a+len(quote),next((s.section for s in spans if s.start<=a<s.stop),'Other')))
    return result
