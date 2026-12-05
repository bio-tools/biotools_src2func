"""Rebuild and validate the proposal against the original OWL and schema."""
import argparse,json
from pathlib import Path
from build import build
from common import now,write

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run',required=True);p.add_argument('--snapshot',required=True);a=p.parse_args()
    try: print(json.dumps(build(a.run,a.snapshot)))
    except Exception as e:
        write(Path(a.run)/'validation.json',{'status':'fail','error':str(e),'checked_at':now()});raise SystemExit(str(e))
