"""No access to targets. Construct the same question/evidence panel in both search modes."""
from collections import Counter
from itertools import zip_longest

from .align import (ABBR, BULLET, HEADER, MIN_COVERAGE, SKIP, WORD, clean_entity,
                   coverage, match, one_typo, segments, tokens)

KINDS=('condition','symptom','status','medication')
PREFIX='personal history of '


def legacy_search(phrase):
    entity=clean_entity(phrase)
    return ABBR.get(entity.upper(),entity)


def terms(search, state, dual=True):
    # Always start with the literal search, even for a resolved condition.
    if dual and state=='resolved' and search.startswith(PREFIX) and search[len(PREFIX):].strip():
        return [search,search[len(PREFIX):]]
    return [search]


def interleave(rankings,k=10):
    """Keep the primary rank first. Skip repeats while walking both full lists."""
    assert len(rankings) in (1,2)
    chosen=[]
    for step in zip_longest(*rankings):
        for c in step:
            if c is not None and c not in chosen:
                chosen.append(c)
                if len(chosen)==k:
                    return chosen
    return chosen


def correct_primary(text,spans,ids,by_span,values,phrase,sources):
    """Preserve a valid first ID. Only run the legacy repair when the anchor fails."""
    before=coverage(phrase,[values[sources[0]]])
    if before>=MIN_COVERAGE:
        return phrase,sources,before,before
    parts,typo=match(text,spans,dict(concept=phrase,role='active',
                                   verbatim=[values[sources[0]]]))
    if not parts:
        return phrase,[],before,0.
    if typo and coverage(phrase,[values[by_span[s]] for s in parts])<MIN_COVERAGE:
        available=set(tokens(' '.join(values[by_span[s]] for s in parts)))
        def copy(m):
            word=m[0].lower()
            options=[w for w in available if one_typo(w,word)]
            return options[0] if word not in available and len(options)==1 else m[0]
        phrase=WORD.sub(copy,phrase)
    # Do not let words in the secondary sources make a bad primary appear valid.
    primary=by_span[parts[0]]
    after=coverage(phrase,[values[primary]])
    if after<MIN_COVERAGE:
        return phrase,[],before,after
    updated=list(dict.fromkeys([primary,*sources[1:]]))[:3]
    return phrase,updated,before,after


def one_document(text,findings,cfg):
    allowed=set(cfg.get('include_kinds',KINDS))
    if not allowed<=set(KINDS):
        raise ValueError('unknown include_kinds')
    use_model=cfg.get('use_model_search',True)
    dual=cfg.get('dual_search_resolved',True)
    spans=segments(text)
    ids={'s_'+str(i+1).zfill(4):s for i,s in enumerate(spans)}
    by_span={s:key for key,s in ids.items()}
    values={key:text[s.start:s.stop] for key,s in ids.items()}
    covered=set()
    counters=Counter(proposed=len(findings),hit_max=int(len(findings)==60))
    raw_counts={key:dict(Counter(row[key] for row in findings))
                for key in ('kind','assertion','state')}
    seen={}; panels={}; info={}; repairs=[]; omitted=[]
    def add(phrase,sources,search,state,kind,assertion,idx,appended):
        key=tuple(tokens(search))
        if not key:
            counters['empty_search']+=1
            return
        covered.update(sources)
        if key in seen:
            name=seen[key]
            prev=info[name]
            counters['deduplicated']+=1
            counters['state_conflicts']+=int(prev['state']!=state)
            prev['merged'].append(dict(index=idx,state=state,kind=kind,assertion=assertion,
                                       sources=sources,auto=appended))
            combined=list(dict.fromkeys(prev['sources']+sources))
            counters['extra_sources_beyond_three']+=max(0,len(combined)-3)
            prev['sources']=combined[:3]
            panels[name]['verbatim']=[values[i] for i in prev['sources']]
            return
        name='Q'+str(len(panels)+1)
        seen[key]=name
        info[name]=dict(index=idx,state=state,kind=kind,assertion=assertion,
                        sources=list(sources),auto=appended,merged=[],
                        terms=terms(search,state,dual))
        panels[name]=dict(concept=phrase,entity=phrase,verbatim=[values[i] for i in sources],
                          query=f'Which ICD-10-CM code(s) for "{phrase}" does the quoted evidence support?',
                          section=ids[sources[0]].section,search=search,old_pmh=False)
        counters['appended' if appended else 'model_questions']+=1
        counters['dual']+=int(len(info[name]['terms'])==2)

    for index,row in enumerate(findings):
        sources=list(dict.fromkeys(row['sources']))
        phrase=row['concept'].strip()
        # Excluded evidence cannot reenter the query list via PMH auto-completion.
        if row['assertion'] in ('absent','not_patient'):
            counters['filtered_'+row['assertion']]+=1
            covered.update(sources)
            continue
        if row['kind'] not in allowed:
            counters['filtered_kind']+=1
            covered.update(sources)
            continue
        if not tokens(phrase):
            counters['empty_concept']+=1
            continue
        original=phrase
        phrase,selected,before,after=correct_primary(text,spans,ids,by_span,values,phrase,sources)
        counters['evidence_checks']+=1
        if before<MIN_COVERAGE:
            counters['raw_below_threshold']+=1
            repairs.append(dict(index=index,before=before,after=after,corrected=selected))
        if not selected or any(not tokens(values[i]) or HEADER.fullmatch(values[i]) for i in selected):
            counters['failed_evidence']+=1
            omitted.append(index)
            continue
        counters['repaired']+=int(before<MIN_COVERAGE)
        counters['typo_copies']+=int(phrase!=original)
        search=row['search'] if use_model else legacy_search(original)
        add(phrase,selected,search,row['state'],row['kind'],row['assertion'],index,False)

    # final3 PMH completion. This path has no model-authored search or clinical state.
    for key,span in ids.items():
        if span.section!='PMH' or key in covered:
            continue
        quote=values[key]
        name=' '.join(BULLET.sub('',quote).split()).strip(' .,;')
        if not tokens(name) or SKIP.search(name) or any(
                tokens(name)==tokens(x['concept']) for x in panels.values()):
            continue
        counters['auto_attempts']+=1
        add(name,[key],legacy_search(name),None,None,None,None,True)

    counters['questions']=len(panels)
    assert len(panels)==counters['model_questions']+counters['appended']
    assert len(seen)==len(panels)
    for q,r in panels.items():
        src=info[q]['sources']
        assert 1<=len(src)<=3 and len(set(src))==len(src)
        assert r['verbatim']==[values[i] for i in src] and all(x in text for x in r['verbatim'])
        assert coverage(r['concept'],r['verbatim'][:1])>=MIN_COVERAGE
        assert r['search'].strip() and r['entity']==r['concept']
        if use_model and not info[q]['auto']:
            assert r['search']==findings[info[q]['index']]['search']
    return panels,dict(queries=info,counts=dict(counters),proposals=raw_counts,
                       repairs=repairs,failed_evidence=omitted)


def assemble(notes, extracted, cfg):
    groups={}; audit={}
    for key,note in notes.items():
        groups[key],audit[key]=one_document(note['text'],extracted[key],cfg)
    return groups,audit
