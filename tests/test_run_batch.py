"""Tests for the v2 batch driver (scripts/run_batch.py)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'scripts'))

import run_batch  # noqa: E402
from common import read, write  # noqa: E402
from run_files import artifact
from prepare import new_run, pin  # noqa: E402


class BatchDriver(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        # Redirect results/ into the temporary root.
        run_batch.RESULTS = self.root / 'results'

        self.repo = self.root / 'repo'
        self.repo.mkdir()
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True)
        (self.repo / 'cli.py').write_text('def parse_fasta(path):\n    return read_sequences(path)\n')
        subprocess.run(['git', '-C', str(self.repo), 'add', 'cli.py'], check=True)
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=Test',
                        '-c', 'user.email=test@example.org', 'commit', '-qm', 'fixture'],
                       check=True)
        self.entry = self.root / 'entry.json'
        self.entry.write_text('{"placeholder": true}')
        write(self.entry, {
            'biotoolsID': 'fixture', 'name': 'Fixture',
            'homepage': 'https://github.com/example/fixture',
            'description': 'Synthetic example', 'version': ['1'], 'function': [],
            'documentation': [{'url': 'https://github.com/example/fixture/wiki'}],
        })
        self.ids = self.root / 'ids.txt'
        self.ids.write_text('# batch\nfixture\n')
        self.snapshot = self.root / 'snapshot'
        self.snapshot.mkdir()
        self.summary = run_batch.RESULTS / 'batch-summary.jsonl'

    def prepared(self, tool='fixture', candidates=None):
        """Run new_run inside the temp root and return the run directory."""
        with patch('prepare.fetch_entry') as fetch:
            fetch.return_value = (read(self.entry), 'https://example.org/entry')
            return new_run(tool, root=self.root)

    def test_new_run_canonical_casing(self):
        # A differently-cased request must reuse the registry's canonical tree.
        with patch('prepare.fetch_entry') as fetch:
            entry = read(self.entry)
            fetch.return_value = (entry, 'https://example.org/entry')
            run = new_run('FIXTURE', root=self.root)
        self.assertEqual(run.parent.name, 'fixture')
        self.assertEqual(read(artifact(run,'run.json'))['tool']['biotoolsID'], 'fixture')

    def test_read_ids(self):
        path = self.root / 'ids.txt'
        path.write_text('a\n\n  # comment\nb\n')
        self.assertEqual(run_batch.read_ids(path), ['a', 'b'])
        path.write_text('a\na\n')
        with self.assertRaises(SystemExit):
            run_batch.read_ids(path)

    def test_parse_pin(self):
        self.assertEqual(run_batch.parse_pin('https://github.com/o/r::v1.2'),
                         ('https://github.com/o/r', 'v1.2', ''))
        self.assertEqual(run_batch.parse_pin('https://github.com/o/r::v1.2::sub'),
                         ('https://github.com/o/r', 'v1.2', 'sub'))
        for bad in ('https://github.com/o/r', 'https://github.com/o/r::'):
            with self.subTest(bad=bad):
                with self.assertRaises(SystemExit):
                    run_batch.parse_pin(bad)

    def local_pin(self):
        """pin() against the local fixture repository instead of cloning."""
        from prepare import pin as real_pin
        return lambda run, repo, revision, rationale, scope='': real_pin(
            run, repo, revision, rationale, scope=scope, local=self.repo)

    def test_auto_pin_sole_candidate(self):
        run_dir = self.prepared()
        with patch('run_batch.pin', side_effect=self.local_pin()):
            self.assertTrue(run_batch.auto_pin(run_dir))
        source = read(artifact(run_dir,'source.json'))
        self.assertEqual(source['url'], 'https://github.com/example/fixture')
        self.assertNotIn('version_alignment', source)
        self.assertTrue(artifact(run_dir,'source-index.json').is_file())

    def test_auto_pin_ambiguous(self):
        write(self.entry, read(self.entry) | {
            'download': [{'url': 'https://gitlab.com/other/fixture'}]})
        run_dir = self.prepared()
        outcome = run_batch.auto_pin(run_dir)
        self.assertIsInstance(outcome, list)
        self.assertEqual(len(outcome), 2)
        self.assertFalse(artifact(run_dir,'source.json').exists())

    def test_lirmm_gitlab_evidence_link(self):
        from build import evidence_url
        repo = 'https://gite.lirmm.fr/atgc/FastME'
        write(self.entry, {'biotoolsID': 'fixture', 'homepage': repo + '/-/tree/master'})
        run_dir = self.prepared()
        with patch('run_batch.pin', side_effect=self.local_pin()):
            self.assertTrue(run_batch.auto_pin(run_dir))
        source = read(artifact(run_dir, 'source.json'))
        self.assertEqual(source['url'], repo)
        self.assertEqual(evidence_url(source, 'cli.py', 1, 2),
                         f"{repo}/-/blob/{source['revision']}/cli.py#L1-2")

    def test_skip_when_already_published(self):
        run_batch.RESULTS.mkdir(parents=True, exist_ok=True)
        v2 = run_batch.RESULTS / 'fixture' / 'run-001'
        v2.mkdir(parents=True)
        (v2 / 'biotools.json').write_text('[]')
        (v2 / 'run.json').write_text('{}')
        # A v1-era published run (no run.json) must not block re-evaluation.
        v1 = run_batch.RESULTS / 'fixture' / 'run-002'
        v1.mkdir()
        (v1 / 'biotools.json').write_text('[]')
        self.assertEqual(run_batch.published_run('fixture'), v2)
        with patch('run_batch.curate_one') as one, \
                patch('edam_index.ensure', return_value=({}, {})):
            one.side_effect = AssertionError('curate_one must not be called')
            with patch('sys.argv', ['run_batch.py', str(self.ids),
                                   '--snapshot', str(self.snapshot),
                                   '--model', 'm',
                                   '--base-url', 'https://example.org/v1']):
                run_batch.main()
        lines = self.summary.read_text().splitlines()
        self.assertIn('"skipped"', lines[-1])


    def test_v1_results_do_not_block(self):
        run_batch.RESULTS.mkdir(parents=True, exist_ok=True)
        v1 = run_batch.RESULTS / 'fixture' / 'run-001'
        v1.mkdir(parents=True)
        (v1 / 'biotools.json').write_text('[]')  # v1 layout: no run.json
        self.assertIsNone(run_batch.published_run('fixture'))

    def test_snapshot_verified_before_batch(self):
        # A snapshot without a manifest fails fast instead of per-tool.
        with patch('sys.argv', ['run_batch.py', str(self.ids),
                                '--snapshot', str(self.snapshot),
                                '--model', 'm',
                                '--base-url', 'https://example.org/v1']):
            with self.assertRaises(SystemExit):
                run_batch.main()
        self.assertFalse(self.summary.exists())

    def test_blocked_on_runner_failure(self):
        run_dir = self.prepared()
        with patch('run_batch.new_run', return_value=run_dir), \
                patch('run_batch.auto_pin', return_value=True):
            args = types_namespace(pin=None, skip_pin=False, snapshot=str(self.snapshot),
                                   base_url='https://example.org/v1', api_key='',
                                   model='m', review_model=None, profile='core',
                                   input_budget=1000, alignment='unknown', reasoning_effort=None)
            with patch('run_batch.Runner') as runner:
                runner.return_value.run_all.side_effect = ValueError('endpoint down')
                run_batch.curate_one('fixture', args, '', self.summary)
        self.assertEqual(read(artifact(run_dir,'provenance.json'))['status'], 'failed')
        self.assertEqual(read(artifact(run_dir,'provenance.json'))['failure_kind'], 'blocked')
        self.assertTrue(artifact(run_dir,'failure.json').is_file())
        lines = self.summary.read_text().splitlines()
        self.assertIn('blocked', lines[-1])

    def test_prepared_unpinned(self):
        run_dir = self.prepared()
        with patch('run_batch.new_run', return_value=run_dir):
            args = types_namespace(pin=None, skip_pin=True, snapshot=str(self.snapshot),
                                   base_url='https://example.org/v1', api_key='',
                                   model='m', review_model=None, profile='core',
                                   input_budget=1000, alignment='unknown', reasoning_effort=None)
            run_batch.curate_one('fixture', args, '', self.summary)
        record = read_summary_last(self.summary)
        self.assertEqual(record['status'], 'prepared')
        self.assertEqual(record['pin'], 'manual')

    def test_zero_candidates_hint(self):
        # Entry with no repository links: the driver's hint must point at the
        # runbook fallback (browse links, web search, publication).
        entry = read(self.entry)
        entry['homepage'] = 'https://example.org/no-repo-here'
        entry['documentation'] = [{'url': 'https://example.org/docs'}]
        ep = self.root / 'entry-norepo.json'
        write(ep, entry)
        with patch('prepare.fetch_entry') as fetch:
            fetch.return_value = (entry, 'https://example.org/entry')
            run_dir = new_run('fixture', ep, self.root)
        self.assertEqual(read(artifact(run_dir,'run.json'))['source_candidates'], [])
        with patch('run_batch.new_run', return_value=run_dir), \
                patch('sys.stdout.write') as out:
            args = types_namespace(pin=None, skip_pin=False, snapshot='snap',
                                   base_url='https://example.org/v1', api_key='',
                                   model='m', review_model=None, profile='core',
                                   input_budget=1000, alignment='unknown', reasoning_effort=None)
            run_batch.curate_one('fixture', args, '', self.summary)
        printed = ''.join(c.args[0] for c in out.call_args_list if c.args)
        self.assertIn('no repository candidates', printed)
        self.assertIn('publication', printed)


def types_namespace(**kw):
    """Minimal stand-in for parsed argparse options."""
    return type('Args', (), kw)()


def read_summary_last(path):
    import json
    lines = path.read_text().splitlines()
    return json.loads(lines[-1])


class EnvAlignment(unittest.TestCase):
    def test_load_env_and_lookup_order(self):
        from common import env, load_env
        envfile = Path(self.tmp.name if hasattr(self, 'tmp') else tempfile.gettempdir())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / '.env'
            path.write_text('# comment\n\nBATCH_MODEL=model-from-file\n'
                            'BATCH_BASE_URL=https://file.example/v1\n')
            with patch.dict('os.environ', {}, clear=True):
                loaded = load_env(path)
                self.assertEqual(loaded, ['BATCH_MODEL', 'BATCH_BASE_URL'])
                self.assertEqual(env('BATCH_MODEL'), 'model-from-file')
                # Real environment wins over the file when both define a key.
                os.environ['BATCH_MODEL'] = 'model-from-env'
                load_env(path)
                self.assertEqual(env('BATCH_MODEL'), 'model-from-env')
                self.assertEqual(env('MISSING', default='fallback'), 'fallback')

    def test_run_batch_model_from_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            ids = Path(tmp) / 'ids.txt'
            ids.write_text('fixture\n')
            snapshot = Path(tmp) / 'snapshot'
            snapshot.mkdir()
            with patch.dict('os.environ', {'BATCH_MODEL': 'model-from-env',
                                           'BATCH_BASE_URL': 'https://env.example/v1'},
                            clear=True):
                with patch('run_batch.curate_one') as one, \
                        patch('run_batch.published_run', return_value=None), \
                        patch('edam_index.ensure', return_value=({}, {})):
                    with patch('sys.argv', ['run_batch.py', str(ids),
                                            '--snapshot', str(snapshot)]):
                        run_batch.main()
                    # curate_one receives the model resolved from BATCH_MODEL.
                    self.assertEqual(one.call_args[0][1].model, 'model-from-env')


if __name__ == '__main__':
    unittest.main()
