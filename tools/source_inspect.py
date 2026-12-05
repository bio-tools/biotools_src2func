"""Bounded source excerpts, with a persistent read ledger per stage."""
import argparse
import json
import re
from pathlib import Path
from common import read, write, need, append, now
from run_files import artifact
from source_index import lines

# Bytes, not exact model tokens. Approximate token estimate shown separately.
BUDGETS={'extract':140000,'review':40000,'parameters':48000}
MAX_RESPONSE=12000


class Inspector:
    def __init__(self,run,stage='extract'):
        self.run=Path(run);self.stage=stage;self.meta=read(artifact(self.run,'source.json'));self.files=read(artifact(self.run,'source-index.json'));self.by_path={x['path']:x for x in self.files};self.ledger=artifact(self.run,f'inspection-{stage}.json')
        self.state=read(self.ledger) if self.ledger.exists() else {'bytes':0,'ranges':{},'budget':BUDGETS[stage],'calls':0,'budget_exhausted':False}
    def emit(self,value,repeat=False):
        raw=json.dumps(value,ensure_ascii=False,separators=(',',':')); n=len(raw.encode())
        # Serving already-read lines again adds no new evidence exposure, so it must
        # not consume the budget; otherwise a model that legitimately finished
        # reading is later told the budget is exhausted and wrongly concludes that
        # nothing was ever read.
        if not repeat and (n>MAX_RESPONSE or self.state['bytes']+n>self.state['budget']):
            self.state['budget_exhausted']=True;write(self.ledger,self.state)
            raise ValueError('inspection budget exceeded; narrow request or mark partial')
        if not repeat:self.state['bytes']+=n
        self.state['calls']+=1;write(self.ledger,self.state);return value
    def overview(self):
        groups={}
        for f in self.files:groups.setdefault(f['category'],[]).append(f)
        extensions={}
        for f in self.files:
            ext=Path(f['path']).suffix.lower() or '(none)';extensions[ext]=extensions.get(ext,0)+1
        return self.emit({'revision':self.meta['revision'],'scope':self.meta['scope'],'total_indexed':len(self.files),'extensions':dict(sorted(extensions.items(),key=lambda x:-x[1])[:12]),'categories':{k:{'count':len(v),'paths':[f['path'] for f in sorted(v,key=lambda x:(x['path'].count('/'),len(x['path']),x['path']))[:12]]} for k,v in sorted(groups.items())}})
    def list(self,category='all',query='',offset=0,limit=30):
        need(0<=offset and 1<=limit<=60,'invalid page')
        matches=[f for f in self.files if (category=='all' or f['category']==category) and query.lower() in f['path'].lower()]
        return self.emit({'total':len(matches),'files':[{k:f[k] for k in ('path','category','bytes')} for f in matches[offset:offset+limit]]})
    def read(self,path,start,end,repeat=False):
        need(path in self.by_path,'path not indexed');need(1<=start<=end and end-start<150,'request 1..150 lines')
        text=lines(self.meta['repo_path'],self.by_path[path]);end=min(end,len(text));need(start<=end,'line range outside file')
        old=self.state['ranges'].get(path,[])
        wanted=[i for i in range(start,end+1) if repeat or not any(a<=i<=b for a,b in old)]
        # Do not silently truncate source lines. Request smaller ranges if response exceeds cap.
        result={'path':path,'total_lines':len(text),'lines':[[i,text[i-1]] for i in wanted], 'already_read':end-start+1-len(wanted)}
        # A re-read serving no new lines is free: it reveals nothing not already paid for.
        self.emit(result,repeat=not wanted and not repeat);self.state['ranges'].setdefault(path,[]).append([start,end]);write(self.ledger,self.state);return result
    def symbols(self,query='',category='all',limit=30):
        """Heuristic definitions/exports/CLI argument index; not a call graph."""
        need(len(query)<=120 and 1<=limit<=60,'invalid query/limit');hits=[]; examined=0
        pattern=re.compile(r'^\s*(?:(?:async\s+)?def\s+|class\s+|(?:export\s+)?(?:async\s+)?function\s+|(?:pub\s+)?fn\s+|func\s+|(?:export\s+)?(?:const|let|var)\s+\w+\s*=\s*(?:async\s+)?(?:function|\([^)]*\)\s*=>)|[\w.]+\s*(?:<-|=)\s*function\s*\(|export\s*\(|@(?:click|app|router)\.|.*\.(?:add_argument|add_parser|option)\s*\()')
        cpattern=re.compile(r'^\s*(?:[A-Za-z_][\w:*&<>]*\s+){1,6}[A-Za-z_][\w:]*\s*\([^;]*\)\s*\{?\s*$')
        for f in self.files:
            if category!='all' and f['category']!=category:continue
            if f['bytes']>250000 or f['category']=='docs':continue
            examined+=1
            try:text=lines(self.meta['repo_path'],f)
            except (ValueError,UnicodeError):continue
            for i,line in enumerate(text,1):
                if query.casefold() not in line.casefold():continue
                if pattern.search(line) or (Path(f['path']).suffix.lower() in ('.c','.cpp','.cc','.h','.hpp','.java','.cs') and cpattern.search(line)):
                    hits.append({'path':f['path'],'line':i,'symbol':line.strip()[:160]})
                    if len(hits)>=limit:return self.emit({'hits':hits,'files_examined':examined,'truncated':True})
            if examined>=500:break
        return self.emit({'hits':hits,'files_examined':examined,'truncated':examined>=500})

    def search(self,query,category='all',limit=30):
        need(1<=len(query)<=120 and 1<=limit<=60,'invalid query/limit');hits=[]; examined=0
        for f in self.files:
            if category!='all' and f['category']!=category:continue
            if f['bytes']>250000:continue
            examined+=1
            try: text=lines(self.meta['repo_path'],f)
            except (ValueError,UnicodeError):continue
            for i,line in enumerate(text,1):
                if query.casefold() in line.casefold():
                    hits.append({'path':f['path'],'line':i,'match':line.strip()[:160]})
                    if len(hits)>=limit:return self.emit({'hits':hits,'files_examined':examined,'truncated':True})
            if examined>=500:break
        return self.emit({'hits':hits,'files_examined':examined,'truncated':examined>=500})


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run',required=True);p.add_argument('--stage',choices=BUDGETS,default='extract');s=p.add_subparsers(dest='cmd',required=True)
    s.add_parser('overview'); a=s.add_parser('list');a.add_argument('--category',default='all');a.add_argument('--query',default='');a.add_argument('--offset',type=int,default=0);a.add_argument('--limit',type=int,default=30)
    a=s.add_parser('read');a.add_argument('path');a.add_argument('start',type=int);a.add_argument('end',type=int);a.add_argument('--repeat',action='store_true')
    a=s.add_parser('symbols');a.add_argument('--query',default='');a.add_argument('--category',default='all');a.add_argument('--limit',type=int,default=30)
    a=s.add_parser('search');a.add_argument('query');a.add_argument('--category',default='all');a.add_argument('--limit',type=int,default=30)
    a=p.parse_args();i=Inspector(a.run,a.stage)
    if a.cmd=='overview':r=i.overview()
    elif a.cmd=='list':r=i.list(a.category,a.query,a.offset,a.limit)
    elif a.cmd=='read':r=i.read(a.path,a.start,a.end,a.repeat)
    elif a.cmd=='symbols':r=i.symbols(a.query,a.category,a.limit)
    else:r=i.search(a.query,a.category,a.limit)
    print(json.dumps(r,ensure_ascii=False,separators=(',',':')))
