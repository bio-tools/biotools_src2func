#!/usr/bin/env python3
"""Local, deterministic EDAM and biotoolsSchema validation; never executes tool code."""
import argparse
import difflib
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import jsonschema
from rdflib import Graph, URIRef
from rdflib.namespace import OWL, RDF, RDFS

BASE = 'http://edamontology.org/'
TERM = re.compile(r'^http://edamontology\.org/(operation|data|format|topic)_\d{4}$')
ROOTS = {BASE+x for x in ('operation_0004', 'data_0006', 'format_1915', 'topic_0003')}
OBO = 'http://www.geneontology.org/formats/oboInOwl#'
CACHE = Path(__file__).resolve().parent.parent/'resources'
INDEX = CACHE/'edam-terms.json'
DEF_SNIPPET = 160


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write(path, obj):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True)+'\n', encoding='utf-8')
    tmp.replace(path)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def vals(g, node, predicates):
    return sorted({str(v) for p in predicates for v in g.objects(node, URIRef(p))})


def load_ontology(path):
    g = Graph().parse(str(path), format='xml')
    result = {}
    for node in set(g.subjects(RDF.type, OWL.Class)):
        uri = str(node)
        match = TERM.fullmatch(uri)
        if not match:
            continue
        labels = sorted({str(x) for x in g.objects(node, RDFS.label) if getattr(x, 'language', None) in (None, 'en')})
        deprecated = any(str(x).lower() in ('true', '1') for x in g.objects(node, OWL.deprecated))
        subsets = vals(g, node, [OBO+'inSubset'])
        deprecated |= any(s.rsplit('/', 1)[-1].rsplit('#', 1)[-1].lower() == 'obsolete' for s in subsets)
        parents = sorted(str(x) for x in g.objects(node, RDFS.subClassOf) if isinstance(x, URIRef))
        synonyms = vals(g, node, [OBO+x for x in ('hasExactSynonym','hasNarrowSynonym','hasBroadSynonym','hasRelatedSynonym')])
        definitions = vals(g, node, [OBO+'hasDefinition', 'http://purl.obolibrary.org/obo/IAO_0000115', BASE+'definition'])
        result[uri] = {'uri': uri, 'branch': match[1], 'labels': labels, 'deprecated': deprecated,
                       'organizational': uri in ROOTS, 'synonyms': synonyms, 'definitions': definitions, 'parents': parents}
    if not result or not all(any(t['branch']==b for t in result.values()) for b in ('operation','data','format')):
        raise ValueError('OWL does not contain all required EDAM branches')
    versions = sorted({str(x) for n in g.subjects(RDF.type, OWL.Ontology) for x in g.objects(n, OWL.versionIRI)})
    infos = sorted({str(x) for n in g.subjects(RDF.type, OWL.Ontology) for x in g.objects(n, OWL.versionInfo)})
    return result, {'version_iris': versions, 'version_info': infos}


# --- Term index: parse the OWL once, reuse the compact term table everywhere. ---

INDEX_VERSION = 1


def build_index(owl, out=None):
    terms, meta = load_ontology(owl)
    doc = {'index_version': INDEX_VERSION, 'owl': str(Path(owl).resolve()), 'owl_sha256': digest(owl),
           'built_at': now(), 'edam': meta, 'terms': terms}
    if out is not None:
        write(out, doc)
    return doc


def load_index(path):
    if not Path(path).exists():
        raise ValueError(f'no term index at {path}; build it once per frozen OWL with: curate.py index --owl <EDAM.owl>')
    doc = read(path)
    if doc.get('index_version') != INDEX_VERSION or not isinstance(doc.get('terms'), dict) or not doc['terms'] \
            or not doc.get('owl_sha256'):
        raise ValueError(f'invalid or outdated term index at {path}; rebuild with: curate.py index --owl <EDAM.owl>')
    return doc


def get_terms(a):
    if getattr(a, 'owl', None):
        return load_ontology(a.owl)[0]
    return load_index(Path(a.index))['terms']


def snippet(text, limit=DEF_SNIPPET):
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit-1].rstrip()+'…'


def match_terms(terms, query, branch, limit, full=False):
    q = query.casefold().strip()
    tokens = set(re.findall(r'\w+', q))
    if not tokens:
        raise ValueError('query must contain words')
    found = []
    for t in terms.values():
        if t['deprecated'] or t['organizational'] or t['branch'] != branch:
            continue
        scores = []
        for s in t['labels']+t['synonyms']:
            s = s.casefold()
            st = set(re.findall(r'\w+', s))
            overlap = len(tokens & st)/len(tokens | st)
            scores.append(1.0 if q==s else 0.6*overlap+0.4*difflib.SequenceMatcher(None,q,s).ratio())
        score = max(scores, default=0)
        if score:
            found.append((score, t))
    found.sort(key=lambda x: (-x[0],x[1]['uri']))
    out = []
    for s, t in found[:max(1, limit)]:
        rec = {'score': round(s, 4), 'uri': t['uri'], 'term': t['labels'][0] if t['labels'] else t['uri'],
               'definition': snippet(t['definitions'][0]) if t['definitions'] else '',
               'parents': [terms[p]['labels'][0] for p in t['parents'] if p in terms and terms[p]['labels']]}
        if full:
            rec['synonyms'] = t['synonyms']
            rec['definitions'] = t['definitions']
        out.append(rec)
    return out


def index_cmd(a):
    doc = build_index(a.owl, a.out)
    branches = {}
    for t in doc['terms'].values():
        branches[t['branch']] = branches.get(t['branch'], 0)+1
    print(json.dumps({'index': str(Path(a.out)), 'owl_sha256': doc['owl_sha256'], 'terms': len(doc['terms']),
                      'branches': branches, 'edam_version_iris': doc['edam']['version_iris']}, indent=2))
    return 0


def search(a):
    terms = get_terms(a)
    print(json.dumps({'index': str(Path(a.index)), 'query': a.query, 'branch': a.branch,
                      'matches': match_terms(terms, a.query, a.branch, a.limit, a.full)}, ensure_ascii=False, indent=2))
    return 0


def find_term(terms, uri):
    t = terms.get(uri)
    if not t:
        raise ValueError('URI not found in index: '+uri)
    return t


def term_cmd(a):
    terms = get_terms(a)
    t = find_term(terms, a.uri)
    rec = {'uri': t['uri'], 'term': t['labels'][0] if t['labels'] else t['uri'], 'branch': t['branch'],
           'deprecated': t['deprecated'], 'organizational': t['organizational'],
           'definitions': t['definitions'], 'parents': {p: terms[p]['labels'] for p in t['parents'] if p in terms},
           'children': [{'uri': c['uri'], 'term': c['labels'][0] if c['labels'] else c['uri'], 'deprecated': c['deprecated']}
                        for c in sorted(terms.values(), key=lambda x: x['uri']) if a.uri in c['parents']]}
    if a.full:
        rec['synonyms'] = t['synonyms']
    print(json.dumps(rec, ensure_ascii=False, indent=2))
    return 0


def children_cmd(a):
    terms = get_terms(a)
    t = find_term(terms, a.uri)
    kids = [{'uri': c['uri'], 'term': c['labels'][0] if c['labels'] else c['uri'], 'deprecated': c['deprecated']}
            for c in sorted(terms.values(), key=lambda x: x['uri']) if a.uri in c['parents']]
    print(json.dumps({'uri': t['uri'], 'term': t['labels'][0] if t['labels'] else t['uri'], 'children': kids},
                     ensure_ascii=False, indent=2))
    return 0


def map_cmd(a):
    terms = get_terms(a)
    queries = read(a.queries)
    if not isinstance(queries, dict) or not queries:
        raise ValueError('queries file must be a non-empty object of key -> {branch, query}')
    results, done = {}, {}
    for key, spec in queries.items():
        branch, query = spec.get('branch'), spec.get('query')
        if branch not in ('operation','data','format','topic') or not isinstance(query, str):
            raise ValueError(f'{key}: require branch (operation/data/format/topic) and a query string')
        qkey = (branch, query.casefold().strip())
        if qkey not in done:
            done[qkey] = match_terms(terms, query, branch, a.limit, a.full)
        results[key] = done[qkey]
    print(json.dumps({'index': str(Path(a.index)), 'results': results}, ensure_ascii=False, indent=2))
    return 0


def validate(a):
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    target = out/'biotools.json'
    # Do not destroy an input accidentally supplied under the final output path.
    inputs = [Path(getattr(a,k)).resolve() for k in ('entry','functions','provenance','schema') if getattr(a,k)]
    for opt in ('owl','index'):
        if getattr(a,opt,None): inputs.append(Path(getattr(a,opt)).resolve())
    if target.resolve() in inputs or (out/'provenance.json').resolve() in inputs:
        raise ValueError('input and final output paths must be different')
    target.unlink(missing_ok=True)
    errors = []
    checks = []
    p = {}
    meta = {}
    def err(msg): errors.append(msg)
    def require(ok, msg):
        if not ok: err(msg)
    def nonempty(v): return isinstance(v,str) and bool(v.strip())
    try:
        p = read(a.provenance)
        if not isinstance(p,dict):
            p = {}; raise ValueError('provenance must be an object')
        entry, functions, schema = read(a.entry), read(a.functions), read(a.schema)
        if a.owl:
            terms, ometa = load_ontology(a.owl)
            meta = {'owl_sha256': digest(a.owl), 'owl_source': str(Path(a.owl).resolve()), **ometa}
        else:
            doc = load_index(a.index)
            terms = doc['terms']
            meta = {'owl_sha256': doc['owl_sha256'], 'owl_source': doc['owl'], 'owl_index': str(Path(a.index).resolve()),
                    'index_built_at': doc['built_at'], **doc['edam']}
        meta.update({'schema_sha256':digest(a.schema), 'entry_sha256':digest(a.entry), 'functions_draft_sha256':digest(a.functions), 'provenance_draft_sha256':digest(a.provenance), 'validator_sha256':digest(__file__)})
        if not isinstance(entry,dict) or not isinstance(functions,list) or not isinstance(schema,dict):
            raise ValueError('entry and schema must be objects and functions must be an array')
        tool = {k: entry[k] for k in ('name','description','homepage','biotoolsID') if k in entry}
        # Authoring-only fields (parameters) are consumed for cross-checks, never emitted.
        tool['function'] = [{k: f[k] for k in ('operation','input','output','note','cmd') if isinstance(f,dict) and k in f} if isinstance(f,dict) else f for f in functions]
        require(bool(functions),'no proposed functions: use blocked or unresolved workflow')
        require(nonempty(tool.get('biotoolsID')), 'entry must have a resolved biotoolsID')
        expected = {}
        def concept(c, branch, ptr):
            start = len(errors)
            if not isinstance(c,dict):
                err(ptr+': concept must be an object'); return
            require(set(c)=={'uri','term'},ptr+': require exactly uri and term')
            uri,label = c.get('uri'),c.get('term')
            if not isinstance(uri,str) or not isinstance(label,str):
                err(ptr+': require string URI and label'); return
            expected[ptr] = (uri,label)
            t = terms.get(uri)
            if not t: err(ptr+': URI not found in OWL: '+uri)
            else:
                require(t['branch']==branch,ptr+': incorrect ontology branch')
                require(t['labels']==[label],ptr+': preferred label mismatch; OWL labels='+repr(t['labels']))
                require(not t['deprecated'],ptr+': deprecated term')
                require(not t['organizational'],ptr+': organizational root')
            checks.append({'pointer':ptr,'uri':uri,'term':label,'expected_branch':branch,'status':'pass' if len(errors)==start else 'fail','term_key':(uri,label)})
        def term_list(items, branch, ptr, required=False):
            if not isinstance(items,list): err(ptr+': must be an array'); return
            if required: require(bool(items),ptr+': must not be empty')
            seen=set()
            for i,c in enumerate(items):
                concept(c,branch,f'{ptr}/{i}')
                if isinstance(c,dict) and isinstance(c.get('uri'),str):
                    require(c['uri'] not in seen,ptr+': duplicate URI '+c['uri']); seen.add(c['uri'])
        for i,f in enumerate(functions):
            base=f'/function/{i}'
            if not isinstance(f,dict): err(base+': must be an object'); continue
            require(set(f)<= {'operation','input','output','note','cmd','parameters'},base+': unexpected field')
            plist=f.get('parameters',[])
            if not isinstance(plist,list) or not all(isinstance(x,str) and x.strip() for x in plist):
                err(base+'/parameters: must be an array of parameter ID strings')
            term_list(f.get('operation'), 'operation',base+'/operation',True)
            for direction in ('input','output'):
                items=f.get(direction,[])
                if not isinstance(items,list): err(base+'/'+direction+': must be array'); continue
                for j,item in enumerate(items):
                    ptr=f'{base}/{direction}/{j}'
                    if not isinstance(item,dict): err(ptr+': must be object'); continue
                    require(set(item)<= {'data','format'},ptr+': unexpected field')
                    concept(item.get('data'),'data',ptr+'/data')
                    term_list(item.get('format',[]),'format',ptr+'/format')
        # Official schema defines the root; do not silently substitute a local schema.
        if schema.get('type')=='array': payload=[tool]
        elif schema.get('type')=='object': payload=tool
        else: raise ValueError('unrecognized official schema root; expected array or object')
        cls=jsonschema.validators.validator_for(schema); cls.check_schema(schema)
        for e in sorted(cls(schema,format_checker=cls.FORMAT_CHECKER).iter_errors(payload), key=lambda e: str(list(e.absolute_path))):
            err('JSON Schema '+str(list(e.absolute_path))+': '+e.message)
        # Provenance coverage and internal references.
        require(p.get('provenance_version')=='1.0.0','unsupported provenance version')
        require(p.get('status') in ('partial','complete'),'status must be partial or complete for validation')
        for k in ('run','tool','source','resources','inspection','existing_annotation_comparison','semantic_review'):
            require(isinstance(p.get(k),dict),'missing provenance object '+k)
        for k in ('generic_functions','evidence','annotations','unresolved','excluded','blockers','parameters'):
            require(isinstance(p.get(k),list),'missing provenance array '+k)
        for k,fields in {'run':['id','started_at','model','skill_version'], 'tool':['biotoolsID','entry_url','retrieved_at'], 'source':['url','revision','identity_rationale','version_alignment'], 'resources':['edam_url','schema_url'], 'inspection':['scope'], 'existing_annotation_comparison':['summary'], 'existing_annotation_comparison':['summary'], 'semantic_review':['notes']}.items():
            for field in fields: require(nonempty(p.get(k,{}).get(field)),f'missing provenance {k}.{field}')
        require(p.get('tool',{}).get('biotoolsID')==tool.get('biotoolsID'),'provenance tool ID mismatch')
        src=p.get('source',{}); rev=src.get('revision',''); rt=src.get('revision_type')
        require(isinstance(rev,str) and ((rt=='git_commit' and re.fullmatch(r'[0-9a-fA-F]{40}|[0-9a-fA-F]{64}',rev)) or (rt=='archive_sha256' and re.fullmatch(r'[0-9a-fA-F]{64}',rev))), 'source requires full Git revision or archive SHA-256')
        require(src.get('version_alignment') in ('matched','mismatch','unknown'),'invalid version alignment')
        require(p.get('semantic_review',{}).get('performed') is True,'semantic review must be performed before validation')
        require(p.get('semantic_review',{}).get('human_review')=='pending','human review must remain pending')
        require(not p.get('blockers'),'blocked run cannot yield validated output')
        if p.get('status')=='complete':
            require(not p.get('unresolved') and not p.get('inspection',{}).get('limitations') and src.get('version_alignment')=='matched','material limitations/unresolved claims/unknown version require partial status')
        evidence={}
        for ev in p.get('evidence',[]):
            if not isinstance(ev,dict): err('evidence must be object'); continue
            eid=ev.get('id'); kind=ev.get('kind')
            if not nonempty(eid): err('missing evidence ID'); continue
            require(eid not in evidence,'duplicate evidence ID '+eid)
            evidence[eid]=ev
            require(kind in ('code','workflow','test','documentation','publication','registry'),eid+': invalid evidence kind')
            require(nonempty(ev.get('url')) and nonempty(ev.get('summary')),eid+': missing URL or summary')
            if kind in ('code','workflow','test'):
                lo,hi=ev.get('line_start'),ev.get('line_end')
                require(nonempty(ev.get('path')) and type(lo) is int and type(hi) is int and 1<=lo<=hi,eid+': source evidence requires path and line range')
                if rt=='git_commit': require(isinstance(rev,str) and rev in ev.get('url',''),eid+': Git evidence URL must include pinned revision')
        def evidence_refs(obj, where):
            ids=obj.get('evidence_ids')
            if not isinstance(ids,list) or not ids or not all(isinstance(x,str) and x in evidence for x in ids):
                err(where+': missing or unknown evidence references'); return []
            return ids
        generic={}
        for f in p.get('generic_functions',[]):
            if not isinstance(f,dict): err('generic function must be object'); continue
            fid=f.get('id')
            if not nonempty(fid): err('missing generic function ID'); continue
            require(fid not in generic,'duplicate generic function '+fid); generic[fid]=f
            require(nonempty(f.get('mode')),fid+': missing mode')
            for k in ('operations','inputs','outputs'): require(isinstance(f.get(k),list),fid+': missing '+k)
            evidence_refs(f,fid)
        covered=set(); code_functions=set(); function_ids={}
        for ann in p.get('annotations',[]):
            if not isinstance(ann,dict): err('annotation must be object'); continue
            ptr=ann.get('pointer')
            if not isinstance(ptr,str) or ptr not in expected: err('unknown annotation pointer '+repr(ptr)); continue
            require(ptr not in covered,'duplicate annotation pointer '+ptr); covered.add(ptr)
            require((ann.get('uri'),ann.get('term'))==expected[ptr],ptr+': provenance term differs from proposed term')
            fid=ann.get('generic_function_id')
            require(isinstance(fid,str) and fid in generic,ptr+': unknown generic function ID')
            require(nonempty(ann.get('description')) and nonempty(ann.get('rationale')),ptr+': missing generic description or rationale')
            require(ann.get('confidence') in ('high','medium'),ptr+': only high/medium confidence accepted')
            require(isinstance(ann.get('alternatives'),list),ptr+': alternatives must be array')
            ids=evidence_refs(ann,ptr)
            fidx=ptr.split('/')[2]
            if fidx in function_ids: require(function_ids[fidx]==fid,ptr+': inconsistent generic function ID within function')
            else: function_ids[fidx]=fid
            if '/operation/' in ptr and any(evidence[x]['kind'] in ('code','workflow','test') for x in ids): code_functions.add(fidx)
        for ptr in sorted(set(expected)-covered): err('missing annotation provenance '+ptr)
        for i in range(len(functions)): require(str(i) in code_functions,f'/function/{i}: no operation backed by code/workflow/test evidence')
        # Parameter documentation is provenance-only: it must not alter the registry payload shape.
        params=p.get('parameters',[])
        require(isinstance(params,list),'provenance parameters must be an array')
        if not isinstance(params,list): params=[]
        param_ids=set()
        for prm in params:
            if not isinstance(prm,dict): err('parameter must be object'); continue
            pid=prm.get('id')
            if not nonempty(pid): err('missing parameter ID'); continue
            require(pid not in param_ids,'duplicate parameter ID '+pid); param_ids.add(pid)
            require(nonempty(prm.get('name')) and nonempty(prm.get('description')),pid+': missing parameter name or description')
            require(isinstance(prm.get('generic_function_ids'),list) and prm['generic_function_ids'] and all(isinstance(x,str) and x in generic for x in prm['generic_function_ids']),pid+': parameters must reference at least one known generic function ID')
            defval=prm.get('default_value')
            require(defval is None or isinstance(defval,(str,int,float,bool)),pid+': default_value must be string, number or boolean')
            if defval is not None and prm.get('default_source') is None: err(pid+': default_value requires default_source')
            require(prm.get('default_source') in (None,'code_default','documented_default','example_value','unknown'),pid+': invalid default_source')
            if prm.get('default_source')=='code_default' or prm.get('default_source')=='example_value':
                require(prm.get('value_evidence_ids') and isinstance(prm.get('value_evidence_ids'),list),pid+': code/example defaults need value_evidence_ids')
            refs=prm.get('value_evidence_ids')
            if refs is not None:
                require(isinstance(refs,list) and all(isinstance(x,str) and x in evidence for x in refs),pid+': unknown value evidence reference')
            require(isinstance(prm.get('value_type'),str) and bool(prm.get('value_type').strip()),pid+': missing value_type')
            if prm.get('value_type')=='enum':
                require(isinstance(prm.get('allowed_values'),list) and prm['allowed_values'] and all(isinstance(x,(str,int,float,bool)) for x in prm['allowed_values']),pid+': enum parameters need a non-empty allowed_values array')
        # Cross-check per-function parameter assignment (functions.draft.json) against provenance.
        assigned={}
        for i,f in enumerate(functions):
            if not isinstance(f,dict): continue
            fid_list=f.get('parameters',[])
            if not isinstance(fid_list,list): continue
            for pid in fid_list:
                if not isinstance(pid,str) or pid not in param_ids:
                    err(f'/function/{i}/parameters: unknown parameter ID '+repr(pid)); continue
                fid=function_ids.get(str(i))
                prm=next((q for q in params if isinstance(q,dict) and q.get('id')==pid),None)
                if fid is None or not isinstance(prm,dict) or fid not in prm.get('generic_function_ids',[]):
                    err(f'/function/{i}/parameters: parameter {pid} is not linked to this function in provenance')
                else: assigned.setdefault(pid,set()).add(fid)
        for prm in params:
            if not isinstance(prm,dict): continue
            for fid in prm.get('generic_function_ids',[]):
                if isinstance(fid,str) and fid in generic and fid not in assigned.get(prm.get('id'),set()):
                    err('parameter '+str(prm.get('id'))+': linked to '+fid+' in provenance but not assigned to that function in functions.draft.json')
        if not errors:
            write(target,payload)
            meta['output_sha256']=digest(target)
    except Exception as e:
        err(type(e).__name__+': '+str(e))
    p['validation']={'status':'pass' if not errors else 'fail','checked_at':now(), 'resources':meta, 'terms':checks, 'errors':errors, 'semantic_correctness_verified':False, 'evidence_content_verified':False}
    if errors: p['status']='validation_failed'; target.unlink(missing_ok=True)
    write(out/'provenance.json',p)
    print(json.dumps({'status':p['validation']['status'],'errors':errors,'terms_checked':len(checks),'output':str(target) if not errors else None},indent=2))
    return int(bool(errors))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    common=argparse.ArgumentParser(add_help=False)
    common.add_argument('--index',default=str(INDEX),help='term index JSON (default: resources/edam-terms.json)')
    common.add_argument('--owl',default=None,help='EDAM OWL override; parses it directly without touching the index')
    s=sub.add_parser('index',help='build the EDAM term index from a frozen OWL snapshot')
    s.add_argument('--owl',required=True)
    s.add_argument('--out',default=str(INDEX),help='index destination (default: resources/edam-terms.json)')
    s.set_defaults(func=index_cmd)
    s=sub.add_parser('search',parents=[common],help='lexical candidate search with compact output')
    s.add_argument('--branch',choices=['operation','data','format','topic'],required=True)
    s.add_argument('--query',required=True)
    s.add_argument('--limit',type=int,default=8)
    s.add_argument('--full',action='store_true',help='include synonyms and full definitions')
    s.set_defaults(func=search)
    s=sub.add_parser('term',parents=[common],help='inspect a single concept: definition, parents, children')
    s.add_argument('--uri',required=True)
    s.add_argument('--full',action='store_true',help='include synonyms')
    s.set_defaults(func=term_cmd)
    s=sub.add_parser('children',parents=[common],help='list direct children of a concept')
    s.add_argument('--uri',required=True)
    s.set_defaults(func=children_cmd)
    s=sub.add_parser('map',parents=[common],help='batch candidate search for many descriptions in one call')
    s.add_argument('--queries',required=True,help='JSON object: key -> {branch, query}')
    s.add_argument('--limit',type=int,default=5)
    s.add_argument('--full',action='store_true',help='include synonyms and full definitions')
    s.set_defaults(func=map_cmd)
    v=sub.add_parser('validate')
    for k in ('entry','functions','provenance','schema','out'): v.add_argument('--'+k,required=True)
    g=v.add_mutually_exclusive_group(required=True)
    g.add_argument('--owl',help='parse the EDAM OWL directly')
    g.add_argument('--index',help='use a prebuilt EDAM term index (recommended)')
    v.set_defaults(func=validate)
    args=parser.parse_args()
    try: return args.func(args)
    except Exception as e: print(str(e),file=sys.stderr); return 1


if __name__=='__main__': sys.exit(main())
