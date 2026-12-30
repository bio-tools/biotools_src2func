"""Index a pinned Git tree without checkout or executing repository code."""
import os
import re
import subprocess
from pathlib import Path
from common import need


def git(repo,*args,input_bytes=None):
    env={**os.environ,'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0','GIT_OPTIONAL_LOCKS':'0'}
    return subprocess.check_output(['git','-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false','-C',str(repo),*args],env=env,input=input_bytes,stderr=subprocess.PIPE,timeout=120)


EXT={'.py','.r','.rmd','.cpp','.cc','.c','.h','.hpp','.java','.kt','.rs','.go','.js','.ts','.jsx','.tsx','.jl','.rb','.pl','.sh','.nf','.wdl','.cwl','.smk','.scala','.cs','.m','.f','.f90','.ipynb','.md','.rst','.txt','.toml','.json','.yaml','.yml','.xml','.ini','.cfg'}
EXCLUDED={'vendor','node_modules','third_party','third-party','dist','build','.git','__pycache__','external','deps','site-packages'}


def classify(path):
    p=Path(path); low=path.lower(); name=p.name.lower()
    if any(part.lower() in EXCLUDED for part in p.parts): return None
    if name.startswith(('readme','usage','manual','tutorial')) or 'docs/' in low: return 'docs'
    if name in ('pyproject.toml','setup.py','setup.cfg','package.json','description','namespace','cargo.toml','pom.xml','makefile','cmakelists.txt','snakefile','nextflow.config') or re.search(r'(^|[/_.-])(cli|main|entrypoint|app|routes|server|workflow|command|commands|api)([/_.-]|$)',low): return 'interface'
    if re.search(r'(^|[/_.-])(test|tests|testing|examples)([/_.-]|$)',low): return 'tests'
    if re.search(r'(^|[/_.-])(io|input|output|parser|parse|reader|writer|format|formats|import|export|load|save|fasta|fastq|mzml)([/_.-]|$)',low): return 'io'
    if p.suffix.lower() in EXT or not p.suffix: return 'other'
    return None


def index(repo, revision, scope=''):
    raw=git(repo,'ls-tree','-r','-z','-l',revision)
    files=[]
    for record in raw.split(b'\0'):
        if not record: continue
        info,path=record.split(b'\t',1); mode,kind,oid,size=info.decode().split(); path=path.decode('utf-8','replace')
        if kind!='blob' or mode=='120000' or not size.isdigit() or int(size)>2_000_000: continue
        if scope and not path.startswith(scope.rstrip('/')+'/'): continue
        category=classify(path)
        if category: files.append({'path':path,'oid':oid,'bytes':int(size),'category':category})
    return files


def lines(repo, file):
    data=git(repo,'cat-file','blob',file['oid'])
    need(b'\0' not in data[:8192], 'binary file')
    return data.decode('utf-8','replace').splitlines()

def batch_lines(repo, files):
    """Read pinned blobs with one Git process. Caller bounds aggregate size."""
    import io
    ids=[f['oid'] for f in files]
    need(all(re.fullmatch(r'[0-9a-f]{40,64}',oid) for oid in ids),'invalid Git object ID')
    output=git(repo,'cat-file','--batch',input_bytes=('\n'.join(ids)+'\n').encode())
    stream=io.BytesIO(output)
    for f in files:
        header=stream.readline().split()
        need(header==[f['oid'].encode(),b'blob',str(f['bytes']).encode()],'unexpected Git blob')
        data=stream.read(f['bytes'])
        need(stream.read(1)==b'\n','truncated Git blob')
        if b'\0' not in data[:8192]:
            yield f,data.decode('utf-8','replace').splitlines()
