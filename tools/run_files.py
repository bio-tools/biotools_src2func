"""Resolve run artifacts for organized and legacy run directories."""
from pathlib import Path


DRAFTS = {'candidate.json', 'provenance.candidate.json', 'candidates.json', 'extraction.json',
          'consolidation.json'}
AUDIT = {'scientific-context.json', 'entry.json', 'run.json', 'source.json', 'source-index.json', 'code-index.json', 'repo.git',
         'review.json', 'validation.json', 'failure.json', 'usage.jsonl', 'review-correction', 'registry-refinement'}
FIXED_INPUTS = ('entry.json', 'run.json', 'source.json', 'source-index.json', 'extraction.json')


def init_layout(run):
    for folder in ('drafts', 'audit'):
        (Path(run)/folder).mkdir()


def artifact(run, name):
    run = Path(run)
    if (run/'audit').is_dir():
        if name in DRAFTS or name.endswith('.tsv'):
            return run/'drafts'/name
        if name in AUDIT or name.startswith('inspection-'):
            return run/'audit'/name
    return run/name


def validation_inputs(run):
    drafts = artifact(run, 'claims.tsv').parent
    tables = [path for path in drafts.glob('*.tsv') if path.is_file()]
    consolidation = artifact(run, 'consolidation.json')
    if consolidation.is_file():
        tables.append(consolidation)
    return sorted(tables + [artifact(run,name) for name in FIXED_INPUTS], key=lambda path:path.name)
