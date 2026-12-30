"""Apply a bounded refinement plan to drafts using verified registry findings."""
from pathlib import Path

from build import EVIDENCE, FUNCTIONS, MAPPINGS
from common import need, read, split, tsv, unique
from run_files import artifact
from edam_search import BRANCH, CLAIMS


def registry_roles(functions):
    roles = {}
    for function in functions:
        for operation in function.get('operation', []):
            roles.setdefault(operation.get('uri'), set()).add('operation')
        for direction in ('input', 'output'):
            for item in function.get(direction, []):
                roles.setdefault(item.get('data', {}).get('uri'), set()).add(direction+'.data')
                for fmt in item.get('format', []):
                    roles.setdefault(fmt.get('uri'), set()).add(direction+'.format')
    return roles


def apply_plan(run, plan, supported):
    run = Path(run)
    functions = unique(tsv(artifact(run,'functions.tsv'), FUNCTIONS), 'id')
    claims = unique(tsv(artifact(run,'claims.tsv'), CLAIMS), 'id')
    evidence = unique(tsv(artifact(run,'evidence.tsv'), EVIDENCE), 'id')
    mappings = tsv(artifact(run,'mappings.tsv'), MAPPINGS)
    paths = {file['path']: file['category'] for file in read(artifact(run,'source-index.json'))}

    for fid, function in unique(plan['functions'], 'id').items():
        need(fid not in functions and function['mode'].strip(), f'invalid new function: {fid}')
        functions[fid] = function

    applied = {}
    original_ids = set(claims)
    evidence_ids = {}
    next_claim = next_evidence = 1
    for edit in plan['edits']:
        need(isinstance(edit, dict), 'registry edit must be an object')
        fields = {'uri', 'rationale'}
        # A model may supply a proposed ID along with a complete new claim.
        # Allocate the real ID locally. An unknown ID alone is still invalid.
        if (isinstance(edit.get('claim'),str) and edit['claim'] not in original_ids
                and {'function','role','io','description'} <= edit.keys()):
            edit = {k:v for k,v in edit.items() if k!='claim'}
        expected = fields | ({'claim'} if 'claim' in edit else {'function', 'role', 'io', 'description'})
        need(expected<=set(edit) and all(isinstance(edit[key], str) for key in expected),
             'invalid registry edit fields')
        extra=set(edit)-expected
        if extra:
            print('warning: registry edit has unknown fields (ignored): '+', '.join(sorted(extra)),flush=True)
        uri = edit['uri']
        need(uri in supported and edit['rationale'].strip(), f'invalid registry edit for {uri}')
        term = supported[uri]
        if 'claim' in edit:
            cid = edit['claim']
            need(cid in claims and cid not in applied, f'invalid or duplicate remapped claim: {cid}')
            claim = claims[cid]
        else:
            while f'C{next_claim:02d}' in claims:
                next_claim += 1
            cid = f'C{next_claim:02d}'
            claim = {'id': cid, 'evidence': '', **{k: edit[k] for k in ('function','role','io','description')}}
            claims[cid] = claim
        role = claim['role']
        need(role in term['roles'] and BRANCH[role]==term['id'].split('_', 1)[0],
             f'{uri} is unverified for role {role}')
        need(claim['function'] in functions and claim['description'].strip(), f'invalid claim {cid}')
        need(bool(claim['io'])==(role!='operation'), f'invalid I/O group for {cid}')
        if uri not in evidence_ids:
            ids = []
            for citation in term['ranges']:
                while f'E{next_evidence:02d}' in evidence:
                    next_evidence += 1
                eid = f'E{next_evidence:02d}'
                path = citation['path']
                category = paths[path]
                kind = 'documentation' if category=='docs' or Path(path).suffix.lower() in (
                    '.md', '.rmd', '.rst', '.txt', '.json', '.toml', '.yaml', '.yml'
                ) else 'test' if category=='tests' else 'code'
                reason = ' '.join(term['reason'].split())[:500]
                evidence[eid] = {'id': eid, 'kind': kind, 'path': path, 'start': citation['start'],
                                 'end': citation['end'], 'summary': reason}
                ids.append(eid)
            evidence_ids[uri] = ids
        claim['evidence'] = ';'.join(dict.fromkeys(split(claim['evidence']) + evidence_ids[uri]))
        alternatives = dict.fromkeys(row['edam_id'] for row in mappings
                                      if row['claim']==cid and row['edam_id'] and row['edam_id']!=term['id'])
        mappings = [row for row in mappings if row['claim']!=cid]
        mappings.append(dict(claim=cid, edam_id=term['id'], confidence='medium',
                             rationale=edit['rationale'], alternatives=';'.join(alternatives)))
        applied[cid] = uri
    return (list(functions.values()), list(claims.values()), list(evidence.values()), mappings), applied
