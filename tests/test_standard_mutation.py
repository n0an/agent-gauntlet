#!/usr/bin/env python3
"""Language-neutral report parser and real handoff tests; runner is an explicit fixture double."""
import copy
import json
from pathlib import Path
import sys
import unittest

import test_handoff as handoff
from test_mutation import evidence, HELPER

SOURCE = 'export const same = x => x === 1;\n'


def standard(status='Killed'):
    return {'schemaVersion': '2', 'thresholds': {'high': 100, 'low': 100}, 'files': {
        'src/a.js': {'language': 'javascript', 'source': SOURCE, 'mutants': [
            {'id': '0', 'mutatorName': 'EqualityOperator', 'replacement': 'x !== 1',
             'location': {'start': {'line': 1, 'column': 25}, 'end': {'line': 1, 'column': 32}},
             'status': status}]}}}


class StandardReportTests(unittest.TestCase):
    def setUp(self):
        self.fixture = handoff.GauntletRepo()
        self.fixture.setUp()
        self.repo = self.fixture.repo
        config = {'include': ['src/*.js'], 'exclude': ['*.test.*'],
                  'command': [sys.executable, 'runner.py', '{report}', '{scope_file}']}
        runner = ('import json, pathlib, sys\n'
                  'assert json.loads(pathlib.Path(sys.argv[2]).read_text()) == ["src/a.js"]\n'
                  'pathlib.Path(sys.argv[1]).write_text(' + repr(json.dumps(standard())) + ')\n')
        self.fixture.commit_in(self.repo, 'runner.py', runner, 'fixture runner')
        self.fixture.commit_in(self.repo, 'runner.json', json.dumps(config), 'policy')
        self.base = handoff.git(self.repo, 'rev-parse', 'HEAD').stdout.strip()
        self.fixture.start(stages='hardener')
        self.wt = Path(self.fixture.field(self.fixture.run_g('stage', 'demo', 'hardener').stdout, 'WORKTREE'))
        self.head = self.fixture.commit_in(self.wt, 'src/a.js', SOURCE, 'code By hardener.')
        self.fixture.report(self.wt)
        self.bundle = self.wt / '.gauntlet/mutation'

    def tearDown(self):
        self.fixture.tearDown()

    def capture(self, check=True):
        return handoff.sh([sys.executable, str(HELPER), 'run-report', '--repo', str(self.wt),
                           '--base', self.base, '--config', 'runner.json'], self.wt, check=check)

    def submit(self):
        return self.fixture.run_g('handoff', 'demo', 'hardener', '--gate', 'true', check=False)

    def parse(self, report):
        return evidence.parse_standard_report(json.dumps(report).encode(), ['src/a.js'], self.wt)

    def rewrite_raw(self, report):
        raw = self.bundle / 'raw.json'
        raw.write_text(json.dumps(report))
        m = self.bundle / 'manifest.json'
        manifest = json.loads(m.read_text())
        manifest['artifacts']['raw.json'] = evidence.digest(raw.read_bytes())
        m.write_text(json.dumps(manifest))

    def test_javascript_end_to_end_no_swift_required(self):
        self.capture()
        self.assertEqual(self.submit().returncode, 4)
        self.assertEqual(self.submit().returncode, 0)
        trail = (self.repo / '.gauntlet/runs/demo/handoffs/01_hardener_to_human.handoff').read_text()
        self.assertIn('mutation_sha256:', trail)

    def test_survivors_block_and_waivers_restart_audit(self):
        self.capture()
        self.rewrite_raw(standard('Survived'))
        self.assertEqual(self.submit().returncode, 1)
        identity = next(iter(self.parse(standard('Survived'))))
        waiver = [{'id': identity, 'category': 'equivalent', 'reason': 'Fixture reason, not a real waiver.', 'reviewed_by': 'fixture'}]
        (self.bundle / 'waivers.json').write_text(json.dumps(waiver))
        self.assertEqual(self.submit().returncode, 4)
        waiver[0]['reason'] += ' Changed.'
        (self.bundle / 'waivers.json').write_text(json.dumps(waiver))
        self.assertEqual(self.submit().returncode, 4)
        self.assertEqual(self.submit().returncode, 0)

    def test_incomplete_unknown_and_invalid_locations_refused(self):
        for status in ('NoCoverage', 'CompileError', 'RuntimeError', 'Timeout', 'Ignored', 'Pending', 'unknown'):
            with self.subTest(status=status), self.assertRaises(evidence.EvidenceError):
                self.parse(standard(status))
        for key, val in (('line', 99), ('column', 1000), ('line', True)):
            report = standard()
            report['files']['src/a.js']['mutants'][0]['location']['start'][key] = val
            with self.subTest(key=key), self.assertRaises(evidence.EvidenceError):
                self.parse(report)

    def test_empty_duplicate_stale_and_out_of_scope_reports(self):
        cases = []
        for version in ('3', 2, '', '2.bad'):
            r = standard(); r['schemaVersion'] = version; cases.append(r)
        r = standard(); r['files'] = {}; cases.append(r)
        r = standard(); r['files']['src/a.js']['mutants'] = []; cases.append(r)
        r = standard(); r['files']['src/a.js']['mutants'] *= 2; cases.append(r)
        r = standard(); r['files']['src/a.js']['source'] += '// stale'; cases.append(r)
        r = standard(); r['files']['other.js'] = r['files'].pop('src/a.js'); cases.append(r)
        for report in cases:
            with self.subTest(report=report), self.assertRaises(evidence.EvidenceError): self.parse(report)

    def test_stale_commit_and_tampered_provenance(self):
        self.capture()
        path = self.bundle / 'manifest.json'
        original = json.loads(path.read_text())
        for key, val in (('commit', self.base), ('base', self.head), ('scope', []), ('argv', ['true']),
                         ('exit_code', True), ('adapter', 'invented'), ('schema', True)):
            bad = {**original, key: val}; path.write_text(json.dumps(bad))
            with self.subTest(key=key): self.assertEqual(self.submit().returncode, 1)
        path.write_text(json.dumps(original))
        self.fixture.commit_in(self.wt, 'tests/new.py', '# added test', 'tests By hardener.')
        self.assertEqual(self.submit().returncode, 1)

    def test_fresh_output_required_and_runner_failure_refused(self):
        self.capture()
        self.assertEqual(self.capture(check=False).returncode, 1)
        # New run fixture: failed command must never manufacture valid evidence.
        self.fixture.commit_in(self.wt, 'runner.py', 'raise SystemExit(7)\n', 'broken runner By hardener.')
        result = handoff.sh([sys.executable, str(HELPER), 'run-report', '--repo', str(self.wt),
                            '--base', self.base, '--config', 'runner.json', '--output', '.gauntlet/failed'], self.wt, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.wt / '.gauntlet/failed/manifest.json').exists())

    def test_scope_policy_is_language_agnostic(self):
        self.fixture.commit_in(self.wt, 'lib/A.cs', 'class A {}', 'cs By hardener.')
        head = handoff.git(self.wt, 'rev-parse', 'HEAD').stdout.strip()
        scope, _ = evidence.standard_scope(self.wt, self.base, head, {'include': ['lib/*.cs'], 'exclude': []})
        self.assertEqual(scope, ['lib/A.cs'])
        r = standard(); file = r['files'].pop('src/a.js')
        file.update(language='cs', source='class A {}')
        file['mutants'][0]['location'] = {'start': {'line': 1, 'column': 1}, 'end': {'line': 1, 'column': 6}}
        r['files']['lib/A.cs'] = file
        self.assertEqual(len(evidence.parse_standard_report(json.dumps(r).encode(), scope, self.wt)), 1)


if __name__ == '__main__':
    unittest.main()
