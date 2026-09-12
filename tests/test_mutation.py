#!/usr/bin/env python3
"""Muter adapter unit tests + real git/worktree handoffs with an explicitly fake CLI.

Fixture shape is from official Muter v16 source, not output of a real Muter run.
Run: python3 -m unittest discover -s tests -v
"""
import copy
import importlib.util
import json
import os
from pathlib import Path
import sys
import unittest

import test_handoff as handoff

HELPER = handoff.SCRIPTS / "mutation-evidence.py"
spec = importlib.util.spec_from_file_location("evidence", HELPER)
evidence = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evidence)


def report_for(paths=("Sources/A.swift",), statuses=("failed",)):
    """Matches MuterTestReport, MutationPoint and TestSuiteOutcome at 7f1f258."""
    files = []
    for path in paths:
        operators = []
        for index, status in enumerate(statuses):
            operators.append({
                "mutationPoint": {"mutationOperatorId": "ror", "filePath": "/tmp/muter-copy/" + path,
                                  "position": {"utf8Offset": index, "line": 1, "column": index + 1}},
                "mutationSnapshot": {"before": "==", "after": "!=", "description": "from == to !="},
                "testSuiteOutcome": status})
        score = int(sum(s in ("failed", "runtimeError") for s in statuses) / len(statuses) * 100) if statuses else -1
        files.append({"fileName": Path(path).name, "mutationScore": score, "appliedOperators": operators})
    return {"globalMutationScore": files[0]["mutationScore"] if files else -1,
            "totalAppliedMutationOperators": len(paths) * len(statuses),
            "numberOfKilledMutants": len(paths) * sum(s in ("failed", "runtimeError") for s in statuses),
            "fileReports": files, "timeElapsed": "00:00:01.000"}


class AdapterTests(unittest.TestCase):
    def parse(self, report):
        return evidence.parse_muter(json.dumps(report).encode(), ".", ["Sources/A.swift"])

    def test_official_status_semantics(self):
        result = self.parse(report_for(statuses=("failed", "runtimeError", "passed")))
        self.assertEqual(list(result.values()), ["failed", "runtimeError", "passed"])

    def test_rejects_unknown_and_unexecuted_outcomes(self):
        for status in ("buildError", "noCoverage", "timeout", "killed", "skipped", "", None, 0):
            with self.subTest(status=status), self.assertRaises(evidence.EvidenceError):
                self.parse(report_for(statuses=(status,)))

    def test_counts_scores_and_integer_types_fail_closed(self):
        for key in ("totalAppliedMutationOperators", "numberOfKilledMutants", "globalMutationScore"):
            for value in (-1, True, "1", 1.0, None, 900):
                report = report_for()
                report[key] = value
                with self.subTest(key=key, value=value), self.assertRaises(evidence.EvidenceError):
                    self.parse(report)

    def test_empty_missing_duplicate_and_out_of_scope_results(self):
        cases = [report_for(paths=()), report_for(statuses=()), report_for(paths=("Other/A.swift",)),
                 report_for(paths=("Sources/A.swift", "Sources/A.swift"))]
        report = report_for()
        report["fileReports"][0]["appliedOperators"] *= 2
        cases.append(report)
        for report in cases:
            with self.subTest(report=report), self.assertRaises(evidence.EvidenceError):
                self.parse(report)
        with self.assertRaises(evidence.EvidenceError):
            evidence.parse_muter(json.dumps(report_for()).encode(), ".", ["Sources/A.swift", "Sources/B.swift"])

    def test_malformed_json_and_duplicate_keys(self):
        for data in (b"{} garbage", b'{"a":1,"a":2}', b'{"a":NaN}'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                evidence.decode(data)

    def test_scope_partition_and_ambiguous_suffix(self):
        self.assertEqual(evidence.partition(["M/Sources/A.swift"], ["M"]), {"M": ["M/Sources/A.swift"]})
        for modules in (["." , "M"], ["Missing"], ["../M"], [], ["M", "M"]):
            with self.subTest(modules=modules), self.assertRaises(evidence.EvidenceError):
                evidence.partition(["M/Sources/A.swift"], modules)
        with self.assertRaises(evidence.EvidenceError):
            evidence.parse_muter(json.dumps(report_for()).encode(), ".", ["Sources/A.swift", "A.swift"])


class MutationHandoffTests(unittest.TestCase):
    def setUp(self):
        self.fixture = handoff.GauntletRepo()
        self.fixture.setUp()
        self.repo, self.tmp = self.fixture.repo, self.fixture.tmp
        self.fixture.commit_in(self.repo, "muter.conf.yml", "executable: /usr/bin/swift\narguments: [test]\nexclude: [Tests]\n", "config")
        self.base = handoff.git(self.repo, "rev-parse", "HEAD").stdout.strip()
        self.fake = self.tmp / "fake-muter"
        self.raw_fixture = self.tmp / "fixture.json"
        self.raw_fixture.write_text(json.dumps(report_for()))
        self.calls = self.tmp / "calls"
        # An executable test double: no Swift, no real mutation testing claimed.
        self.fake.write_text("#!" + sys.executable + "\n" +
            "import json, pathlib, sys\n" +
            "if sys.argv[1:] == ['--version']:\n print('16'); sys.exit(0)\n" +
            "pathlib.Path(" + repr(str(self.calls)) + ").open('a').write('run\\n')\n" +
            "assert sys.argv[1:7] == ['run','--skip-update-check','--skip-coverage','--format','json','--output']\n" +
            "pathlib.Path(sys.argv[7]).write_bytes(pathlib.Path(" + repr(str(self.raw_fixture)) + ").read_bytes())\n" +
            "print('fake mutation log: fixture only')\n")
        self.fake.chmod(0o755)
        self.fixture.start(stages="hardener")
        self.wt = Path(self.fixture.field(self.fixture.run_g("stage", "demo", "hardener").stdout, "WORKTREE"))
        self.head = self.fixture.commit_in(self.wt, "Sources/A.swift", "func same(_ x: Int) -> Bool { x == 1 }\n", "source By hardener.")
        self.fixture.report(self.wt, "mutation report\n")
        self.bundle = self.wt / ".gauntlet/mutation"

    def tearDown(self):
        self.fixture.tearDown()

    def capture(self, check=True, extra=()):
        return handoff.sh([sys.executable, str(HELPER), "run-muter", "--repo", str(self.wt),
                           "--base", self.base, "--muter", str(self.fake), *extra], self.wt, check=check)

    def submit(self, gate="true", extra=(), env=None):
        return self.fixture.run_g("handoff", "demo", "hardener", "--gate", gate, *extra, check=False, env=env)

    def manifest(self):
        return json.loads((self.bundle / "manifest.json").read_text())

    def rewrite_manifest(self, value):
        (self.bundle / "manifest.json").write_text(json.dumps(value))

    def test_missing_evidence_cannot_be_bypassed_by_gate_or_env(self):
        p = self.submit(env={"GAUNTLET_REQUIRE_GATE": "specifier"})
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("mutation evidence validation failed", p.stderr)
        p = self.fixture.run_g("handoff", "demo", "hardener", check=False,
                               env={"GAUNTLET_REQUIRE_GATE": "specifier"})
        self.assertEqual(p.returncode, 1)
        self.assertIn("must hand off with a gate", p.stderr)
        self.assertEqual(handoff.git(self.repo, "rev-parse", "gauntlet/demo").stdout.strip(), self.base)

    def test_capture_audit_queue_archive_and_no_mutation_rerun(self):
        self.capture()
        self.assertEqual(self.submit().returncode, 4)
        second = self.submit()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(self.calls.read_text(), "run\n")
        trail = (self.repo / ".gauntlet/runs/demo/handoffs/01_hardener_to_human.handoff").read_text()
        archive = self.repo / ".gauntlet/runs/demo" / self.fixture.field(trail, "mutation_evidence")
        self.assertEqual((archive / "raw-0.json").read_bytes(), (self.bundle / "raw-0.json").read_bytes())
        self.fixture.run_g("finish", "demo")
        self.assertTrue((archive / "manifest.json").exists())
        self.assertTrue((archive / "run-0.log").exists())

    def test_regular_tests_still_required_and_gate_mutation_refused(self):
        self.capture()
        for gate in ("exit 9", "echo changed >> Sources/A.swift", "git commit -q --allow-empty -m 'gate By hardener.'"):
            with self.subTest(gate=gate):
                handoff.git(self.wt, "reset", "--hard", self.head)
                p = self.submit(gate)
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)

    def test_commit_base_scope_and_config_staleness(self):
        self.capture()
        original = self.manifest()
        for key, value in (("commit", self.base), ("base", self.head), ("scope", []),
                           ("diff_sha256", "0" * 64), ("adapter", "handwritten"),
                           ("schema", True), ("modules", [])):
            manifest = copy.deepcopy(original)
            manifest[key] = value
            self.rewrite_manifest(manifest)
            with self.subTest(key=key):
                self.assertEqual(self.submit().returncode, 1)
        self.rewrite_manifest(original)
        self.fixture.commit_in(self.wt, "Tests/A.swift", "// test improvement\n", "tests By hardener.")
        self.assertEqual(self.submit().returncode, 1, "even test-only new commits must invalidate evidence")

    def test_survivor_requires_narrow_reviewed_waiver_and_waiver_edit_restarts_audit(self):
        self.raw_fixture.write_text(json.dumps(report_for(statuses=("passed",))))
        capture = self.capture()
        identity = json.loads(capture.stdout)["survivor_ids"][0]
        self.assertEqual(self.submit().returncode, 1)
        waiver = {"id": identity, "category": "equivalent", "reason": "Both operands are constants with identical values.", "reviewed_by": "human-review"}
        for key, value in (("reason", " "), ("reviewed_by", ""), ("category", "hard-to-test"), ("id", "unknown")):
            bad = {**waiver, key: value}
            (self.bundle / "waivers.json").write_text(json.dumps([bad]))
            with self.subTest(key=key):
                self.assertEqual(self.submit().returncode, 1)
        (self.bundle / "waivers.json").write_text(json.dumps([waiver, waiver]))
        self.assertEqual(self.submit().returncode, 1)
        (self.bundle / "waivers.json").write_text(json.dumps([waiver]))
        self.assertEqual(self.submit().returncode, 4)
        waiver["reason"] += " Reviewed the comparison domain."
        (self.bundle / "waivers.json").write_text(json.dumps([waiver]))
        self.assertEqual(self.submit().returncode, 4)
        self.assertEqual(self.submit().returncode, 0)
        self.assertEqual(self.calls.read_text(), "run\n")

    def test_raw_log_manifest_changes_and_symlinks_fail_closed(self):
        self.capture()
        self.assertEqual(self.submit().returncode, 4)
        raw = self.bundle / "raw-0.json"
        original = raw.read_bytes()
        raw.write_bytes(original + b"\n")
        self.assertEqual(self.submit().returncode, 1, "raw checksum changed")
        # Consistent, valid evidence changes must restart the audit too.
        manifest = self.manifest()
        manifest["artifacts"]["raw-0.json"] = evidence.digest(raw.read_bytes())
        self.rewrite_manifest(manifest)
        self.assertEqual(self.submit().returncode, 4)
        raw.unlink()
        raw.symlink_to(self.raw_fixture)
        self.assertEqual(self.submit().returncode, 1)

    def test_malformed_missing_provenance_and_invalid_counts_at_handoff(self):
        self.capture()
        manifest_path = self.bundle / "manifest.json"
        original = manifest_path.read_bytes()
        for value in (b"{", b"[]", b"null", b"{}", b'{"schema":1,"schema":1}'):
            manifest_path.write_bytes(value)
            with self.subTest(value=value):
                p = self.submit()
                self.assertEqual(p.returncode, 1)
                self.assertNotIn("Traceback", p.stderr)
        manifest_path.write_bytes(original)
        manifest = self.manifest()
        report = report_for()
        report["totalAppliedMutationOperators"] = True
        raw = self.bundle / "raw-0.json"
        raw.write_text(json.dumps(report))
        manifest["artifacts"]["raw-0.json"] = evidence.digest(raw.read_bytes())
        self.rewrite_manifest(manifest)
        self.assertEqual(self.submit().returncode, 1)

    def test_capture_refuses_dirty_zero_unsupported_version_and_reuse(self):
        self.fake.write_text(self.fake.read_text().replace("print('16')", "print('17')"))
        self.assertEqual(self.capture(check=False).returncode, 1)
        self.fake.write_text(self.fake.read_text().replace("print('17')", "print('16')"))
        (self.wt / "Sources/A.swift").write_text("dirty")
        self.assertEqual(self.capture(check=False).returncode, 1)
        handoff.git(self.wt, "reset", "--hard", self.head)
        self.capture()
        self.assertEqual(self.capture(check=False).returncode, 1)
        self.assertEqual(self.calls.read_text(), "run\n")
        handoff.git(self.wt, "reset", "--hard", self.base)
        self.assertEqual(self.capture(check=False, extra=("--output", ".gauntlet/empty")).returncode, 1)

    def test_zero_unknown_status_and_tool_failure_cannot_handoff(self):
        for i, raw in enumerate((report_for(paths=()), report_for(statuses=("timeout",)), report_for(statuses=("buildError",)))):
            self.raw_fixture.write_text(json.dumps(raw))
            output = ".gauntlet/attempt-%d" % i
            self.assertEqual(self.capture(check=False, extra=("--output", output)).returncode, 1)
            self.assertEqual(self.submit(extra=("--mutation", str(self.wt / output))).returncode, 1)
        self.fake.write_text(self.fake.read_text() + "sys.exit(8)\n")
        self.assertEqual(self.capture(check=False).returncode, 1)
        self.assertEqual(self.submit().returncode, 1)

    def test_all_story_scope_not_only_hardener_diff(self):
        # A second run receives code from coder, then hardener makes no new commit.
        self.fixture.start(slug="chain", stages="coder,hardener")
        coder = Path(self.fixture.field(self.fixture.run_g("stage", "chain", "coder").stdout, "WORKTREE"))
        head = self.fixture.commit_in(coder, "Sources/A.swift", "func same(_ x: Int) -> Bool { x == 1 }\n", "source By coder.")
        self.fixture.report(coder)
        self.fixture.handoff_twice("chain", "coder", "--gate", "true")
        self.wt = Path(self.fixture.field(self.fixture.run_g("stage", "chain", "hardener").stdout, "WORKTREE"))
        self.fixture.report(self.wt)
        self.capture()
        self.fixture.handoff_twice("chain", "hardener", "--gate", "true")
        self.assertEqual(handoff.git(self.repo, "rev-parse", "gauntlet/chain").stdout.strip(), head)


if __name__ == "__main__":
    unittest.main()
