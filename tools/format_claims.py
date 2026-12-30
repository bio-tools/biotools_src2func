"""Find possible gaps and expand explicitly asserted encodings before mapping."""
import re
import subprocess

from common import need, unique

# These are navigation hints only. Keep the extraction stage independent of
# registry annotations and ontology IDs. Match common spellings in identifiers
# (read_csv, save_yaml_model) as well as prose and file names.
_ENCODING = re.compile(
    r'(?<![a-z0-9])(?:csv|tsv|yaml|yml|jsonl?|xml|sbml|mat|hdf5|h5ad|h5|mtx|'
    r'zarr|loom|xlsx?|parquet|arrow|fasta|fastq|bam|sam|cram|vcf|bcf|bed|gtf|'
    r'gff3?|paf|maf|clustal|phylip|newick|nexus|png|pdf|tiff?|jpe?g|svg|nifti|graphml|xgmml|gml|sif|biopax|mzml|mzxml|mgf|fa|fq|'
    r'comma[ -]separated values|tab[ -](?:separated values|delimited))(?![a-z0-9])', re.I)
_ALIASES = {'jpg':'jpeg','fa':'fasta','fq':'fastq','yml':'yaml', 'h5':'hdf5', 'tif':'tiff', 'comma separated values':'csv',
            'tab separated values':'tsv', 'tab delimited':'tsv'}


def encodings(text):
    text = re.sub(r'([a-z0-9])([A-Z])|([A-Z])([A-Z][a-z])',r'\1\3 \2\4',text)
    for match in _ENCODING.finditer(text):
        name=match.group().lower().replace('-', ' ')
        yield _ALIASES.get(name,name)


def collect_format_hints(inventory, excerpt):
    """Remember compact locations from source reads, including exported I/O symbols."""
    for number,line in excerpt['lines']:
        for name in encodings(line):
            if not re.search(r'(?i)read|load|write|save|export|import|format|extension|'
                             r'["\']\.?'+re.escape(name)+r'["\']',line):
                continue
            action=re.search(r'(?i)(read|load|write|save)[_.]?'+re.escape(name)+r'(?![a-z0-9])',line)
            side=('input' if action[1].lower() in ('read','load') else 'output') if action else ''
            inventory.setdefault((name,side),f"{excerpt['path']}:{number}")


def missing_formats(draft, inventory):
    """Suggest checks scoped to the most specific known data item and direction."""
    explicit=set()
    for c in draft['claims']:
        if c['role'].endswith('.format'):
            for name in encodings(c['description']):
                explicit.add((name,c['function'],c['role'].split('.')[0],c['io']))
    hints={}
    def suggest(text,origin,fid='',side='',io=''):
        for name in encodings(text):
            # Avoid repeating a more specific lead for a whole function or file.
            if any(name==n and (not fid or fid==f) and (not side or side==s)
                   and (not io or io==item) for n,f,s,item in explicit | hints.keys()):
                continue
            hints[name,fid,side,io]=' '.join(filter(None,[name,fid,side,io,origin]))
    evidence={e['id']:e['summary'] for e in draft['evidence']}
    for c in sorted(draft['claims'],key=lambda x:x['role']=='operation'):
        if c['role'].endswith('.format'):
            continue
        side=c['role'].split('.')[0]
        if side=='operation':
            action=re.match(r'(?i)(read|load|import|write|save|export)s?\b',c['description'])
            side=('input' if action[1].lower() in ('read','load','import') else 'output') if action else ''
        suggest(c['description'],c['id'],c['function'],side,c['io'])
        for eid in c['evidence'].split(';'):
            # One evidence range may describe both sides of a conversion.
            suggest(evidence.get(eid.strip(),''),eid,c['function'])
    for (name,side),location in inventory.items():
        suggest(name,location,side=side)
    for eid,summary in evidence.items():
        suggest(summary,eid)
    return list(hints.values())[:8]

# Keep qualified single formats intact. Recover simple lists from older model
# responses only when the text actually asserts alternative encodings.
_SEP = r'\s*(?:[,/|]\s*(?:(?:and|or)\s+)?|\b(?:and|or)\b)\s*'
_CODE = r'[A-Z][A-Z0-9+-]{1,14}'
_CODES = re.compile(rf'(?<![\w.]){_CODE}(?:(?:{_SEP}){_CODE})+(?![\w.-])')
_NEGATION = r'not|no|except|unsupported|exclude[ds]?|without|instead|unlike|never|rejects?|disabled|deprecated'
_UNSAFE = re.compile(rf'\b(?:{_NEGATION}|columns?|fields?|headers?|identifiers?)\b', re.I)
_SIMPLE = re.compile(r'\.?[\w][\w.+-]*')


def format_names(description):
    text = description.strip()
    # A slash inside a qualifier can describe read layout (SE/PE), not encodings.
    if re.fullmatch(rf'{_CODE}\s+\([^()]+\)',text):
        return [] if re.search(rf'\b(?:{_NEGATION})\b',text,re.I) else [text]
    if not re.search(_SEP,text) and ';' not in text:
        return [text]
    # Compact name lists can include lower-case and mixed-case names.
    simple = re.sub(r'\s+(?:(?:input|output)\s+)?formats?$', '', text, flags=re.I)
    parts = re.split(_SEP,simple.replace(';',','))
    if len(parts)>1 and all(_SIMPLE.fullmatch(x) for x in parts):
        return [] if _UNSAFE.search(text) else parts
    clauses = text.split(';')
    if _UNSAFE.search(clauses[0]):
        return [] if _CODES.search(text) else [text]
    # Allow a leading list with optional implementation/codec details, and
    # further explicit "NAME via reader" clauses. Ignore incidental mentions.
    match = _CODES.search(clauses[0])
    if not match:
        return [text]
    prefix=clauses[0][:match.start()]
    if prefix:
        # A later list may describe a different output than the first one.
        if re.search(rf'\b{_CODE}\b',prefix) or not re.search(
                r'\b(?:in|as|accepts?|supports?|reads?|writes?)\s+$',prefix,re.I):
            return []
    names = re.split(_SEP,match.group())
    tail=clauses[0][match.end():]
    if re.search(r'\)\s*,\s*\w',tail) and not re.search(r'\boptionally\b',tail,re.I):
        return []
    for clause in clauses[1:]:
        if _UNSAFE.search(clause):
            continue
        extra = re.fullmatch(rf'\s*({_CODE})\s+via\s+.+',clause)
        if not extra:
            return []
        names.append(extra[1])
    return names


def atomic_formats(claims, existing, limitations, max_claims=None):
    """Keep row IDs stable and share evidence only within one explicit assertion."""
    need(isinstance(claims,list) and all(isinstance(c,dict) and isinstance(c.get('id'),str)
                                        for c in claims), 'expected claim objects with string IDs')
    used = set(unique(claims, 'id')) | {c['id'] for c in existing}
    next_id = 1
    result = []
    remaining = None if max_claims is None else max(0, max_claims-len(claims))
    for row in claims:
        if row.get('role') not in ('input.format','output.format'):
            result.append(row)
            continue
        description = row.get('description')
        items = description if isinstance(description, list) else [description]
        need(items and all(isinstance(s, str) and s.strip() and not any(x in s for x in '\t\r\n')
                           for s in items), 'expected nonempty format names')
        names = {}
        for item in items:
            parts = format_names(item)
            if not parts:
                limitations.append(f"{row['id']} ambiguous format description omitted ({item[:150]})")
            for part in parts:
                names.setdefault(part.casefold(),part)
        for i,name in enumerate(names.values()):
            cid = row['id']
            if i:
                if remaining == 0:
                    limitations.append(f"{cid} additional encodings exceed the correction budget")
                    break
                if remaining is not None:
                    remaining -= 1
                while f'C{next_id:02d}' in used:
                    next_id += 1
                cid = f'C{next_id:02d}'
                used.add(cid)
            result.append(dict(row,id=cid,description=name))
    return result


def discover_formats(files, read_lines, limit=20):
    """Bounded navigation hints. Source reads still have to verify each claim."""
    leads = {}
    action = re.compile(r'(?i)reader|writer|import|export|read|write|load|save|parse|dump|format|extension|suffix|serialize')
    def record(text, location):
        marker = action.search(text)
        if not marker:
            return
        verb = marker.group().lower()
        side = ('input' if verb in ('reader','import','read','load','parse') else
                'output' if verb in ('writer','export','write','save','dump','serialize') else '')
        for name in encodings(text):
            leads.setdefault((name,side),location)

    ranked = []
    for f in files:
        if f['category'] in ('docs','tests'):
            continue
        path = f['path']
        filename = path.rsplit('/',1)[-1]
        if re.search(r'(?i)\.(?:png|jpe?g|svg|gif|ico|pdf|tiff?|woff2?|ttf|zip|jar|gz|class)$',filename):
            continue
        record(filename,path)
        ranked.append((0 if action.search(filename) else 1 if f['category']=='io'
                       else 2 if f['category']=='interface' else 3,len(path),path,f))
    remaining = 2_000_000
    for _,_,path,f in sorted(ranked)[:64]:
        if f['bytes'] > remaining:
            continue
        remaining -= f['bytes']
        try:
            content = read_lines(f)
        except (ValueError,OSError,subprocess.SubprocessError):
            continue
        for n,line in enumerate(content,1):
            if len(line)<=500 and not line.lstrip().startswith(('#','//','*','import ','from ')):
                record(line,f'{path}:{n}')
        if len(leads)>=limit:
            break
    return dict(list(leads.items())[:limit])
