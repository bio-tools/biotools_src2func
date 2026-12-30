"""Build candidate bio.tools JSON and standardized provenance from compact tables."""
import argparse
import json
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote,urlparse
from common import ROOT,BASE,TERM,now,read,write,digest,tsv,unique,split,need
from run_files import artifact, validation_inputs
from consolidation import consolidate_families, validate_groups, merge_format_variants
from source_index import lines,index
from prepare import GITLAB_HOSTS
from edam_index import verify
from edam_search import CLAIMS,BRANCH
import jsonschema

FUNCTIONS=['id','mode']
EVIDENCE=['id','kind','path','start','end','summary']
MAPPINGS=['claim','edam_id','confidence','rationale','alternatives']
PARAMETERS=['id','functions','name','description','type','default_json','default_source','evidence']
EXCLUDED=['description','reason','evidence']


def check_schema(value,name):
    s=read(ROOT/'schemas'/name);jsonschema.Draft202012Validator(s).validate(value)


def evidence_url(source,path,start,end):
    u=source['url']; rev=source['revision']; path=quote(path,safe='/')
    host=urlparse(u).hostname
    if host=='github.com':return f'{u}/blob/{rev}/{path}#L{start}-L{end}'
    if host in GITLAB_HOSTS:return f'{u}/-/blob/{rev}/{path}#L{start}-{end}'
    return f'{u}/src/{rev}/{path}#lines-{start}:{end}'


def build(run,snapshot):
    run=Path(run); snapshot=Path(snapshot)
    for name in ('candidate.json','provenance.candidate.json','biotools.json','provenance.json','validation.json'):
        artifact(run,name).unlink(missing_ok=True)
    idx,manifest=verify(snapshot,raw=True)
    entry=read(artifact(run,'entry.json'));meta=read(artifact(run,'run.json'));source=read(artifact(run,'source.json'));inspection=read(artifact(run,'extraction.json'))
    check_schema(inspection,'extraction.schema.json')
    need(entry['biotoolsID']==meta['tool']['biotoolsID'],'entry identity mismatch')
    indexed=read(artifact(run,'source-index.json'));need(index(source['repo_path'],source['revision'],'' if source['scope']=='.' else source['scope'])==indexed,'source index does not match pinned tree');files={f['path']:f for f in indexed}; source_public={k:v for k,v in source.items() if k not in ('repo_path','version_alignment')}
    funcs=unique(tsv(artifact(run,'functions.tsv'),FUNCTIONS),'id');claim_rows=tsv(artifact(run,'claims.tsv'),CLAIMS);check_schema(claim_rows,'claims.schema.json');claims=unique(claim_rows,'id');evidence=unique(tsv(artifact(run,'evidence.tsv'),EVIDENCE),'id')
    # A duplicated mapping row is a model slip: keep the informative one (with an
    # EDAM ID, else a rationale) and document the dropped duplicates.
    mapping={};duplicate_mappings=[]
    for row in tsv(artifact(run,'mappings.tsv'),MAPPINGS):
        cid=row['claim'].strip()
        need(bool(cid),'mappings.tsv: row without a claim ID')
        prev=mapping.get(cid)
        if prev is None:mapping[cid]=row;continue
        keep,drop=(row,prev) if (bool(row['edam_id']) and not prev['edam_id']) or (bool(row['edam_id'])==bool(prev['edam_id']) and bool(row['rationale']) and not prev['rationale']) else (prev,row)
        mapping[cid]=keep
        print(f'warning: mappings.tsv {cid}: duplicate row dropped (kept edam_id={keep["edam_id"] or "none"})',flush=True)
        duplicate_mappings.append(cid)
    # Missing mapping rows become unresolved claims; unknown mapping rows are
    # dropped — both follow the warn-and-document policy for model slips.
    for cid in sorted(set(claims)-set(mapping)):
        mapping[cid]={'claim':cid,'edam_id':'','confidence':'unresolved','rationale':'No mapping row provided by the mapping stage; treated as unresolved','alternatives':''}
        print(f'warning: claims.tsv {cid}: no mapping row; treated as unresolved',flush=True)
    for cid in sorted(set(mapping)-set(claims)):
        print(f'warning: mappings.tsv: row for unknown claim {cid} dropped',flush=True);del mapping[cid]
    for f in funcs.values():need(bool(f['mode'].strip()),'empty function mode')
    ledger=read(artifact(run,'inspection-extract.json')); need(bool(ledger['ranges']),'no source excerpts inspected')
    ledgers=[ledger]+[read(artifact(run,f'inspection-{stage}.json')) for stage in ('parameters','registry-refinement','correction','review') if artifact(run,f'inspection-{stage}.json').exists()]
    materialized={};e_out={};oversized=[];partial_coverage=[];unread_evidence=set()
    for eid,e in evidence.items():
        p=e['path'];need(e['kind'] in ('code','workflow','test','documentation'),f'{eid}: invalid evidence kind');need(p in files,f'{eid}: source path not indexed');a,b=int(e['start']),int(e['end']);need(1<=a<=b,f'{eid}: invalid evidence range')
        if b-a>=150:oversized.append((eid,a,b))
        if p not in materialized:materialized[p]=lines(source['repo_path'],files[p])
        need(b<=len(materialized[p]),f'{eid}: line outside pinned file')
        if (eid,a,b) not in oversized:
            # Every cited line must have been read via the bounded reader; a near-miss
            # (>=80% of lines read) is kept with a warning and limitation, a mostly
            # or entirely unread range is a hard integrity failure.
            span=range(a,b+1)
            def covered_any(l):return sum(1 for i in span if any(x<=i<=y for x,y in l['ranges'].get(p,[])))
            best=max((covered_any(l) for l in ledgers),default=0);frac=best/len(span)
            if frac<=0:print(f'warning: {eid}: cited range never read via the bounded reader; evidence row rejected and documented',flush=True);unread_evidence.add(eid)
            elif frac<0.8:need(False,f'{eid}: evidence range not inspected via bounded reader (only {int(frac*100)}% of cited lines were read)')
            elif frac<1:print(f'warning: {eid}: only {int(frac*100)}% of the cited range was read via the bounded reader; kept as partial-coverage evidence',flush=True);partial_coverage.append((eid,int(frac*100)))
        need(bool(e['summary'].strip()) and len(e['summary'])<=500,f'{eid}: evidence summary empty or too long')
        e_out[eid]={'id':eid,'kind':e['kind'],'url':evidence_url(source_public,p,a,b),'path':p,'line_start':a,'line_end':b,'summary':e['summary']}
    for eid,a,b in oversized:
        print(f'warning: {eid}: evidence range {a}-{b} spans {b-a+1} lines; kept with the provided summary (contract maximum is 150)',flush=True)
    for eid in sorted(unread_evidence):e_out.pop(eid,None)
    def refs(s, where, strict=True):
        ids=split(s);need(bool(ids),f'{where}: evidence IDs are required, got none');need(len(ids)==len(set(ids)),f'{where}: duplicate evidence IDs')
        unknown=sorted(set(ids)-set(e_out))
        if unknown:
            if strict:need(False,f'{where}: unknown evidence IDs {unknown}')
            print(f'warning: {where}: unknown evidence IDs dropped {unknown}',flush=True)
            ids=[i for i in ids if i in e_out]
        return ids
    selected={};unresolved=[];rejected=[];rejected_ids=set();ann=[];functions=[]; emitted={}; groups={}; generic={f:[] for f in funcs}
    for cid,c in claims.items():
        reject=None
        if c['function'] not in funcs or c['role'] not in BRANCH or not c['description'].strip():reject='invalid claim structure (unknown function, role or empty description)'
        elif (c['role']=='operation' and c['io']) or (c['role']!='operation' and not c['io']):reject='incorrect I/O group'
        if reject:
            rejected_ids.add(cid);rejected.append({'claim_id':cid,'generic_function_id':c['function'],'description':c['description'],'role':c['role'],'io':c['io'] or None,'reason':reject,'evidence_ids':split(c['evidence'])});print(f'warning: {cid}: {reject}; claim rejected and documented, not emitted',flush=True);continue
        raw=split(c['evidence'])
        if unread_refs:=[x for x in raw if x in unread_evidence]:
            rejected_ids.add(cid);rejected.append({'claim_id':cid,'generic_function_id':c['function'],'description':c['description'],'role':c['role'],'io':c['io'] or None,'reason':'all evidence rejected: cites unread source ranges '+' '.join(unread_refs),'evidence_ids':raw});print(f'warning: {cid}: cites unread evidence {unread_refs}; claim rejected and documented',flush=True);continue
        ids=refs(c['evidence'],f'claims.tsv {cid}');m=mapping[cid];need(bool(m['rationale'].strip()),f'{cid}: missing rationale')
        alt=[a for a in split(m['alternatives']) if a in idx['terms']]
        dropped_alt=sorted(set(split(m['alternatives']))-set(alt))
        if dropped_alt:print(f'warning: {cid}: unknown alternative ID(s) {dropped_alt} dropped from documentation',flush=True)
        generic[c['function']].append({'id':cid,'role':c['role'],'io':c['io'] or None,'description':c['description'],'evidence_ids':ids})
        if c['role'].endswith('.data'):
            k=(c['function'],c['role'].split('.')[0],c['io'])
            if k in groups:rejected_ids.add(cid);rejected.append({'claim_id':cid,'generic_function_id':c['function'],'description':c['description'],'role':c['role'],'io':c['io'],'reason':'duplicate data claim for I/O group','evidence_ids':ids});print(f'warning: {cid}: duplicate data claim for I/O group; rejected and documented',flush=True);continue
            groups[k]=cid
        if not m['edam_id']:
            if m['confidence']!='unresolved':rejected_ids.add(cid);rejected.append({'claim_id':cid,'generic_function_id':c['function'],'description':c['description'],'role':c['role'],'io':c['io'],'reason':'empty EDAM ID with non-unresolved confidence','evidence_ids':ids});print(f'warning: {cid}: empty ID with confidence {m["confidence"]}; rejected and documented',flush=True);continue
            category,sep,reason=m['rationale'].partition(':')
            if not sep or not reason.strip() or category not in ('ontology_gap','mapping_gap','out_of_scope'):
                category,reason='mapping_gap',m['rationale']
            unresolved.append({'claim_id':cid,'generic_function_id':c['function'],'description':c['description'],
                               'category':category,'reason':reason.strip(),'evidence_ids':ids,'candidates':alt})
            continue
        ident=m['edam_id']
        sel_reject=None;t=None
        if ident not in idx['terms']:sel_reject=f'unknown EDAM ID {ident}'
        else:
            t=idx['terms'][ident]
            if m['confidence'] not in ('high','medium'):sel_reject=f'invalid confidence {m["confidence"]}'
            elif t['branch']!=BRANCH[c['role']]:sel_reject=f'branch mismatch: {ident} is {t["branch"]}, claim role needs {BRANCH[c["role"]]}'
            elif t['deprecated']:sel_reject=f'deprecated EDAM ID {ident}'
            elif t['organizational']:sel_reject=f'organizational EDAM ID {ident}'
            elif len(t['labels'])!=1:sel_reject=f'EDAM ID {ident} has no single preferred label'
        if sel_reject:
            rejected_ids.add(cid);rejected.append({'claim_id':cid,'generic_function_id':c['function'],'description':c['description'],'role':c['role'],'io':c['io'],'reason':sel_reject,'edam_id':ident,'confidence':m['confidence'],'evidence_ids':ids});print(f'warning: {cid}: {sel_reject}; rejected and documented, not emitted',flush=True);continue
        if c['role']=='operation' and not any(e_out[x]['kind'] in ('code','workflow','test') for x in ids):
            rejected_ids.add(cid);rejected.append({'claim_id':cid,'generic_function_id':c['function'],'description':c['description'],'role':c['role'],'io':c['io'],'reason':'operation lacks code/workflow/test evidence','evidence_ids':ids});print(f'warning: {cid}: operation lacks code/workflow/test evidence; rejected and documented',flush=True);continue
        selected[cid]={'uri':t['uri'],'term':t['labels'][0]}
    for cid,c in claims.items():
        if c['role'].endswith('.format') and cid not in rejected_ids and (c['function'],c['role'].split('.')[0],c['io']) not in groups:
            rejected_ids.add(cid);rejected.append({'claim_id':cid,'generic_function_id':c['function'],'description':c['description'],'role':c['role'],'io':c['io'],'reason':'format claim lacks a data claim in its I/O group','evidence_ids':split(c['evidence'])});print(f'warning: {cid}: format claim lacks a data claim in its I/O group; rejected and documented',flush=True)
    def annotate(cid,pointer):
        c=claims[cid];m=mapping[cid];t=selected[cid];ann.append({'pointer':pointer,'claim_id':cid,'generic_function_id':c['function'],'description':c['description'],**t,'evidence_ids':refs(c['evidence'],f'claims.tsv {cid}'),'rationale':m['rationale'],'confidence':m['confidence'],'alternatives':split(m['alternatives'])});emitted[cid]=pointer
        return t
    operations=defaultdict(list)
    formats=defaultdict(list)
    io_claims=defaultdict(set)
    for cid,c in claims.items():
        fid=c['function']
        if c['role']=='operation':
            if cid in selected:
                operations[fid].append(cid)
            continue
        io_claims[fid].add(cid)
        if c['role'].endswith('.format') and cid in selected:
            direction=c['role'].split('.')[0]
            formats[fid,direction,c['io']].append(cid)

    items_by_function=defaultdict(list)
    for (fid,direction,io),cid in groups.items():
        if cid not in selected:
            continue
        format_ids=formats[fid,direction,io]
        signature=(direction,selected[cid]['uri'],tuple(sorted({selected[x]['uri'] for x in format_ids})))
        items_by_function[fid].append((signature,cid,format_ids))

    # Group first, so every operation from a matching mode is available at emission.
    families={}
    merged_into={}
    for fid in funcs:
        ops=operations[fid]
        if not ops:
            continue
        items=items_by_function[fid]
        items.sort(key=lambda item:item[0])
        signature=tuple(item[0] for item in items)
        represented={cid for _,data,fmt in items for cid in [data,*fmt]}
        if represented!=io_claims[fid]:
            key=('incomplete',fid)
        elif signature:
            key=('io',signature)
        else:
            key=('operations',tuple(sorted({selected[cid]['uri'] for cid in ops})))
        family=families.setdefault(key,[])
        if family:
            merged_into[fid]=family[0]
            print(f'warning: {fid}: merged into {family[0]} (equivalent inputs and outputs)',flush=True)
        family.append(fid)

    families = merge_format_variants(families, items_by_function, operations, selected)
    merged_into = {fid: group[0] for group in families.values() for fid in group[1:]}

    # A mode without I/O claims can contribute evidence to a unique matching
    # operation set. Preserve separate functions when several I/O sets fit.
    io_families_by_ops=defaultdict(list)
    for (kind,_),family in families.items():
        if kind!='operations':
            signature=tuple(sorted({selected[cid]['uri'] for fid in family for cid in operations[fid]}))
            io_families_by_ops[signature].append(family)
    for key in list(families):
        kind,signature=key
        if kind=='operations' and len(io_families_by_ops[signature])==1:
            target=io_families_by_ops[signature][0]
            for fid in families.pop(key):
                merged_into[fid]=target[0]
                print(f'warning: {fid}: merged into {target[0]} (same operations, no I/O claims)',flush=True)
                target.append(fid)

    def equivalent_term(cids,pointer):
        # Each contributing claim keeps its evidence and rationale at the shared pointer.
        for cid in cids:
            annotate(cid,pointer)
        return selected[cids[0]]

    families = {family[0]: family for family in families.values()}
    plan_path = artifact(run, 'consolidation.json')
    proposed = read(plan_path)['groups'] if plan_path.exists() else []
    if proposed:
        validate_groups(proposed, {fid for family in families.values() for fid in family})
        families = consolidate_families(families, proposed)
        merged_into = {fid: root for root, family in families.items() for fid in family if fid != root}

    for family in families.values():
        ptr=f'/function/{len(functions)}'
        ops_by_uri=defaultdict(list)
        for fid in family:
            for cid in operations[fid]:
                ops_by_uri[selected[cid]['uri']].append(cid)
        obj={'operation':[equivalent_term(cids,f'{ptr}/operation/{i}')
                          for i,cids in enumerate(ops_by_uri.values())]}
        matching_by_signature = defaultdict(list)
        for fid in family:
            occurrences = defaultdict(int)
            for item in items_by_function[fid]:
                signature = item[0]
                matching_by_signature[signature, occurrences[signature]].append(item)
                occurrences[signature] += 1
        for matching_items in matching_by_signature.values():
            direction=matching_items[0][0][0]
            data=obj.setdefault(direction,[])
            item_ptr=f'{ptr}/{direction}/{len(data)}'
            item={'data':equivalent_term([cid for _,cid,_ in matching_items],item_ptr+'/data')}
            formats_by_uri=defaultdict(list)
            for _,_,format_ids in matching_items:
                for cid in format_ids:
                    formats_by_uri[selected[cid]['uri']].append(cid)
            if formats_by_uri:
                item['format']=[equivalent_term(cids,f'{item_ptr}/format/{i}')
                                for i,cids in enumerate(formats_by_uri.values())]
            data.append(item)
        functions.append(obj)
    for cid in sorted(selected.keys()-emitted.keys()):
        c=claims[cid]
        fid=c['function']
        record={'claim_id':cid,'generic_function_id':fid,'description':c['description'],
                'reason':'No mapped operation or associated data claim; not emitted',
                'evidence_ids':refs(c['evidence'],f'claims.tsv {cid}'),'candidates':[mapping[cid]['edam_id']]}
        # A function needs any one supported operation. A format additionally
        # needs the data item for this direction and group, never another one.
        if not operations[fid]:
            record['needs_one_operation']=[x['id'] for x in generic[fid]
                                           if x['role']=='operation' and x['id'] not in rejected_ids
                                           and any(e_out[e]['kind'] in ('code','workflow','test')
                                                   for e in x['evidence_ids'])]
            if not record['needs_one_operation']:
                record['needs_operation_evidence_for']=fid
        if c['role'].endswith('.format'):
            parent=groups.get((fid,c['role'].split('.')[0],c['io']))
            if parent not in selected:
                record['needs_data']=parent if parent not in rejected_ids else None
        record['category']='dependency_gap'
        unresolved.append(record)
    parameters=[];links=defaultdict(list)
    if artifact(run,'parameters.tsv').exists():
        for pid,r in unique(tsv(artifact(run,'parameters.tsv'),PARAMETERS),'id').items():
            fids=split(r['functions']);need(bool(fids) and len(fids)==len(set(fids)) and set(fids)<=set(funcs),f'{pid}: bad function links')
            need(r['name'].strip() and r['description'].strip() and r['type'].strip(),f'{pid}: missing parameter metadata')
            need(r['default_source'] in ('code','example','documentation','unknown','none'),f'{pid}: invalid default_source')
            default=json.loads(r['default_json']) if r['default_json'] else None
            need(r['default_source'] not in ('unknown','none') or default is None,f'{pid}: unknown/none default must be null')
            parameters.append({'id':pid,'functions':fids,'name':r['name'],'description':r['description'],'type':r['type'],'default':default,'default_source':r['default_source'],'evidence_ids':refs(r['evidence'],f'parameters.tsv {pid}')})
            for f in fids:links[f].append(pid)
    excluded=[]
    if artifact(run,'excluded.tsv').exists():
        for i,e in enumerate(tsv(artifact(run,'excluded.tsv'),EXCLUDED),1):excluded.append({'description':e['description'],'reason':e['reason'],'evidence_ids':refs(e['evidence'],f'excluded.tsv row {i}',strict=False)})
    # Identify registry-only terms for the independent source review.
    reg_uris=set()
    for rf in entry.get('function',[]) or []:
        for o in rf.get('operation',[]):reg_uris.add(o.get('uri'))
        for item in rf.get('input',[])+rf.get('output',[]):
            reg_uris.add(item.get('data',{}).get('uri'))
            for fm in item.get('format',[]):reg_uris.add(fm.get('uri'))
    emitted_uris={a['uri'] for a in ann}
    registry_evidence=[]
    for u in sorted(x for x in reg_uris if x):
        term=idx['terms'].get(u.rsplit('/',1)[-1],{}).get('labels',['?'])[0] if u.rsplit('/',1)[-1] in idx['terms'] else u
        if u in emitted_uris:status='kept (evidenced and emitted)'
        else:status='pending'
        registry_evidence.append({'uri':u,'term':term,'status':status})
    tool={k:entry[k] for k in ('name','description','homepage','biotoolsID') if k in entry};tool['function']=functions
    schema=read(snapshot/'biotoolsj.json');payload=[tool] if schema['type']=='array' else tool
    need(bool(functions),'no evidenced mapped operations: use blocked/partial workflow, no candidate')
    cls=jsonschema.validators.validator_for(schema);cls(schema,format_checker=cls.FORMAT_CHECKER).validate(payload)
    limitations=inspection['limitations'].copy()
    for fid in funcs:
        if not any(c['function']==fid and c['role']=='operation' and cid in emitted for cid,c in claims.items()):limitations.append(f'{fid}: no emitted operation')
    limitations.extend(f'{eid}: evidence range spans {b-a+1} lines, exceeds the 150-line contract and is summarized, not verified line-by-line' for eid,a,b in oversized)
    limitations.extend(f'{cid}: duplicate mapping row dropped, kept the informative one' for cid in duplicate_mappings)
    limitations.extend(f'{eid}: only {pct}% of the cited evidence range was read via the bounded reader; coverage is partial' for eid,pct in partial_coverage)
    if any(l['budget_exhausted'] for l in ledgers):limitations.append('Inspection budget exhausted')
    annotation_count=len(set(emitted.values()))
    p={'provenance_version':'2.0.0','run':{k:v for k,v in meta.items() if k not in ('tool','source_candidates')},'tool':meta['tool'],'source':source_public,'resources':manifest,'inspection':{**inspection,'ledgers':[{k:v for k,v in l.items() if k!='ranges'} for l in ledgers],'files_inspected':sorted({x for l in ledgers for x in l['ranges']})},'generic_functions':[{'id':fid,'mode':f['mode'],'claims':generic[fid],'parameters':links[fid],**({'merged_into':merged_into[fid]} if fid in merged_into else {})} for fid,f in funcs.items()],'evidence':list(e_out.values()),'annotations':ann,'unresolved':unresolved,'rejected':rejected,'excluded':excluded,'parameters':parameters,'parameter_status':'provided' if artifact(run,'parameters.tsv').exists() else 'not_requested','existing_annotation_comparison':{'original_functions':entry.get('function',[]),'registry_evidence':registry_evidence,'review':'pending'},'limitations':limitations,'blockers':[],'status':'partial' if limitations or unresolved or rejected else 'complete','semantic_review':{'status':'pending','human_review':'pending'},'validation':{'status':'pass','checked_at':now(),'owl_and_index_match':True,'ontology_terms_checked':annotation_count,'schema_valid':True,'evidence_ranges_checked':True,'evidence_meaning_verified':False,'semantic_correctness_verified':False,'inputs':{f.name:digest(f) for f in validation_inputs(run)}}}
    if proposed:
        p['run']['function_consolidation'] = proposed
    check_schema(p,'provenance.schema.json')
    write(artifact(run,'candidate.json'),payload);p['validation']['candidate_sha256']=digest(artifact(run,'candidate.json'));write(artifact(run,'provenance.candidate.json'),p);write(artifact(run,'validation.json'),p['validation'])
    return {'status':'validated_candidate','functions':len(functions),'annotations':annotation_count,'unresolved':len(unresolved)}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run',required=True);p.add_argument('--snapshot',required=True);a=p.parse_args()
    try:print(json.dumps(build(a.run,a.snapshot)))
    except Exception as e:
        write(artifact(a.run,'validation.json'),{'status':'fail','error':str(e),'checked_at':now()});raise SystemExit(str(e))
