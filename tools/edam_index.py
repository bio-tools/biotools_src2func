"""Freeze an EDAM OWL and schema snapshot; build a local ontology index."""
import argparse
import shutil
from pathlib import Path
from common import read, write, digest, now, need, ROOT, env, load_env
from ontology import load_ontology
import jsonschema


def freeze(owl, schema, out, owl_url, schema_url):
    out = Path(out)
    need(not out.exists() or not any(out.iterdir()), 'snapshot must be a new empty directory')
    out.mkdir(parents=True, exist_ok=True)
    terms, metadata = load_ontology(owl)
    s = read(schema)
    jsonschema.validators.validator_for(s).check_schema(s)
    need(s.get('type') in ('array', 'object'), 'unsupported schema root')
    shutil.copyfile(owl, out/'EDAM.owl')
    shutil.copyfile(schema, out/'biotoolsj.json')
    index = {'index_version': 2, 'terms': {u.rsplit('/',1)[1]: t for u,t in terms.items()}, 'ontology': metadata, 'owl_sha256': digest(out/'EDAM.owl')}
    write(out/'edam-index.json', index)
    write(out/'manifest.json', {'created_at': now(), 'edam_url': owl_url, 'schema_url': schema_url, 'ontology': metadata,
                               'owl_sha256': digest(out/'EDAM.owl'), 'schema_sha256': digest(out/'biotoolsj.json'),
                               'index_sha256': digest(out/'edam-index.json')})
    return read(out/'manifest.json')


def verify(snapshot, raw=False):
    s = Path(snapshot); m = read(s/'manifest.json')
    for name,key in [('EDAM.owl','owl_sha256'),('biotoolsj.json','schema_sha256'),('edam-index.json','index_sha256')]:
        need(digest(s/name)==m[key], f'snapshot hash mismatch: {name}')
    idx = read(s/'edam-index.json')
    need(idx['owl_sha256']==m['owl_sha256'], 'index/OWL mismatch')
    if raw:
        terms, meta = load_ontology(s/'EDAM.owl', enriched=idx.get('index_version',1)>=2)
        need(meta==idx['ontology']==m['ontology'], 'ontology version mismatch')
        need({u.rsplit('/',1)[1]:t for u,t in terms.items()}==idx['terms'], 'index does not match original OWL')
    return idx, m


def ensure(snapshot, owl_url=None, schema_url=None):
    """Verify a snapshot, building manifest.json and edam-index.json in place
    when absent. Intended for a directory that already holds EDAM.owl and
    biotoolsj.json but was never frozen (e.g. a legacy resources layout);
    existing files are never overwritten."""
    s = Path(snapshot)
    if (s/'manifest.json').is_file():
        return verify(snapshot)
    need((s/'EDAM.owl').is_file() and (s/'biotoolsj.json').is_file(),
         f'{snapshot} has no manifest.json and no EDAM.owl/biotoolsj.json to build one from; '
         f'create a snapshot with edam_index.py freeze')
    terms, metadata = load_ontology(s/'EDAM.owl')
    schema = read(s/'biotoolsj.json')
    jsonschema.validators.validator_for(schema).check_schema(schema)
    need(schema.get('type') in ('array', 'object'), 'unsupported schema root')
    index = {'index_version': 2, 'terms': {u.rsplit('/',1)[1]: t for u,t in terms.items()}, 'ontology': metadata, 'owl_sha256': digest(s/'EDAM.owl')}
    write(s/'edam-index.json', index)
    write(s/'manifest.json', {'created_at': now(), 'edam_url': owl_url or str(s/'EDAM.owl'), 'schema_url': schema_url or str(s/'biotoolsj.json'),
                              'ontology': metadata, 'owl_sha256': digest(s/'EDAM.owl'), 'schema_sha256': digest(s/'biotoolsj.json'),
                              'index_sha256': digest(s/'edam-index.json'), 'note': 'manifest and index generated in place from pre-existing files'})
    print(f'created missing manifest.json and edam-index.json in {snapshot}')
    return verify(snapshot)


if __name__ == '__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--owl',required=True); p.add_argument('--schema',required=True); p.add_argument('--out',required=True)
    p.add_argument('--owl-url',required=True); p.add_argument('--schema-url',required=True)
    a=p.parse_args(); print(freeze(a.owl,a.schema,a.out,a.owl_url,a.schema_url))
