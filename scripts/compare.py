#!/usr/bin/env python3
"""Generate a self-contained HTML report comparing one curation run against the
registry record: functions and EDAM terms side by side, atom-level diff
(retained/added/dropped) with evidence links, plus a browsable evidence table.

Usage:
    python scripts/compare.py results/TOOL_ID/run-NNN [--out PATH] [--open]

Works for both skill generations: v2 runs (biotools.json/candidate.json,
provenance.candidate.json) and v1 runs (biotools.json/functions.draft.json,
provenance.json). Standard library only; no network access needed.
"""
import argparse
import sys
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from compare_report import write_report

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('run', help='run directory, e.g. results/TOOL_ID/run-001')
    ap.add_argument('--out', help='output HTML path (default: <run>/comparison.html)')
    ap.add_argument('--open', action='store_true', help='open the report in a browser')
    args = ap.parse_args()

    try:
        out = write_report(args.run, args.out)
    except (OSError, ValueError) as error:
        ap.exit(1, f'{error}\n')
    print(f'wrote {out}')
    if args.open:
        webbrowser.open(out.resolve().as_uri())


if __name__ == '__main__':
    main()
