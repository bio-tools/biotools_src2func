"""Compact candidate retrieval; batch unique queries and cache by frozen index hash."""
import argparse
import difflib
import json
import math
from functools import lru_cache
import re
from collections import Counter
from pathlib import Path
from common import read, write, tsv, ROOT, need
from edam_index import verify
from scientific_context import matched_goal
from edam_embeddings import BRANCHES, configured


def compact(term, full=False):
    t={'id':term['uri'].split('/')[-1],'label':term['labels'][0] if len(term['labels'])==1 else term['labels'],
       'definition': ' '.join(term['definitions'])[:1000 if full else 220]}
    if term.get('not_recommended'):
        t['annotation_guidance']='Prefer a narrower match if supported. Broader use requires justification.'
    if term.get('extensions'):
        t['extensions']=term['extensions']
    if full:
        for key in ('media_types','examples','documentation','comments','related_terms','replaced_by','consider'):
            if term.get(key):
                t[key]=[value[:300] for value in term[key][:3]]
        t.update(synonyms=term['synonyms'], parents=term['parents'],deprecated=term['deprecated'],root=term['organizational'])
    return t


def format_data(index, term):
    """Return possible data types with the format class declaring each link."""
    sources=[term]+[index['terms'][uri.rsplit('/',1)[-1]] for uri in term.get('ancestors',[])]
    for source in sources:
        if source['deprecated']:
            continue
        for uri in source.get('relations',{}).get('is_format_of',[]):
            key=uri.rsplit('/',1)[-1]
            data=index['terms'][key]
            if not data['organizational'] and not data['deprecated'] and len(data['labels'])==1:
                yield key,source['uri'].rsplit('/',1)[-1]


def details(index, ident):
    term=index['terms'][ident]
    item=compact(term, True)
    def linked(uris):
        result=[]
        for uri in uris:
            key=uri.rsplit('/',1)[-1]
            other=index['terms'].get(key)
            if other and not other['deprecated']:
                result.append(key+' '+', '.join(other['labels']))
        return result
    for direction in ('relations','incoming'):
        for prop,uris in term.get(direction,{}).items():
            values=linked(uris)
            if values:
                item.setdefault(direction,{})[prop]=values[:6]
                if len(values)>6:
                    item[direction][prop].append(f'+{len(values)-6} more')
    if term['branch']=='format':
        inherited=[f"{key} via {source}" for key,source in format_data(index,term) if ident!=source]
        if inherited:
            item['inherited_is_format_of']=inherited[:6]
    for key in ('ancestors','children'):
        values=linked(term.get(key,[]))
        if values:
            item[key]=values[:12]
    return item


def candidate(index, term, parents):
    item=compact(term)
    if parents:
        names=[label for uri in term['parents']
               for label in index['terms'].get(uri.rsplit('/',1)[-1],{}).get('labels',[])]
        if names:
            item['parent_labels']=names[:3]
            item['parent_ids']=[u.rsplit('/',1)[-1] for u in term['parents']
                                if u.rsplit('/',1)[-1] in index['terms']][:3]
    for prop in ('has_input','has_output','is_format_of'):
        ids=[u.rsplit('/',1)[-1] for u in term.get('relations',{}).get(prop,[])]
        active=[i for i in ids if not index['terms'][i]['deprecated'] and not index['terms'][i]['organizational']]
        if active:
            item[prop]=active[:3]
    return item


OPERATION_RETRIEVAL='field-search-v5'


@lru_cache(maxsize=16384)
def stems(text):
    """Match common scientific nouns, verbs and plurals without a language model."""
    stop={'the','with','and','into','for','using','from','via','this','that','are','such','based',
          'file','files','used','which','output','input','one','more','each','other','also','can','value','values','containing','including','stored','written','object','objects'}
    words=re.findall('[a-z0-9]{3,}',text.casefold().replace('isation','ization'))
    def stem(w):
        if len(w)>5 and w.endswith('ies'):
            return w[:-3]+'y'
        if len(w)>4 and w.endswith('s') and not w.endswith(('ss','is','us')):
            w=w[:-1]
        w=re.sub(r'(?<=.{4})(?:ation|ment|ing|ed|e)$','',w)
        return w[:-1] if w.endswith(('pp','tt','nn')) else w
    return frozenset(stem(w) for w in words if w not in stop)


def field_scores(term, words, focus):
    # A full phrase in a long description should still beat incidental matches.
    names=[stems(label) for label in term['labels']+term['synonyms']]
    name=max((len(words & n)/len(n)**.7 for n in names if n),default=0)
    definition=stems(' '.join(term['definitions']))
    extra=len(words & definition)/max(1,len(definition))**.5
    # A description often lists fields after the name of the actual object.
    primary=stems(term['labels'][0])
    head=len(primary & focus)/max(1,len(primary))**.7
    return name+.45*extra+.65*head


def search(index, branch, query, limit=5, embeddings=None):
    need(branch in ('operation','data','format'), 'invalid branch')
    need(1<=limit<=15, 'limit must be 1..15')
    q=query.casefold().strip()
    need(re.search(r'\w',q),'empty query')
    words=stems(q)
    focus=stems(re.split(r'[(,;:]|\b(?:including|containing|with|stored|written)\b',q,1)[0])
    identifier_query=re.search(r'\b(?:ids?|identifiers?|accessions?|names?|symbols?|uris?|urls?|doi|codes?|keys?|barcodes?)\b',q)
    penalties=set()
    hits=[]
    for ident,t in index['terms'].items():
        if t['branch']!=branch or t['deprecated'] or t['organizational'] or len(t['labels'])!=1: continue
        names=[s.casefold() for s in t['labels']+t['synonyms']]
        exact=3 if ident==q else 2 if names[0]==q else 1 if q in names else 0
        score=field_scores(t,words,focus)
        if branch=='format':
            for ext in t.get('extensions',[]):
                suffix=ext.casefold().lstrip('.')
                if q==suffix or q.endswith('.'+suffix):
                    score=max(score,4+len(suffix)*.001)
        if len(q)<48:
            score+=.2*max(difflib.SequenceMatcher(None,q,s).ratio() for s in names)
        # Identifier descendants share the object's name. Keep exact matches
        # and explicit identifier queries, but demote incidental mentions.
        if (branch=='data' and not identifier_query and not exact and
                ('http://edamontology.org/data_0842' in t.get('ancestors',[]) or
                 'is_identifier_of' in t.get('relations',{}))):
            penalties.add(ident)
            score*=.15
        hits.append((exact,score,ident,t))
    ranked=sorted(hits,key=lambda x:(-x[0],-x[1],x[2]))
    if embeddings is not None and branch in BRANCHES:
        depth=max(10,limit)
        scores={ident:1/(3+rank) for rank,(_,score,ident,_) in enumerate(ranked[:depth],1) if score>0}
        for rank,ident in enumerate(embeddings.nearest(branch,query.strip(),depth),1):
            scores[ident]=scores.get(ident,0)+(.1 if ident in penalties else .85)/(3+rank)
        ranked.sort(key=lambda hit:(hit[0],scores.get(hit[2],0)),reverse=True)
    return [candidate(index,t,True) for _,_,_,t in ranked[:limit]]


def operation_vocabulary(index):
    labels={i:[s for name in t['labels']+t['synonyms'] if (s:=stems(name))]
            for i,t in index['terms'].items() if t['branch']=='operation' and not t['deprecated']
            and not t['organizational'] and len(t['labels'])==1}
    counts=Counter(w for names in labels.values() for w in set().union(*names))
    return labels,{w:math.log1p(len(labels)/n) for w,n in counts.items()}


def operation_candidates(index, query, mode, limit, embeddings, vocabulary, mode_hits):
    labels,weights=vocabulary
    a,b=stems(query),stems(mode)
    def score(words):
        return sum(weights[w]*((w in a)+(w in b)) for w in words)/len(words)**.75
    overlap=Counter({i:max(map(score,names),default=0) for i,names in labels.items()})
    claim_hits=search(index,'operation',query,limit,embeddings)
    # Reciprocal rank fusion. Ties favor the original claim ranking.
    votes=Counter()
    for ranking in ([x['id'] for x in claim_hits],mode_hits,
                    [i for i,v in overlap.most_common(limit) if v>0]):
        for rank,i in enumerate(ranking,1):
            votes[i]+=1/(5+rank)
    for hit in claim_hits:
        i=hit['id']
        term=index['terms'][i]
        if query.casefold() in {s.casefold() for s in [i]+term['labels']+term['synonyms']}:
            votes[i]+=1
    return [candidate(index,index['terms'][i],embeddings is not None) for i,_ in votes.most_common(limit)]


def include_mode_data(index, mode, query, hits, linked):
    """Use one slot for an explicit scientific object from the workflow name."""
    words=stems(mode)
    matches=[]
    for ident,t in index['terms'].items():
        if t['branch']!='data' or t['deprecated'] or t['organizational'] or len(t['labels'])!=1:
            continue
        label=t['labels'][0]
        if query.casefold() in {v.casefold() for v in [ident,label,*t['synonyms']]}:
            return
        names=stems(label)
        in_mode=bool(names and names<=words)
        if (in_mode or ident in linked) and not t.get('not_recommended'):
            matches.append((ident in linked,in_mode,len(names),ident))
    if matches:
        *_,ident=max(matches)
        if all(hit['id']!=ident for hit in hits) and not any(hit['id']==query.casefold() for hit in hits):
            hint=candidate(index,index['terms'][ident],True)
            hint['context']='associated format' if ident in linked else 'workflow name'
            hits[-1:]=[hint]


def include_format_context(index, query, context, hits):
    """Distinguish same-family encodings by the kind of data they serialize."""
    words=stems(query)-{'format'}
    data_words=stems(context)-words
    if not data_words:
        return
    matches=[]
    for ident,t in index['terms'].items():
        if t['branch']!='format' or t['deprecated'] or t['organizational'] or len(t['labels'])!=1:
            continue
        name=stems(t['labels'][0])-{'format','data'}
        if not name or not name & data_words:
            continue
        # Prefer a matching format family. Only consider a general format
        # class when its meaningful label occurs in the data description.
        if words & name:
            score=2+len(name & data_words)/len(name)
        elif name<=data_words and t.get('children'):
            # The object is usually named before its fields and parameters.
            score=1+int(name<=stems(context.split(',')[0].split(' containing ')[0]))
        else:
            continue
        matches.append((score,ident))
    if matches:
        _,ident=max(matches)
        if all(hit['id']!=ident for hit in hits):
            hint=candidate(index,index['terms'][ident],True)
            hint['context']='associated data'
            hits[-1:]=[hint]


CLAIMS=['id','function','io','role','description','evidence']
BRANCH={'operation':'operation','input.data':'data','output.data':'data','input.format':'format','output.format':'format'}


def batch(snapshot, claims, limit=5, cache=None, embeddings=None, goals=()):
    idx,m=verify(snapshot); rows=tsv(claims,CLAIMS); groups={}
    functions=Path(claims).with_name('functions.tsv')
    modes={f['id']:f['mode'].strip() for f in tsv(functions,['id','mode'])} if functions.is_file() else {}
    # Only use unambiguous formats on the same function, direction and item.
    formats={}
    for ident,t in idx['terms'].items():
        if t['branch']=='format' and not t['deprecated'] and not t['organizational']:
            for name in [ident,*t['labels'],*t['synonyms'],*t.get('extensions',[])]:
                formats.setdefault(name.casefold().lstrip('.'),set()).add(ident)
    links={}
    def io_key(row):
        return row['function'],row['role'].split('.')[0],row['io']
    for row in rows:
        if row['role'].endswith('.format') and row['io']:
            ids=formats.get(row['description'].strip().casefold().lstrip('.'),set())
            if len(ids)==1:
                term=idx['terms'][next(iter(ids))]
                links.setdefault(io_key(row),set()).update(k for k,_ in format_data(idx,term))
    data_items={io_key(row):row['description'].strip() for row in rows
                if row['role'].endswith('.data') and row['io']}
    vocabulary=None
    mode_hits={}
    for r in rows:
        b=BRANCH[r['role']]; q=r['description'].strip()
        mode=modes.get(r['function'],'') if b in ('operation','data') else ''
        linked=tuple(sorted(links.get(io_key(r),()))) if b=='data' else ()
        context=data_items.get(io_key(r),'') if b=='format' else ''
        key=(b,q.casefold(),mode if re.search(r'\w',mode) else '',linked,context)
        groups.setdefault(key,{'ids':[], 'query':q})['ids'].append(r['id'])
    c=read(cache) if cache and Path(cache).exists() else {}
    if c.get('index_sha256')!=m['index_sha256']: c={'index_sha256':m['index_sha256'],'queries':{}}
    out=[]
    for (b,q,mode,linked,context),g in groups.items():
        parts=[OPERATION_RETRIEVAL,b,q,limit,linked,context]
        if b=='data':
            parts.append('object-head-v1')
        if mode:
            parts.append(mode.casefold())
        if embeddings is not None and b in BRANCHES:
            parts.extend(['hybrid-v1',embeddings.fingerprint])
        key=json.dumps(parts,separators=(',',':'))
        if key not in c['queries']:
            if mode and b=='operation':
                if vocabulary is None:
                    vocabulary=operation_vocabulary(idx)
                if mode not in mode_hits:
                    mode_hits[mode]=[x['id'] for x in search(idx,b,mode,limit,embeddings)]
                c['queries'][key]=operation_candidates(idx,g['query'],mode,limit,embeddings,vocabulary,mode_hits[mode])
            else:
                c['queries'][key]=search(idx,b,g['query'],limit,embeddings)
                if b=='data' and limit>=3:
                    # Keep full-description matches for ambiguous or qualified heads.
                    head,separator,_=g['query'].partition(' — ')
                    if separator and 2<=len(head)<=80 and re.search(r'\w',head):
                        short=search(idx,b,head,2,embeddings)
                        combined=short+c['queries'][key]
                        c['queries'][key]=list({x['id']:x for x in combined}.values())[:limit]
                if b=='data' and (mode or linked) and limit>=3:
                    include_mode_data(idx,mode,g['query'],c['queries'][key],linked)
                if context and limit>=3:
                    include_format_context(idx,g['query'],context,c['queries'][key])
        candidates=list(c['queries'][key])
        # Ensure explicit EDAM labels, synonyms and identifiers mentioned in a
        # format claim are available even when broad-query ranking omits them.
        if b=='format':
            for ident,term in idx['terms'].items():
                if term['branch']!='format' or term['deprecated'] or term['organizational'] or len(term['labels'])!=1:continue
                names=term['labels']+term['synonyms']
                match=any(re.search(r'(?<![a-z0-9])'+re.escape(name.casefold())+r'(?![a-z0-9])',g['query'].casefold()) for name in names if len(name)>1)
                match=match or ident.casefold() in g['query'].casefold()
                if match and all(x['id']!=ident for x in candidates):candidates.append(compact(term))
        group={'claims':g['ids'],'branch':b,'query':g['query'],'candidates':candidates}
        # Add one lead after the cache lookup so unverified context never
        # displaces a baseline candidate or leaks into a later tool's cache.
        goal=matched_goal(goals,mode,g['query']) if goals and b in ('operation','data') else None
        if goal:
            group['scientific_hint']={k:goal[k] for k in ('goal','inputs','outputs')}
            hint=goal['goal'] if b=='operation' else ' '.join((goal['inputs'],goal['outputs']))
            if hint.strip():
                for hit in search(idx,b,g['query']+' '+hint,limit,embeddings):
                    if all(c['id']!=hit['id'] for c in candidates):
                        candidates.append(hit)
                        break
        if context:
            group['associated_data']=context[:240]
        out.append(group)
    if cache: write(cache,c)
    return out


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--snapshot',required=True)
    p.add_argument('--embeddings',help='local EDAM embedding directory, or off')
    sub=p.add_subparsers(dest='cmd',required=True)
    s=sub.add_parser('search'); s.add_argument('branch');s.add_argument('query');s.add_argument('--limit',type=int,default=5)
    s=sub.add_parser('map'); s.add_argument('--claims',required=True);s.add_argument('--limit',type=int,default=5);s.add_argument('--cache');s.add_argument('--out')
    s=sub.add_parser('term');s.add_argument('ids',nargs='+')
    s=sub.add_parser('children');s.add_argument('id');s.add_argument('--limit',type=int,default=12);s.add_argument('--offset',type=int,default=0)
    a=p.parse_args(); idx,manifest=verify(a.snapshot)
    if a.cmd in ('search','map'): embeddings=configured(a.snapshot,manifest,a.embeddings)
    if a.cmd=='search': result=search(idx,a.branch,a.query,a.limit,embeddings)
    elif a.cmd=='map': result=batch(a.snapshot,a.claims,a.limit,a.cache,embeddings)
    elif a.cmd=='term':
        need(len(a.ids)<=10,'maximum 10 terms per request');result=[details(idx,i) for i in a.ids]
    else:
        need(1<=a.limit<=30 and a.offset>=0,'invalid page');uri=idx['terms'][a.id]['uri']; result=[compact(t) for t in idx['terms'].values() if uri in t['parents'] and not t['deprecated']][a.offset:a.offset+a.limit]
    if getattr(a,'out',None): write(a.out,result);print(f'{len(result)} candidate groups saved')
    else: print(json.dumps(result,ensure_ascii=False,separators=(',',':')))
