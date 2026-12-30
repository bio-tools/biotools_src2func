"""Bounded source excerpts, with a persistent read ledger per stage."""
import argparse
import json
import re
from pathlib import Path
from common import read, write, need, append, now
from run_files import artifact
from source_index import lines, batch_lines
import subprocess
import code_index
from io_search import ACTIONS, SUFFIXES, search_io

# Bytes, not exact model tokens. Approximate token estimate shown separately.
BUDGETS={'extract':140000,'review':40000,'parameters':48000,'correction':24000}
MAX_RESPONSE=12000


class Inspector:
    def __init__(self,run,stage='extract'):
        self.run=Path(run);self.stage=stage;self.meta=read(artifact(self.run,'source.json'));self.files=read(artifact(self.run,'source-index.json'));self.by_path={x['path']:x for x in self.files};self.ledger=artifact(self.run,f'inspection-{stage}.json')
        self.state=read(self.ledger) if self.ledger.exists() else {'bytes':0,'ranges':{},'budget':BUDGETS[stage],'calls':0,'budget_exhausted':False}
        self._texts={}
        self._handlers={}
        self._remaining=code_index.MAX_BYTES
        self._index=None

    def source_lines(self,f):
        # Stage-local. Nothing enters the evidence ledger until read() succeeds.
        key=f['path']
        if key in self._texts:
            return self._texts[key]
        text=lines(self.meta['repo_path'],f)
        if f['bytes']<=self._remaining:
            self._texts[key]=text
            self._remaining-=f['bytes']
        return text

    def prefetch(self,files):
        missing=[]
        available=self._remaining
        for f in files:
            if f['path'] not in self._texts and f['bytes']<=available:
                missing.append(f)
                available-=f['bytes']
        if len(missing)<2 or any('oid' not in f for f in missing):
            return
        try:
            for f,text in batch_lines(self.meta['repo_path'],missing):
                self._texts[f['path']]=text
                self._remaining-=f['bytes']
        except (ValueError,OSError,subprocess.SubprocessError):
            # Leave any remaining files to the individual blob reader.
            return

    def code(self):
        if self._index is None:
            self._index=code_index.load_index(self.run,self.meta,self.files,self.source_lines,self.prefetch)
        return self._index

    def navigate(self,action,query='',path='',limit=6,offset=0,repeat=False):
        index=self.code()
        # A specific path can be investigated even outside the initial tree budget.
        if isinstance(path,str) and path in self.by_path and path not in index['files']:
            lang=code_index.language(path)
            if lang and lang not in index['unavailable'] and self.by_path[path]['category']!='docs':
                try:
                    parser=code_index.parser_for(lang)
                except (ImportError,OSError,ValueError,RuntimeError,LookupError):
                    index['unavailable'].append(lang)
                else:
                    index['files'][path]=code_index.parse_file(parser,lang,self.source_lines(self.by_path[path]))
        result=code_index.lookup(index,action,query,path,limit)
        if action!='read_function':
            return self.emit(result)
        if result['total']!=1:
            result['hint']='Specify an exact name and narrower path, or use read with explicit lines.'
            return self.emit(result)
        hit=result['hits'][0]
        need(type(offset) is int and 0<=offset<=hit['end']-hit['line'],'offset outside function')
        start=hit['line']+offset
        end=min(start+59,hit['end'])
        return self.read(hit['path'],start,end,repeat,function=hit)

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
    def read(self,path,start,end,repeat=False,*,function=None):
        need(path in self.by_path,'path not indexed');need(1<=start<=end and end-start<150,'request 1..150 lines')
        text=self.source_lines(self.by_path[path]);end=min(end,len(text));need(start<=end,'line range outside file')
        old=self.state['ranges'].get(path,[])
        wanted=[i for i in range(start,end+1) if repeat or not any(a<=i<=b for a,b in old)]
        # Do not silently truncate source lines. Request smaller ranges if response exceeds cap.
        result={'path':path,'total_lines':len(text),'lines':[[i,text[i-1]] for i in wanted], 'already_read':end-start+1-len(wanted)}
        if function:
            result.update(function=function['name'],function_start=function['line'],function_end=function['end'])
            while True:
                result['next_offset']=end-function['line']+1 if end<function['end'] else None
                if len(json.dumps(result,ensure_ascii=False,separators=(',',':')).encode())<=MAX_RESPONSE or end==start:
                    break
                end=(start+end)//2
                result['lines']=[row for row in result['lines'] if row[0]<=end]
                result['already_read']=end-start+1-len(result['lines'])
        # A re-read serving no new lines is free: it reveals nothing not already paid for.
        self.emit(result,repeat=not wanted and not repeat);self.state['ranges'].setdefault(path,[]).append([start,end]);write(self.ledger,self.state);return result
    def symbols(self,query='',category='all',limit=30):
        """Use indexed definitions, retaining CLI and unsupported-language hints."""
        need(len(query)<=120 and 1<=limit<=60,'invalid query/limit');hits=[]; examined=0
        indexed=self.code()['files']
        for path,items in indexed.items():
            if category!='all' and self.by_path[path]['category']!=category:
                continue
            for item in items:
                if query.casefold() in item['symbol'].casefold() or query.casefold() in item['name'].casefold():
                    hits.append(dict(path=path,line=item['line'],end=item['end'],symbol=item['symbol']))
                    if len(hits)>=limit:
                        return self.emit(dict(hits=hits,files_examined=len(indexed),truncated=True))
        pattern=re.compile(r'^\s*(?:(?:async\s+)?def\s+|class\s+|(?:export\s+)?(?:async\s+)?function\s+|(?:pub\s+)?fn\s+|func\s+|(?:export\s+)?(?:const|let|var)\s+\w+\s*=\s*(?:async\s+)?(?:function|\([^)]*\)\s*=>)|[\w.]+\s*(?:<-|=)\s*function\s*\(|export\s*\(|@(?:click|app|router)\.|.*\.(?:add_argument|add_parser|option)\s*\()')
        cpattern=re.compile(r'^\s*(?:[A-Za-z_][\w:*&<>]*\s+){1,6}[A-Za-z_][\w:]*\s*\([^;]*\)\s*\{?\s*$')
        for f in self.files:
            if category!='all' and f['category']!=category:continue
            if f['category']=='docs':continue
            if f['path'] in indexed and f['category']!='interface':
                continue
            examined+=1
            try:text=self.source_lines(f)
            except (ValueError,UnicodeError):continue
            known={item['line'] for item in indexed.get(f['path'],())}
            for i,line in enumerate(text,1):
                if query.casefold() not in line.casefold():continue
                if i in known:
                    continue
                if pattern.search(line) or (Path(f['path']).suffix.lower() in ('.c','.cpp','.cc','.h','.hpp','.java','.cs') and cpattern.search(line)):
                    hits.append({'path':f['path'],'line':i,'symbol':line.strip()[:160]})
                    if len(hits)>=limit:return self.emit({'hits':hits,'files_examined':examined,'truncated':True})
            if examined>=500:break
        return self.emit({'hits':hits,'files_examined':examined,'truncated':examined>=500})

    def find_io(self,action,language='auto',query='',path='',limit=6):
        return self.emit(search_io(self.files,self.source_lines,
                                   action,language,query,path,limit,cache=self._handlers))

    def locate(self,terms,category='all',path='',limit=6):
        """Rank nearby literal hits across files. Only read() creates evidence."""
        need(isinstance(terms,list) and 1<=len(terms)<=6 and
             all(isinstance(t,str) and 2<=len(t.strip())<=80 for t in terms),
             'provide 1..6 literal terms of 2..80 characters')
        need(1<=limit<=12 and isinstance(path,str) and len(path)<=160,'invalid path or limit')
        words=list(dict.fromkeys(t.strip().casefold() for t in terms))
        # The pinned index already bounds file size. Large implementation
        # modules can contain most of a package's public API.
        files=[f for f in self.files if (category=='all' or f['category']==category)
               and path.casefold() in f['path'].casefold()]
        def priority(f):
            return (sum(w in f['path'].casefold() for w in words),
                    {'io':2,'interface':2,'docs':-1}.get(f['category'],0))
        files.sort(key=priority,reverse=True)
        ranked=[]
        total=0
        for f in files[:500]:
            try:
                text=self.source_lines(f)
            except (ValueError,UnicodeError):
                continue
            matches={}
            for i,line in enumerate(text,1):
                lower=line.casefold()
                hit={w for w in words if w in lower}
                if hit:matches[i]=hit
            total+=len(matches)
            def score(i):
                nearby=set().union(*(matches[j] for j in range(i-4,i+5) if j in matches))
                return len(nearby),len(matches[i])
            previous=[]
            for i in sorted(matches,key=score,reverse=True):
                if any(abs(i-j)<=4 for j in previous):continue
                previous.append(i)
                line=text[i-1].strip()
                start=max(0,min(line.casefold().find(w) for w in matches[i])-45)
                ranked.append((score(i),f['path'],i,line[start:start+140]))
                if len(previous)==2:break
        ranked.sort(key=lambda hit:hit[0],reverse=True)
        hits=[{'path':name,'line':i,'nearby_terms':rank[0],'match':snippet}
              for rank,name,i,snippet in ranked[:limit]]
        return self.emit({'hits':hits,'files_examined':min(len(files),500),
                          'truncated':len(files)>500 or len(hits)<total})

    def search(self,query,category='all',limit=30):
        need(1<=len(query)<=120 and 1<=limit<=60,'invalid query/limit');hits=[]; examined=0
        for f in self.files:
            if category!='all' and f['category']!=category:continue
            examined+=1
            try: text=self.source_lines(f)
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
    a=s.add_parser('locate');a.add_argument('terms',nargs='+');a.add_argument('--category',default='all');a.add_argument('--path',default='');a.add_argument('--limit',type=int,default=6)
    a=s.add_parser('search');a.add_argument('query');a.add_argument('--category',default='all');a.add_argument('--limit',type=int,default=30)
    for action in code_index.ACTIONS:
        a=s.add_parser(action)
        a.add_argument('--query',default='')
        a.add_argument('--path',default='')
        a.add_argument('--limit',type=int,default=6)
        a.add_argument('--offset',type=int,default=0)
    for action in ACTIONS:
        a=s.add_parser(action)
        a.add_argument('--language',choices=['auto',*SUFFIXES],default='auto')
        a.add_argument('--query',default='')
        a.add_argument('--path',default='')
        a.add_argument('--limit',type=int,default=6)
    a=p.parse_args();i=Inspector(a.run,a.stage)
    if a.cmd=='overview':r=i.overview()
    elif a.cmd=='list':r=i.list(a.category,a.query,a.offset,a.limit)
    elif a.cmd=='read':r=i.read(a.path,a.start,a.end,a.repeat)
    elif a.cmd=='symbols':r=i.symbols(a.query,a.category,a.limit)
    elif a.cmd in code_index.ACTIONS:r=i.navigate(a.cmd,a.query,a.path,a.limit,a.offset)
    elif a.cmd in ACTIONS:r=i.find_io(a.cmd,a.language,a.query,a.path,a.limit)
    elif a.cmd=='locate':r=i.locate(a.terms,a.category,a.path,a.limit)
    else:r=i.search(a.query,a.category,a.limit)
    print(json.dumps(r,ensure_ascii=False,separators=(',',':')))
