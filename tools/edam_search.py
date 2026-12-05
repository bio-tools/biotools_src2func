"""Compact candidate retrieval; batch unique queries and cache by frozen index hash."""
import argparse
import difflib
import json
import re
from pathlib import Path
from common import read, write, tsv, ROOT, need
from edam_index import verify


def compact(term, full=False):
    t={'id':term['uri'].split('/')[-1],'label':term['labels'][0] if len(term['labels'])==1 else term['labels'],
       'definition': ' '.join(term['definitions'])[:1000 if full else 220]}
    if full:
        t.update(synonyms=term['synonyms'], parents=term['parents'],deprecated=term['deprecated'],root=term['organizational'])
    return t


def search(index, branch, query, limit=5):
    need(branch in ('operation','data','format'), 'invalid branch')
    need(1<=limit<=15, 'limit must be 1..15')
    q=query.casefold().strip(); tokens=set(re.findall(r'\w+',q)); need(bool(tokens),'empty query')
    hits=[]
    for ident,t in index['terms'].items():
        if t['branch']!=branch or t['deprecated'] or t['organizational'] or len(t['labels'])!=1: continue
        scores=[]
        for label in t['labels']+t['synonyms']:
            s=label.casefold(); st=set(re.findall(r'\w+',s))
            overlap=len(tokens&st)/max(1,len(tokens|st))
            scores.append(1.0 if q==s else .65*overlap+.35*difflib.SequenceMatcher(None,q,s).ratio())
        if scores: hits.append((max(scores),ident,t))
    return [compact(t) for _,_,t in sorted(hits,key=lambda x:(-x[0],x[1]))[:limit]]


CLAIMS=['id','function','io','role','description','evidence']
BRANCH={'operation':'operation','input.data':'data','output.data':'data','input.format':'format','output.format':'format'}


def batch(snapshot, claims, limit=5, cache=None):
    idx,m=verify(snapshot); rows=tsv(claims,CLAIMS); groups={}
    for r in rows:
        b=BRANCH[r['role']]; q=r['description'].strip(); key=(b,q.casefold())
        groups.setdefault(key,{'ids':[], 'query':q})['ids'].append(r['id'])
    c=read(cache) if cache and Path(cache).exists() else {}
    if c.get('index_sha256')!=m['index_sha256']: c={'index_sha256':m['index_sha256'],'queries':{}}
    out=[]
    for (b,q),g in groups.items():
        key=json.dumps([b,q,limit],separators=(',',':'))
        if key not in c['queries']: c['queries'][key]=search(idx,b,g['query'],limit)
        out.append({'claims':g['ids'],'branch':b,'query':g['query'],'candidates':c['queries'][key]})
    if cache: write(cache,c)
    return out


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--snapshot',required=True)
    sub=p.add_subparsers(dest='cmd',required=True)
    s=sub.add_parser('search'); s.add_argument('branch');s.add_argument('query');s.add_argument('--limit',type=int,default=5)
    s=sub.add_parser('map'); s.add_argument('--claims',required=True);s.add_argument('--limit',type=int,default=5);s.add_argument('--cache');s.add_argument('--out')
    s=sub.add_parser('term');s.add_argument('ids',nargs='+')
    s=sub.add_parser('children');s.add_argument('id');s.add_argument('--limit',type=int,default=12);s.add_argument('--offset',type=int,default=0)
    a=p.parse_args(); idx,_=verify(a.snapshot)
    if a.cmd=='search': result=search(idx,a.branch,a.query,a.limit)
    elif a.cmd=='map': result=batch(a.snapshot,a.claims,a.limit,a.cache)
    elif a.cmd=='term':
        need(len(a.ids)<=10,'maximum 10 terms per request');result=[compact(idx['terms'][i],True) for i in a.ids]
    else:
        need(1<=a.limit<=30 and a.offset>=0,'invalid page');uri=idx['terms'][a.id]['uri']; result=[compact(t) for t in idx['terms'].values() if uri in t['parents'] and not t['deprecated']][a.offset:a.offset+a.limit]
    if getattr(a,'out',None): write(a.out,result);print(f'{len(result)} candidate groups saved')
    else: print(json.dumps(result,ensure_ascii=False,separators=(',',':')))
