"""Language-specific navigation within pinned source. Hits never establish support."""
from pathlib import Path
import re
import subprocess

from common import need
from format_claims import encodings

SUFFIXES = {
    'python': ('.py',), 'r': ('.r',), 'java': ('.java',),
    'cpp': ('.c', '.h', '.cpp', '.cc', '.cxx', '.hpp', '.hh'),
}
ACTIONS = ('readers', 'writers', 'formats')
MAX_FILES = 128
MAX_BYTES = 4_000_000

# Rules are fixed by the skill. Model-supplied query and path are literal filters.
# Keep generic streams below domain APIs and named handlers in the ranking.
RULES = {
    'python': {
        'readers': r'\b(?:(?:SeqIO|AlignIO)\.(?:read|parse|index)|read_\w+|load_\w+|imread|Image\.open|(?:json|yaml|pickle|np)\.load|from_(?:csv|file|xml)|parse_\w+)\s*\(',
        'writers': r'\b(?:(?:SeqIO|AlignIO)\.write|write_\w+|save_\w+|savefig|imwrite|(?:json|yaml|pickle)\.dump|np\.savez?|to_(?:csv|excel|parquet|json|hdf|xml|file))\s*\(',
        'formats': r'\.(?:endswith|suffix|splitext)\b|\b(?:choices|filetypes|extensions|formats)\s*=',
    },
    'r': {
        'readers': r'\b(?:read[._]?\w*|fread|scan|load|import|scanBam|scanVcf|loadHDF5SummarizedExperiment)\s*\(',
        'writers': r'\b(?:write[._]?\w*|fwrite|saveRDS|save|export|ggsave|png|pdf|svg|jpeg|tiff)\s*\(',
        'formats': r'\b(?:file_ext|match\.arg|switch|endsWith)\s*\(',
    },
    'java': {
        'readers': r'\b(?:\w*(?:Reader|Parser|Importer|InputStream)\w*|Import\w*Task|read\w*File)\b',
        'writers': r'\b(?:\w*(?:Writer|Exporter|OutputStream)\w*|Export\w*Task|write\w*File)\b',
        'formats': r'\b(?:\w*FileFilter\w*|getExtensions?|getFileTypes?|endsWith|setExtensions?)\b',
    },
    'cpp': {
        'readers': r'\b(?:(?:sam|bcf|hts|bam|vcf|bgzf|kseq)_read\w*|gzread|fread|ifstream|(?:read_\w+|parse_\w+|openInputFile|(?:read|load)(?:Sequence|Fasta|Fastq|File|Record))(?=\s*\())\b',
        'writers': r'\b(?:(?:sam|bcf|hts|bam|vcf|bgzf)_write\w*|gzwrite|fwrite|ofstream|fprintf|(?:write_\w+|openOutputFile|write(?:Sequence|Fasta|Fastq|File|Record))(?=\s*\())\b',
        'formats': r'\b(?:hts_detect_format\w*|hts_get_format|extension|ends_with|getopt\w*)\s*\(',
    },
}
PATTERNS = {lang: {action: re.compile(rule, 0 if lang=='java' else re.I)
                   for action,rule in rules.items()} for lang,rules in RULES.items()}
OPEN = re.compile(r"""\b(?:open|fopen|gzopen|(?:hts|sam|bcf)_open|pysam\.(?:AlignmentFile|VariantFile))\s*\([^,()]+,\s*(?:mode\s*=\s*)?["']([rwax])""")
DISPATCH = re.compile(r'(?i)\b(?:file_?format|format|extensions?|suffix|file_?type|mime_?type)\b')
HANDLER = re.compile(r'(?i)read|writ|import|export|load|save|pars|format|file|[/_]io[/_.]')


def scan_handlers(text, lang):
    """Run all three handler searches in one pass over an implementation file."""
    results={a:[] for a in ACTIONS}
    patterns = PATTERNS[lang]
    for number, line in enumerate(text, 1):
        line = line.strip()
        if not line or len(line)>1200 or line.startswith(('#','//','/*','*','import ','from ','package ')):
            continue
        found = {key:regex.search(line) for key,regex in patterns.items()}
        if lang=='python' and not found['readers']:
            found['readers'] = re.search(r'(?<![.\w])open\s*\([^,()]+\)',line)
        if lang in ('python','cpp'):
            for mode in OPEN.finditer(line):
                found['readers' if mode[1]=='r' else 'writers'] = mode
        dispatch=found['formats'] or DISPATCH.search(line)
        if not (dispatch or found['readers'] or found['writers']):
            continue
        formats = list(dict.fromkeys(encodings(line)))[:6]
        for action,hit in found.items():
            if action=='formats':
                hit=dispatch or (formats and (found['readers'] or found['writers']))
            if not hit:
                continue
            start = max(0,hit.start()-36)
            score = 4*bool(formats) + 2*bool(found[action]) + int('(' in line)
            if lang=='java' and 'new ' in line and 'Factory' not in line:
                score += 1
            if lang=='cpp' and hit[0].lower() in ('fprintf','fwrite','fread'):
                score -= 2
            results[action].append((score,number,line[start:start+140],formats))
    return results


def search_io(files, read_lines, action, language='auto', query='', path='', limit=6, *, cache=None):
    need(action in ACTIONS and language in ('auto',*SUFFIXES),'invalid I/O action or language')
    need(isinstance(query,str) and len(query)<=80 and isinstance(path,str) and len(path)<=160,
         'provide a short literal query or path')
    need(type(limit) is int and 1<=limit<=12,'limit must be 1..12')
    query, path = query.strip().casefold(), path.casefold()
    suffixes = {ext:lang for lang,extensions in SUFFIXES.items()
                if language in ('auto',lang) for ext in extensions}
    ranked = []
    for f in files:
        name = f['path'].casefold()
        lang = suffixes.get(Path(name).suffix)
        if not lang or path not in name or f['category'] in ('docs','tests'):
            continue
        stem = Path(name).stem
        dedicated = stem in ('io','input','output','readwrite')
        priority = (bool(query and query in name), dedicated or bool(HANDLER.search(stem)),
                    dedicated or bool(HANDLER.search(name)),
                    f['category'] in ('io','interface'),-len(name))
        ranked.append((priority,f,lang))
    ranked.sort(key=lambda item:item[0], reverse=True)
    remaining, examined, hits = MAX_BYTES, 0, []
    for _,f,lang in ranked[:MAX_FILES]:
        if f['bytes']>remaining:
            continue
        remaining -= f['bytes']
        try:
            handlers = cache.get(f['path']) if cache is not None else None
            if handlers is None:
                handlers = scan_handlers(read_lines(f),lang)
                if cache is not None and len(cache)<MAX_FILES:
                    cache[f['path']]=handlers
        except (ValueError,OSError,subprocess.SubprocessError):
            continue
        examined += 1
        best = {}
        for score,n,snippet,formats in handlers[action]:
            if query and query not in snippet.casefold() and query not in formats and query not in f['path'].casefold():
                continue
            key = tuple(formats)
            if key not in best or best[key][0]<score:
                best[key] = (score,dict(path=f['path'],line=n,match=snippet,formats=formats))
        hits.extend(best.values())
    hits.sort(key=lambda pair:pair[0],reverse=True)
    # Prefer different encodings before repeated calls for the same one.
    seen, first, rest = set(), [], []
    for pair in hits:
        formats = set(pair[1]['formats'])
        (first if formats-seen else rest).append(pair)
        seen.update(formats)
    hits = first + rest
    return dict(hits=[hit for _,hit in hits[:limit]],files_examined=examined,
                truncated=examined<len(ranked) or len(hits)>limit)
