"""Bounded background for navigation and terminology. Never enter evidence ledgers."""
import hashlib
import http.client
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from common import env, need, read
from run_files import artifact
from source_index import lines


def identifiers(pub):
    fields = {}
    for key, pattern in [('pmid', r'[1-9]\d{0,8}'), ('pmcid', r'PMC\d+'),
                         ('doi', r'10\.\d{4,9}/[a-z0-9._;()/:+-]+')]:
        value = str(pub.get(key) or '').strip()
        if len(value) <= 200 and re.fullmatch(pattern, value, re.I):
            fields[key] = value
    return fields


def lookup(ids):
    clauses = {'pmid': '(SRC:MED AND EXT_ID:"{}")', 'pmcid': 'PMCID:"{}"', 'doi': 'DOI:"{}"'}
    query = ' OR '.join(clauses[k].format(v) for k, v in ids.items())
    args = urlencode(dict(query=query, resultType='core', format='json', pageSize=3))
    with urlopen('https://www.ebi.ac.uk/europepmc/webservices/rest/search?' + args, timeout=8) as response:
        data = json.loads(response.read(1_000_000))
    for hit in data['resultList']['result']:
        if any(str(hit.get(k, '')).casefold() == v.casefold() for k,v in ids.items()):
            if hit.get('abstractText'):
                return hit['abstractText'], hit.get('title', '')
    return '', ''


def collect(run, entry, source):
    docs, notes = [], []
    def add(key, origin, text, **metadata):
        docs.append(dict(id=key, origin=origin, text=text,
                         sha256=hashlib.sha256(text.encode()).hexdigest(), **metadata))

    description = entry.get('description')
    if isinstance(description, str) and description.strip():
        add('D', 'bio.tools description', description[:1800])
    files = read(artifact(run, 'source-index.json'))
    choices = [f for f in files if re.fullmatch(r'readme(?:\.(?:md|rst|txt|markdown))?',
                                                Path(f['path']).name, re.I)]
    if choices:
        f = min(choices, key=lambda x: (x['path'].count('/'), len(x['path']), x['path']))
        try:
            text = '\n'.join(lines(source['repo_path'], f))[:9500]
            if text.strip():
                add('R', 'README', text, path=f['path'], revision=source['revision'])
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            notes.append('README unavailable: '+type(e).__name__)

    pubs = [p for p in entry.get('publication') or [] if isinstance(p, dict)]
    pubs.sort(key=lambda p: 'Primary' not in (p.get('type') or []))
    seen = set()
    remaining = 7600
    count = 0
    for pub in pubs:
        types = pub.get('type') or []
        if 'Benchmarking study' in types and 'Primary' not in types:
            continue
        ids = identifiers(pub)
        meta = pub.get('metadata') or {}
        if not isinstance(meta, dict):
            meta = {}
        if (not ids and not meta.get('abstract')) or seen.intersection(ids.items()):
            continue
        if count == 3 or remaining < 300:
            break
        seen.update(ids.items())
        count += 1
        text, title = meta.get('abstract'), meta.get('title')
        origin = 'bio.tools abstract'
        if ids and not text and env('SCIENTIFIC_CONTEXT', default='auto') != 'local':
            origin = 'Europe PMC'
            try:
                text, title = lookup(ids)
            except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as e:
                notes.append('Europe PMC lookup failed: '+type(e).__name__)
        if not isinstance(text, str) or not text.strip():
            notes.append('No abstract for '+str(ids))
            continue
        text = text[:min(3200, remaining)]
        remaining -= len(text)
        add(f'P{count}', origin, text, identifiers=ids, title=str(title or '')[:220])
    return docs, notes


def validate_goals(goals, docs):
    allowed = {d['id'] for d in docs}
    need(isinstance(goals, list) and len(goals)<=8, 'expected up to eight goals')
    for item in goals:
        need(isinstance(item, dict) and set(item)=={'goal','inputs','outputs','queries','sources'},
             'each goal needs goal, inputs, outputs, queries and sources')
        for field in ('goal','inputs','outputs'):
            need(isinstance(item[field], str) and len(item[field])<=160, 'short text required')
        need(item['goal'].strip(), 'empty goal')
        for field in ('queries','sources'):
            need(isinstance(item[field],list) and 1<=len(item[field])<=5 and
                 all(isinstance(s,str) and 0<len(s)<=60 for s in item[field]), 'expected short string lists')
        need(set(item['sources'])<=allowed, 'unknown context source')
    return goals


def matched_goal(goals, mode, description):
    """Only specialize retrieval when two substantive words agree."""
    def words(text):
        return set(re.findall(r'[a-z0-9]{3,}', text.casefold())) - {
            'for','the','and','with','from','into','data','file','files','input','output',
            'using','analysis','reads','write','read','results','format','table'}
    query = words(mode+' '+description)
    best, overlap = None, 1
    for goal in goals:
        terms = words(' '.join([goal['goal'], goal['inputs'], goal['outputs'], *goal['queries']]))
        n = len(terms & query)
        if n>overlap:
            best, overlap = goal, n
    return best
