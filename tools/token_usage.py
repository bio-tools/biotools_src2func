"""Log actual endpoint usage (when available) and summarize stage-level consumption."""
import argparse,json
from collections import defaultdict
from pathlib import Path
from common import append,now


def log(path,stage,model,usage,call,source_bytes=0):
    usage=usage or {};detail=usage.get('completion_tokens_details') or {};prompt=usage.get('prompt_tokens_details') or {}
    append(path,{'timestamp':now(),'stage':stage,'model':model,'call':call,'input_tokens':usage.get('prompt_tokens'),'output_tokens':usage.get('completion_tokens'),'reasoning_tokens':detail.get('reasoning_tokens'),'cached_input_tokens':prompt.get('cached_tokens',usage.get('prompt_cache_hit_tokens')),'source_bytes':source_bytes,'raw_usage':usage})


def summary(path):
    groups=defaultdict(list)
    for line in Path(path).read_text().splitlines():
        r=json.loads(line);groups[(r['stage'],r['model'])].append(r)
    out=[]
    for (stage,model),rows in groups.items():
        r={'stage':stage,'model':model,'calls':len(rows)}
        for k in ('input_tokens','output_tokens','reasoning_tokens','cached_input_tokens','source_bytes'):
            v=[x[k] for x in rows if isinstance(x.get(k),int)];r[k]=(max(v) if k=='source_bytes' else sum(v)) if v else None;r[k+'_observed_calls']=len(v)
        out.append(r)
    return out

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('file');a=p.parse_args();print(json.dumps(summary(a.file),indent=2))
