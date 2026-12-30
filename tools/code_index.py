"""Small, derived Tree-sitter repository map. Edges are syntactic name matches."""
from pathlib import Path
import re
import subprocess

from common import digest, need, read, write
from run_files import artifact

ACTIONS = ('entrypoints', 'definitions', 'callers', 'callees', 'read_function')
VERSION = 2
SUFFIX = {'.py':'python', '.r':'r', '.java':'java', '.c':'c', '.h':'c',
          '.cpp':'cpp', '.cc':'cpp', '.hpp':'cpp', '.hh':'cpp', '.cxx':'cpp'}
MAX_FILES = 1500
MAX_BYTES = 12_000_000
QUERIES = {
    'python':'(function_definition) @def (class_definition) @class (call) @call',
    'r':'(function_definition) @def (call) @call',
    'java':'(method_declaration) @def (constructor_declaration) @def (class_declaration) @class (method_invocation) @call (object_creation_expression) @call',
    'c':'(function_definition) @def (call_expression) @call',
    'cpp':'(function_definition) @def (class_specifier) @class (call_expression) @call',
}


def language(path):
    suffix = Path(path).suffix
    return 'cpp' if suffix in ('.C','.H') else SUFFIX.get(suffix.lower())


def parser_for(lang):
    from tree_sitter import Query, QueryCursor
    from tree_sitter_language_pack import get_parser
    parser = get_parser(lang)
    return parser, QueryCursor(Query(parser.language, QUERIES[lang]))


def identifier(node):
    """Keep terminal names for qualified calls, without resolving dynamic dispatch."""
    while node is not None:
        if node.type in ('identifier','field_identifier','type_identifier','operator_name'):
            return node.text.decode('utf-8','replace')[:120]
        child=node.child_by_field_name
        node=child('declarator') or child('name') or child('attribute') or child('field') or child('rhs')


def parse_file(parser_pair, lang, text):
    parser, cursor = parser_pair
    tree = parser.parse('\n'.join(text).encode('utf-8'))
    nodes = cursor.captures(tree.root_node)
    scopes = {}
    for kind in ('def','class'):
        for node in nodes.get(kind,()):
            start = node
            if lang=='r':
                assign=node.parent
                if assign.type!='binary_operator' or assign.child_by_field_name('rhs')!=node:
                    continue
                start=assign
                name=identifier(assign.child_by_field_name('lhs'))
            else:
                name=identifier(node.child_by_field_name('name') or node.child_by_field_name('declarator'))
            if not name or not node.child_by_field_name('body'):
                continue
            header=node.child_by_field_name('body').start_point.row
            signature=' '.join(s.strip() for s in text[start.start_point.row:min(header+1,start.start_point.row+4)])
            scopes[node.id]=dict(name=name,kind=kind,line=start.start_point.row+1,
                                 end=node.end_point.row+1,symbol=signature[:150],
                                 calls={})
    for call in sorted(nodes.get('call',()),key=lambda n:n.start_byte):
        field=call.child_by_field_name
        name=identifier(field('function') or field('name') or field('type'))
        if not name:
            continue
        owner=call.parent
        while owner and owner.id not in scopes:
            owner=owner.parent
        if owner and scopes[owner.id]['kind']=='def':
            scopes[owner.id]['calls'].setdefault(name,call.start_point.row+1)
    return sorted(scopes.values(),key=lambda x:x['line'])


def load_index(run, meta, files, read_lines, prefetch=None):
    """Build on demand. A cache miss or unavailable grammar never blocks text search."""
    key=[VERSION,meta['revision'],digest(artifact(run,'source-index.json'))]
    path=artifact(run,'code-index.json')
    if path.exists():
        try:
            cached=read(path)
            if isinstance(cached,dict) and cached.get('key')==key:
                return cached
        except (ValueError,OSError):
            pass
    ranked=[f for f in files if language(f['path']) and f['category']!='docs']
    ranked.sort(key=lambda f:(f['category']=='tests',f['category']!='interface',len(f['path'])))
    parsers={}
    parsed={}
    failed=False
    remaining=MAX_BYTES
    selected=[]
    for f in ranked[:MAX_FILES]:
        if f['bytes']>remaining:
            continue
        lang=language(f['path'])
        if lang not in parsers:
            try:
                parsers[lang]=parser_for(lang)
            except (ImportError,OSError,ValueError,RuntimeError,LookupError):
                parsers[lang]=None
        if parsers[lang] is None:
            continue
        remaining-=f['bytes']
        selected.append(f)
    if prefetch:
        prefetch(selected)
    for f in selected:
        lang=language(f['path'])
        try:
            parsed[f['path']]=parse_file(parsers[lang],lang,read_lines(f))
        except (ValueError,OSError,subprocess.SubprocessError):
            failed=True
    index=dict(key=key,files=parsed,eligible=len(ranked),
               unavailable=[k for k,v in parsers.items() if v is None])
    if not index['unavailable'] and not failed:
        write(path,index)
    return index


def lookup(index, action, query='', path='', limit=6):
    need(action in ACTIONS,'unknown code index action')
    need(isinstance(query,str) and len(query)<=120 and isinstance(path,str) and len(path)<=250,
         'provide a short symbol name and path')
    need(type(limit) is int and 1<=limit<=12,'limit must be 1..12')
    query=query.strip()
    need(query or action=='entrypoints','provide a symbol name as query')
    hits=[]
    for file,items in index['files'].items():
        if path in index['files'] and file!=path:
            continue
        if path and path not in file:
            continue
        for item in items:
            name=item['name']
            calls=item['calls']
            if action=='callers':
                if query not in calls:
                    continue
                hits.append((1,dict(path=file,name=name,line=calls[query],definition=item['line'])))
                continue
            if action=='callees':
                if name==query:
                    hits.extend((1,dict(path=file,name=target,line=line,definition=item['line']))
                                for target,line in calls.items())
                continue
            if action=='read_function':
                if name!=query or item['kind']!='def':
                    continue
            elif query.casefold() not in name.casefold():
                continue
            score=int(name==query)*10 + int(name.casefold().startswith(query.casefold()))
            if action=='entrypoints':
                if item['kind']!='def' or name.startswith('_'):
                    continue
                # Priority hints only. These heuristics do not prove public visibility.
                score+=10*(name.lower() in ('main','cli','run'))+3*bool(re.search(
                    r'(^|/)(main|cli|commands?|api)([./_]|$)',file,re.I))
                score+=min(3,len(calls)//4)
                score-=10*bool(re.search(r'(^|/)tests?/',file,re.I))
            hits.append((score,dict(path=file,**{k:v for k,v in item.items() if k!='calls'})))
    hits.sort(key=lambda x:-x[0])
    return dict(hits=[row for _,row in hits[:limit]],total=len(hits),
                partial_index=len(index['files'])<index['eligible'],
                truncated=len(hits)>limit,files_indexed=len(index['files']),
                eligible=index['eligible'],unavailable=index['unavailable'])
