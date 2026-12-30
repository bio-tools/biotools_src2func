"""Source-backed format suggestions for existing registry I/O, without editing it."""
from common import need, read, write, split, unique
from run_files import artifact
from review_gate import range_covered
from edam_search import batch, CLAIMS
from build import EVIDENCE, FUNCTIONS, MAPPINGS


def items_for(entry):
    items=[]
    for n,func in enumerate(entry.get('function') or [],1):
        for side in ('input','output'):
            for i,item in enumerate(func.get(side) or [],1):
                if item.get('data'):
                    items.append(dict(function=f'F{n:02}',io=f'{side[0].upper()}{i:02}',
                                      role=side+'.format',data=item['data'],
                                      operations=func.get('operation',[]),
                                      existing=item.get('format') or []))
    return items


def validate_formats(result, items, ranges):
    anchors={(x['function'],x['io'],x['role']) for x in items}
    evidence=unique(result['evidence'],'id')
    unique(result['claims'],'id')
    need(isinstance(result['limitations'],list) and all(isinstance(x,str) for x in result['limitations']),
         'expected limitations array')
    for e in evidence.values():
        a,b=int(e['start']),int(e['end'])
        need(e['kind'] in ('code','workflow','test') and 1<=a<=b<a+150
             and range_covered(ranges,e['path'],a,b),'cite inspected implementation only')
    for c in result['claims']:
        need((c['function'],c['io'],c['role']) in anchors,'unknown registry item or wrong direction')
        need(c['description'].strip() and split(c['evidence']) and set(split(c['evidence']))<=evidence.keys(),
             'format claim requires evidence')


def run_formats(runner, table):
    run=runner.run
    need(not artifact(run,'usage.jsonl').exists() and not (run/'formats.json').exists()
         and not (run/'biotools.json').exists(),'use a fresh prepared run')
    entry=read(artifact(run,'entry.json'))
    items=items_for(entry)
    need(items,'no existing registry input or output data items')
    result=runner.stage('formats',{'tool':entry['biotoolsID'],'items':items})
    claims=result['claims']
    functions=[dict(id=k,mode=', '.join(t.get('term') or t.get('uri','') for t in x['operations']))
               for k,x in {i['function']:i for i in items}.items()]
    for name,rows,fields in [('claims',claims,CLAIMS),('functions',functions,FUNCTIONS),
                             ('evidence',result['evidence'],EVIDENCE)]:
        table(artifact(run,name+'.tsv'),rows,fields)
    candidates=batch(runner.snapshot,artifact(run,'claims.tsv'),5,cache=runner.snapshot/'cache.json',
                     embeddings=runner.embeddings) if claims else []
    # Give the mapper the existing data context without creating any data claims.
    anchors={(x['function'],x['io']):x['data'] for x in items}
    context=[dict(c,registry_data=anchors[c['function'],c['io']]) for c in claims]
    mappings=runner.map_claims(functions,context,candidates)
    table(artifact(run,'mappings.tsv'),mappings,MAPPINGS)
    mapped=unique(mappings,'claim')
    for item in items:
        item['suggestions']=[]
        item['unresolved']=[]
        for c in claims:
            if any(c[k]!=item[k] for k in ('function','io','role')):
                continue
            m=mapped.get(c['id'],{})
            term=runner.idx['terms'].get(m.get('edam_id'))
            if (not term or term['branch']!='format' or term['deprecated'] or term['organizational']
                    or len(term['labels'])!=1 or m.get('confidence') not in ('high','medium')):
                item['unresolved'].append(c)
                continue
            if any(x.get('uri')==term['uri'] for x in item['existing']):
                continue
            suggestion=next((x for x in item['suggestions'] if x['uri']==term['uri']),None)
            if suggestion is None:
                suggestion=dict(uri=term['uri'],term=term['labels'][0],claims=[])
                item['suggestions'].append(suggestion)
            suggestion['claims'].append(c)
    write(run/'formats.json',dict(tool=entry['biotoolsID'],revision=read(artifact(run,'source.json'))['revision'],
          status='unreviewed',items=items,evidence=result['evidence'],limitations=result['limitations']))
