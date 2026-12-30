"""Create a fresh run, retrieve registry metadata and pin a verified source repository."""
import argparse
import json
import os
import re
import subprocess
import urllib.request
from urllib.parse import urlparse, quote
from pathlib import Path
from common import ROOT, now, read, write, need
from run_files import artifact, init_layout
from source_index import git,index

GITLAB_HOSTS = {'gitlab.com', 'gite.lirmm.fr'}
REPOSITORY_HOSTS = {'github.com', 'bitbucket.org'} | GITLAB_HOSTS


def fetch_entry(tool):
    url='https://bio.tools/api/tool/'+quote(tool,safe='')+'/?format=json'
    req=urllib.request.Request(url,headers={'Accept':'application/json','User-Agent':'biotools-skills/2.0'})
    with urllib.request.urlopen(req,timeout=45) as f:
        data=f.read(4_000_001)
    need(len(data)<=4_000_000,'registry response too large');return json.loads(data),url


def candidates(entry):
    # Traverse only registered link-like fields, not free-text descriptions.
    links=[]
    def walk(v):
        if isinstance(v,dict):
            for k,x in v.items():
                if k in ('url','homepage','link','download','documentation','repository'): walk(x)
        elif isinstance(v,list):
            for x in v: walk(x)
        elif isinstance(v,str): links.append(v)
    walk(entry)
    result=[]
    for link in links:
        p=urlparse(link);parts=p.path.strip('/').split('/')
        if p.scheme not in ('http','https') or p.hostname not in REPOSITORY_HOSTS or len(parts)<2:continue
        if p.hostname in GITLAB_HOSTS:
            path=p.path.split('/-/')[0].strip('/')
        else: path='/'.join(parts[:2])
        url='https://'+p.hostname+'/'+path.removesuffix('.git')
        if url not in result:result.append(url)
    return result


def new_run(tool,entry_path=None,root=ROOT):
    need(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*',tool) is not None,'provide exact bio.tools ID')
    if entry_path: entry=read(entry_path);url=Path(entry_path).resolve().as_uri()
    else: entry,url=fetch_entry(tool)
    need(entry.get('biotoolsID','').casefold()==tool.casefold(),'entry ID mismatch')
    # Canonical registry casing, so differently-cased requests reuse one directory tree.
    base=Path(root)/'results'/entry['biotoolsID'];base.mkdir(parents=True,exist_ok=True)
    for i in range(1,100000):
        run=base/f'run-{i:03d}'
        try:run.mkdir();break
        except FileExistsError:continue
    else:raise ValueError('run IDs exhausted')
    init_layout(run)
    write(artifact(run,'entry.json'),entry)
    write(artifact(run,'run.json'),{'id':f'{tool}/{run.name}','started_at':now(),'tool':{'biotoolsID':entry['biotoolsID'],'entry_url':url,'retrieved_at':now(),'registered_version':entry.get('version',[])},'source_candidates':candidates(entry)})
    return run


def pin(run, repo, revision, rationale, alignment=None, scope='', local=None):
    """Pin upstream source. The alignment argument is retained for older callers."""
    run=Path(run).resolve();meta=read(artifact(run,'run.json'));need(not artifact(run,'source.json').exists(),'source already pinned; use a new run')
    url=urlparse(repo)
    need(url.scheme=='https' and url.hostname in REPOSITORY_HOSTS and not url.username and not url.password and not url.port and not url.query and not url.fragment and re.fullmatch(r'/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+/?',url.path) and all(x not in ('.','..') for x in url.path.strip('/').split('/')), 'use a public HTTPS repository URL')
    need(bool(rationale.strip()),'identity rationale required')
    need(not scope.startswith('/') and '..' not in Path(scope).parts,'invalid scope')
    if local: directory=Path(local).resolve()
    else:
        directory=artifact(run,'repo.git')
        env={**os.environ,'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0'}
        subprocess.run(['git','-c','protocol.file.allow=never','-c','protocol.ext.allow=never','-c','core.hooksPath=/dev/null','clone','--bare','--no-tags','--',repo,str(directory)],env=env,check=True,timeout=240,capture_output=True)
    need(not revision.startswith('-'),'invalid revision')
    # Explicit release tags can be fetched on the trusted remote if needed.
    try: commit=git(directory,'rev-parse','--verify',revision+'^{commit}').decode().strip()
    except subprocess.CalledProcessError:
        if local: raise
        git(directory,'fetch','--no-tags','origin',revision);commit=git(directory,'rev-parse','--verify','FETCH_HEAD^{commit}').decode().strip()
    files=index(directory,commit,scope);need(bool(files),'no indexed files in selected scope')
    write(artifact(run,'source-index.json'),files)
    write(artifact(run,'source.json'),{'url':repo.rstrip('/').removesuffix('.git'),'revision':commit,'requested_revision':revision,'revision_type':'git_commit','identity_rationale':rationale,'scope':scope or '.', 'repo_path':str(directory),'candidates':meta['source_candidates'],'local_snapshot':bool(local)})
    return len(files)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest='cmd',required=True)
    a=s.add_parser('entry');a.add_argument('id');a.add_argument('--entry')
    a=s.add_parser('pin');a.add_argument('--run',required=True);a.add_argument('--repo',required=True);a.add_argument('--revision',required=True);a.add_argument('--identity-rationale',required=True);a.add_argument('--alignment',choices=['matched','mismatch','unknown'],help=argparse.SUPPRESS);a.add_argument('--scope',default='');a.add_argument('--local')
    a=p.parse_args()
    if a.cmd=='entry':
        r=new_run(a.id,a.entry);print(json.dumps({'run':str(r),'candidates':read(r/'run.json')['source_candidates']},indent=2))
    else:print(json.dumps({'indexed_files':pin(a.run,a.repo,a.revision,a.identity_rationale,a.alignment,a.scope,a.local)}))
