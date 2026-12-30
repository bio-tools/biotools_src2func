"""Batch driver for the biotools-skills v2 staged pipeline.

Reads exact bio.tools IDs (one per line, comments ignored) and for each one:
1. prepares a fresh run directory via prepare.new_run (registry fetch);
2. pins the verified upstream source via prepare.pin, choosing the sole
   registry-declared GitHub/GitLab/Bitbucket repository candidate when exactly
   one exists (pass --pin otherwise, or --skip-pin to curate later);
3. runs the staged extraction/mapping/review pipeline (tools/run.py Runner)
   through publication.

A tool is skipped with status 'skipped' when it already has a published v2 run
(biotools.json in any of its run directories) unless --force is given, so a
re-invocation of the same ID list resumes a partially completed batch. The
driver uses the sole registry-declared repository by default and resolves HEAD
to a commit. It never
overwrites results: each attempt creates a fresh run directory. Failures are
isolated per tool and recorded as blocked provenance plus a batch-summary line.

Serial by design; use tools/campaign.py over a manifest of already pinned runs
for the same staged pipeline without preparation and pinning.
"""
import argparse
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))

from common import append, env, load_env, now, read, write  # noqa: E402
from run_files import artifact
from prepare import new_run, pin  # noqa: E402
from review_gate import blocked  # noqa: E402
from run import DEFAULT_INPUT_BUDGET, Runner  # noqa: E402
from token_usage import summary  # noqa: E402

RESULTS = TOOLS.parent / 'results'


def read_ids(path):
    """Exact bio.tools IDs, one per line; blank lines and # comments ignored.

    A single ID passed directly (not an existing file) is treated as a one-line list.
    """
    p = Path(path)
    if not p.is_file():
        import re
        if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', path or ''):
            return [path]
        raise SystemExit(f'{path}: not a file, and not a valid bio.tools ID')
    ids = []
    for raw in p.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if line and not line.startswith('#'):
            ids.append(line)
    seen = set()
    for tool_id in ids:
        if tool_id in seen:
            raise SystemExit(f'duplicate ID in {path}: {tool_id}')
        seen.add(tool_id)
    return ids


def published_run(tool_id):
    """Most recent v2 run of this tool that published a biotools.json.

    A run directory only counts when it carries a v2 run.json; v1-era results
    (no run.json) do not block re-evaluation in a fresh run directory.
    """
    base = RESULTS / tool_id
    if not base.is_dir():
        return None
    for run in sorted(base.glob('run-*'), reverse=True):
        if artifact(run,'biotools.json').is_file() and artifact(run,'run.json').is_file():
            return run
    return None


def parse_pin(spec):
    """--pin REPO_URL::REVISION[::SCOPE] -> (repo, revision, scope)."""
    parts = spec.split('::')
    if len(parts) not in (2, 3) or not parts[0].startswith('https://') or not parts[1]:
        raise SystemExit('--pin expects REPO_URL::REVISION[::SCOPE]')
    return parts[0], parts[1], (parts[2] if len(parts) == 3 else '')


def auto_pin(run_dir):
    """Pin the sole registry-declared repository candidate, if unambiguous.

    Returns True when pinned, otherwise the candidate list (zero or several);
    the caller records it for manual pinning. Never guesses among candidates.
    """
    candidates = read(artifact(run_dir,'run.json'))['source_candidates']
    if len(candidates) != 1:
        return candidates
    pin(run_dir, candidates[0], 'HEAD',
        f'Sole registry-declared repository candidate: {candidates[0]}')
    return True


def curate_one(tool_id, args, api_key, summary_path):
    run_dir = new_run(tool_id)
    print(f'{tool_id}: prepared {run_dir}', flush=True)
    record = {'tool_id': tool_id, 'run': str(run_dir), 'at': now()}

    try:
        if args.pin:
            repo, revision, scope = parse_pin(args.pin)
            pin(run_dir, repo, revision, 'Source pinned manually via --pin', scope=scope)
        elif args.skip_pin:
            record.update(status='prepared', pin='manual',
                          candidates=read(artifact(run_dir,'run.json'))['source_candidates'])
            append(summary_path, record)
            print(f'{tool_id}: prepared (unpinned) {run_dir}; pin with '
                  f'tools/prepare.py pin, then tools/run.py --run {run_dir} '
                  f'--snapshot {args.snapshot}')
            return
        else:
            outcome = auto_pin(run_dir)
            if outcome is not True:
                record.update(status='prepared', pin='manual', candidates=outcome)
                append(summary_path, record)
                if outcome:
                    hint = (f'{len(outcome)} source candidates {outcome}; '
                            f'pin manually (tools/prepare.py pin --run {run_dir} ...)')
                else:
                    hint = ('no repository candidates; find the upstream via the '
                            'homepage/documentation links, a web search, or the '
                            'publication (see runbook "When the entry declares no '
                            'repository candidate"), then pin: '
                            f'tools/prepare.py pin --run {run_dir} ...')
                print(f'{tool_id}: {hint}; '
                      f'then tools/run.py --run {run_dir} --snapshot {args.snapshot}')
                return

        runner = Runner(run_dir, args.snapshot, args.base_url, api_key, args.model,
                        args.review_model, args.profile, args.input_budget,
                        args.reasoning_effort, mapping_model=getattr(args,"mapping_model",None),
                        embeddings=getattr(args,"embeddings",None))
        try:
            published = runner.run_all()
            outcome=read(artifact(run_dir,'provenance.json'))
            record.update(status=outcome['status'],published=published)
            if 'failure_kind' in outcome:
                record.update(failure_kind=outcome['failure_kind'],error=outcome['status_reason'])
        except Exception as e:  # noqa: BLE001 - keep the batch going
            if artifact(run_dir,'biotools.json').exists():
                record.update(status='failed', published=True, error=str(e)[:1000])
            else:
                blocked(run_dir, str(e))
                write(artifact(run_dir,'failure.json'),
                      {'status': 'failed', 'error': str(e)[:1000], 'at': now()})
                record.update(status='failed', failure_kind='blocked', published=False, error=str(e)[:1000])
    except Exception as e:  # noqa: BLE001 - preparation/pinning failures
        record.update(status='failed', error=str(e)[:1000])

    if artifact(run_dir,'usage.jsonl').exists():
        record['usage'] = summary(artifact(run_dir,'usage.jsonl'))
    # Keep the clone for anything that may still be resumed: the review stage reads
    # source evidence, so blocked runs with a built candidate need repo.git. Only a
    # published (fully finished) run can safely drop it.
    if record.get('published'):
        repo = artifact(run_dir,'repo.git')
        if repo.is_dir():
            import shutil
            shutil.rmtree(repo, ignore_errors=True)
    append(summary_path, record)
    state = 'published' if record.get('published') else 'no biotools.json'
    print(f'{tool_id}: {record.get("status", "failed")} ({state})', flush=True)


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('ids',
                    help='file with exact bio.tools IDs, one per line; or a single '
                         'bio.tools ID directly (detected: no newline, no .txt)')
    ap.add_argument('--snapshot', required=True,
                    help='frozen resource snapshot, e.g. resources/batch-01')
    ap.add_argument('--model', default=None,
                    help='extraction/mapping model ID (default: $BATCH_MODEL from .env)')
    ap.add_argument('--mapping-model', help='mapping stage model (default: BATCH_MAPPING_MODEL or --model)')
    ap.add_argument('--embeddings', help='local EDAM embedding directory, or off')
    ap.add_argument('--review-model', help='default: --model')
    ap.add_argument('--profile', choices=['core', 'extended', 'parameters'], default='core')
    ap.add_argument('--input-budget', type=int, default=DEFAULT_INPUT_BUDGET)
    ap.add_argument('--reasoning-effort', choices=['low', 'high'], default=None,
                    help='provider reasoning_effort (default: $BATCH_REASONING_EFFORT or model default)')
    ap.add_argument('--base-url', default=None,
                    help='OpenAI-compatible endpoint, e.g. https://host/v1 '
                         '(default: $BATCH_BASE_URL or $OPENAI_BASE_URL from .env)')
    ap.add_argument('--api-key', default=None,
                    help='default: $UCLOUD_INFERENCE_TOK or $OPENAI_API_KEY from '
                         '.env; pass empty string for proxies that reject an '
                         'Authorization header')
    ap.add_argument('--pin', metavar='REPO_URL::REVISION[::SCOPE]',
                    help='pin this repository for every ID instead of registry '
                         'candidates; verify identity yourself first')
    ap.add_argument('--alignment', choices=['matched', 'mismatch', 'unknown'],
                    help=argparse.SUPPRESS)
    ap.add_argument('--skip-pin', action='store_true',
                    help='only prepare run directories; curate later with tools/run.py')
    ap.add_argument('--force', action='store_true',
                    help='curate even if the tool already has a published run')
    args = ap.parse_args()
    load_env()
    if not args.base_url:
        args.base_url = env('BATCH_BASE_URL', 'OPENAI_BASE_URL')
    if not args.base_url:
        raise SystemExit('set --base-url or BATCH_BASE_URL (or OPENAI_BASE_URL) in .env')
    api_key = args.api_key if args.api_key is not None else env(
        'UCLOUD_INFERENCE_TOK', 'OPENAI_API_KEY', '')
    if not args.model:
        args.model = env('BATCH_MODEL')
    if not args.model:
        raise SystemExit('set --model or BATCH_MODEL in .env')
    if not args.mapping_model:
        args.mapping_model = env('BATCH_MAPPING_MODEL')
    if args.reasoning_effort is None:
        args.reasoning_effort = env('BATCH_REASONING_EFFORT')
    # Fail fast on an unusable snapshot before creating any run directories.
    from edam_index import ensure
    try:
        from edam_embeddings import configured
        _, manifest = ensure(args.snapshot)
        configured(args.snapshot, manifest, args.embeddings)
    except Exception as e:  # noqa: BLE001 - misconfiguration, not a tool failure
        raise SystemExit(
            f'snapshot {args.snapshot} failed verification: {e}\n'
            f'--snapshot is the frozen snapshot directory itself (the one '
            f'containing manifest.json, EDAM.owl, edam-index.json), not the '
            f'resources root. Try --snapshot {RESULTS.parent / "resources" / "batch-01"} '
            f'or another resources/batch-NN directory.')
    summary_path = RESULTS / 'batch-summary.jsonl'
    summary_path.parent.mkdir(parents=True, exist_ok=True)

    for tool_id in read_ids(args.ids):
        existing = published_run(tool_id)
        if existing and not args.force:
            print(f'{tool_id}: already published in {existing.name}, skipping '
                  f'(use --force to curate again)', flush=True)
            append(summary_path, {'tool_id': tool_id, 'status': 'skipped',
                                  'published_run': str(existing), 'at': now()})
            continue
        try:
            curate_one(tool_id, args, api_key, summary_path)
        except Exception as e:  # noqa: BLE001 - one tool must not stop the batch
            append(summary_path, {'tool_id': tool_id, 'status': 'failed',
                                  'error': str(e)[:1000], 'at': now()})
            print(f'{tool_id}: failed: {e}', flush=True)


if __name__ == '__main__':
    main()
