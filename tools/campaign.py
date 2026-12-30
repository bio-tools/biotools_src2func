"""Sequential batch processing of already prepared runs against one frozen snapshot.

Takes prepared run directory paths as positional arguments; results are
appended to a JSONL log."""
import argparse
import json
import os
from pathlib import Path
from common import append,env,load_env,now,need,read,write
from run_files import artifact
from run import Runner,DEFAULT_INPUT_BUDGET
from token_usage import summary
from review_gate import blocked


def campaign(runs,snapshot,base,key,model,review_model,profile,budget,out,reasoning_effort=None,mapping_model=None,embeddings=None):
    jobs=[str(x) for x in runs];need(all(j.strip() for j in jobs),'empty run path');need(len(jobs)==len(set(jobs)),'duplicate run directory');out=Path(out);need(not out.exists(),'use a new campaign log');out.parent.mkdir(parents=True,exist_ok=True)
    results=[]
    for path in jobs:
        run=Path(path);record={'run':str(run),'at':now(),'model':model,'review_model':review_model,'profile':profile}
        try:
            runner=Runner(run,snapshot,base,key,model,review_model,profile,budget,reasoning_effort,mapping_model=mapping_model,embeddings=embeddings)
            ok=runner.run_all();record['status']=read(artifact(run,'provenance.json'))['status'];record['published']=ok
        except Exception as e:
            record.update(status='failed',published=False,error=str(e)[:1000])
            if run.is_dir() and not artifact(run,'biotools.json').exists():
                write(artifact(run,'failure.json'),{'status':'failed','error':record['error'],'at':now()})
                if not artifact(run,'provenance.json').exists() and artifact(run,'run.json').exists():blocked(run,record['error'])
        if artifact(run,'usage.jsonl').exists():record['usage']=summary(artifact(run,'usage.jsonl'))
        append(out,record);results.append(record);print(json.dumps({'run':path,'status':record['status']}),flush=True)
    return results

if __name__=='__main__':
    load_env();p=argparse.ArgumentParser(description=__doc__);p.add_argument('runs',nargs='+',help='prepared run directory paths');p.add_argument('--snapshot',required=True);p.add_argument('--model',required=True);p.add_argument('--review-model');p.add_argument('--mapping-model',default=env('BATCH_MAPPING_MODEL'));p.add_argument('--embeddings');p.add_argument('--profile',choices=['core','extended','parameters'],default='core');p.add_argument('--input-budget',type=int,default=DEFAULT_INPUT_BUDGET);p.add_argument('--reasoning-effort',choices=['low','high'],default=env('BATCH_REASONING_EFFORT'));p.add_argument('--base-url',default=env('BATCH_BASE_URL','OPENAI_BASE_URL'));p.add_argument('--out',required=True);a=p.parse_args();need(a.base_url,'set BATCH_BASE_URL (or OPENAI_BASE_URL) in .env, or pass --base-url');need(a.input_budget>0,'positive budget required');results=campaign(a.runs,a.snapshot,a.base_url,env('UCLOUD_INFERENCE_TOK','OPENAI_API_KEY',''),a.model,a.review_model or a.model,a.profile,a.input_budget,a.out,a.reasoning_effort,a.mapping_model,a.embeddings);raise SystemExit(0 if all(r['published'] for r in results) else 2)
