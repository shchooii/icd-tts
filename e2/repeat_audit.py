"""Collect structure only, never serialize generated text or thought content."""
import re
def category(t,n,shown):
    width=next((i for i in range(1,min(2048,len(t)//3)+1) if t[-i:]==t[-2*i:-i]==t[-3*i:-2*i]),0)
    out=dict(period=width,stage='answer' if n else 'thinking_or_unclosed',answer_tokens=len(t)-n if n else 0)
    if not n:return out
    fields=re.findall(r'"(selected|alternatives|guideline_topic|evidence|difference|selected_code|candidate|axis|basis|change|reference|action|line|decision)"\s*:',shown)
    out['field']=fields[-1] if fields else 'other'
    tail=shown.rsplit('"'+out['field']+'":',1)[-1]
    for name,pat in [('line_ids',r'"s_\d+"'),('codes',r'"[A-Z][0-9][A-Z0-9]{1,5}"')]:
        matches=re.findall(pat,tail)
        out[name]=len(matches)
        out[name+'_duplicates']=len(matches)-len(set(matches))
    out['query_keys']=len(re.findall(r'"Q[0-9]+":',shown))
    out['repeated_objects']=int(len(re.findall(r'"selected_code":',shown))>=3)
    return out
