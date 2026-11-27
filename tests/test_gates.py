#!/usr/bin/env python3
"""Tests for the DRY gate (dry-gate.sh + dry-scope.py) and CRAP waivers (crap-waivers.py).

dryer and the scorer are replaced by fakes that print canned reports, so these tests
need only git and python3: python3 -m unittest tests.test_gates
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "agent-gauntlet" / "scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dry_scope = load("dry-scope")
crap_waivers = load("crap-waivers")


def run(cmd, cwd, env=None, stdin=None):
    return subprocess.run(cmd, cwd=cwd, input=stdin, text=True, capture_output=True,
                          env={**os.environ, **(env or {})})


def git(repo, *args):
    done = run(["git", *args], repo)
    assert done.returncode == 0, done.stderr
    return done.stdout


REPORT = """Wrote /x/.crap/dry/.metrics/dry.edn
DUPLICATE score=0.91
  {root}/Sources/A.swift:2-8
  {root}/Sources/B.swift:10-16
DUPLICATE score=1.00
  {root}/Sources/A.swift:20-26
  {root}/Sources/A.swift:30-36
"""


class DryScopeParsing(unittest.TestCase):
    def test_parse_report_pairs_and_ignores_noise(self):
        pairs = dry_scope.parse_report(REPORT.format(root="/r"))
        self.assertEqual(pairs, [
            (0.91, [("/r/Sources/A.swift", 2, 8), ("/r/Sources/B.swift", 10, 16)]),
            (1.0, [("/r/Sources/A.swift", 20, 26), ("/r/Sources/A.swift", 30, 36)]),
        ])
        self.assertEqual(dry_scope.parse_report("No source files to analyze.\n"), [])

    def test_parse_report_rejects_a_pair_with_one_side(self):
        with self.assertRaises(ValueError):
            dry_scope.parse_report("DUPLICATE score=0.9\n  /r/a.swift:1-5\n")

    def test_parse_diff_new_side_lines_and_deletions(self):
        diff = textwrap.dedent("""\
            diff --git a/S/a.swift b/S/a.swift
            --- a/S/a.swift
            +++ b/S/a.swift
            @@ -3 +3 @@
            @@ -10,0 +11,2 @@
            @@ -20,3 +21,0 @@
            diff --git a/S/gone.swift b/S/gone.swift
            --- a/S/gone.swift
            +++ /dev/null
            @@ -1,4 +0,0 @@
            """)
        self.assertEqual(dry_scope.parse_diff(diff), {"S/a.swift": {3, 11, 12, 21, 22}})


class DryGate(unittest.TestCase):
    """dry-gate.sh end to end, with a fake dryer that prints a canned report."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dry-gate-test-"))
        self.repo = (self.tmp / "repo").resolve()
        (self.repo / "Sources").mkdir(parents=True)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "Test")
        git(self.repo, "config", "commit.gpgsign", "false")
        (self.repo / ".gitignore").write_text(".crap/\n")
        shutil.copytree(SCRIPTS, self.repo / "scripts" / "gauntlet",
                        ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("A.swift", "B.swift"):
            (self.repo / "Sources" / name).write_text("".join(f"line {n}\n" for n in range(1, 41)))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")
        self.base = git(self.repo, "rev-parse", "HEAD").strip()
        self.fake = self.tmp / "fake-dryer"
        self.args_log = self.tmp / "dryer-args"
        self.set_report(REPORT.format(root=self.repo))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def set_report(self, text, code=0):
        (self.tmp / "report.txt").write_text(text)
        self.fake.write_text(f'#!/bin/sh\necho "$@" > "{self.args_log}"\ncat "{self.tmp}/report.txt"\nexit {code}\n')
        self.fake.chmod(0o755)

    def gate(self, *args):
        return run([str(self.repo / "scripts/gauntlet/dry-gate.sh"), *args], self.repo,
                   env={"GAUNTLET_DRYER": str(self.fake)})

    def edit_line(self, name, line):
        path = self.repo / "Sources" / name
        lines = path.read_text().splitlines(keepends=True)
        lines[line - 1] = f"edited {line}\n"
        path.write_text("".join(lines))

    def test_pairs_outside_the_change_do_not_fail(self):
        p = self.gate("--base", self.base, "Sources")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("pre-existing pairs outside the change (not gated): 2", p.stdout)
        self.assertIn("DRY GATE PASSED", p.stdout)

    def test_a_committed_edit_inside_one_side_fails(self):
        self.edit_line("B.swift", 12)
        git(self.repo, "commit", "-qam", "edit")
        p = self.gate("--base", self.base, "Sources")
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("DUPLICATE 0.91  Sources/A.swift:2-8  <->  Sources/B.swift:10-16", p.stdout)
        self.assertIn("not gated): 1", p.stdout)

    def test_an_uncommitted_edit_counts_and_an_edit_elsewhere_does_not(self):
        self.edit_line("A.swift", 40)
        self.assertEqual(self.gate("--base", self.base, "Sources").returncode, 0)
        self.edit_line("A.swift", 33)
        p = self.gate("--base", self.base, "Sources")
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertIn("Sources/A.swift:20-26  <->  Sources/A.swift:30-36", p.stdout)

    def test_an_untracked_file_is_changed_everywhere(self):
        (self.repo / "Sources" / "C.swift").write_text("x\n")
        self.set_report(f"DUPLICATE score=0.85\n  {self.repo}/Sources/C.swift:1-5\n  {self.repo}/Sources/A.swift:2-8\n")
        p = self.gate("--base", self.base, "Sources")
        self.assertEqual(p.returncode, 1, p.stdout)

    def test_whole_tree_mode_fails_on_any_pair(self):
        p = self.gate("Sources")
        self.assertEqual(p.returncode, 1)
        self.assertIn("duplicates whole tree: 2", p.stdout)

    def test_dryer_runs_on_absolute_paths_under_crap_and_leaves_the_tree_clean(self):
        self.gate("--base", self.base, "Sources")
        args = self.args_log.read_text()
        self.assertIn(f"--root {self.repo}/.crap/dry", args)
        self.assertIn("--threshold 0.8", args)
        self.assertIn(f"{self.repo}/Sources", args)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_threshold_env_reaches_dryer(self):
        run([str(self.repo / "scripts/gauntlet/dry-gate.sh"), "Sources"], self.repo,
            env={"GAUNTLET_DRYER": str(self.fake), "GAUNTLET_DRY_THRESHOLD": "0.9"})
        self.assertIn("--threshold 0.9", self.args_log.read_text())

    def test_could_not_measure(self):
        self.assertEqual(self.gate("--base", self.base, "Nope").returncode, 2)
        self.assertEqual(self.gate("--base", "not-a-ref", "Sources").returncode, 2)
        self.set_report("No source files to analyze.\n")
        p = self.gate("--base", self.base, "Sources")
        self.assertEqual(p.returncode, 2)
        self.assertIn("no source file", p.stdout)
        self.set_report("boom\n", code=1)
        self.assertEqual(self.gate("Sources").returncode, 2)
        self.assertEqual(self.gate().returncode, 2)


class CrapWaivers(unittest.TestCase):
    """crap-waivers.py with a fake scorer that prints crap.py's --json report."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="crap-waivers-test-"))
        self.waivers = self.tmp / "crap-waivers.txt"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def scorer(self, functions, stdout=None, code=0):
        report = {"threshold": 6, "scored": len(functions), "over_threshold": 0, "unmatched": 0, "functions": functions}
        fake = self.tmp / "fake_crap.py"
        body = json.dumps(report) if stdout is None else stdout
        fake.write_text(f"import sys\nsys.stdout.write({body!r})\nsys.exit({code})\n")
        return fake

    @staticmethod
    def fn(name, crap, cx, cov, file="Sources/Billing/Rate.swift"):
        return {"crap": crap, "complexity": cx, "coverage": cov, "file": file, "line": 3, "name": name}

    def waive(self, fake, *lines):
        self.waivers.write_text("".join(f"{l}\n" for l in lines))
        out = subprocess.run([sys.executable, str(SCRIPTS / "crap-waivers.py"), "--waivers", str(self.waivers),
                              "--threshold", "6", "--", str(fake)], capture_output=True, text=True)
        return out.returncode, out.stdout

    def test_a_fully_covered_switch_is_waived(self):
        fake = self.scorer([self.fn("Rate.label", 8.0, 8, 1.0), self.fn("Rate.ok", 2.0, 2, 1.0)])
        code, out = self.waive(fake, "# reviewed", "", "Billing/Rate.swift | Rate.label | one switch over Rate")
        self.assertEqual(code, 0, out)
        self.assertIn("waived: one switch over Rate", out)
        self.assertNotIn("STALE", out)

    def test_a_waiver_never_hides_untested_code(self):
        fake = self.scorer([self.fn("Rate.label", 9.1, 8, 0.75)])
        code, out = self.waive(fake, "Rate.swift | Rate.label | one switch")
        self.assertEqual(code, 1)
        self.assertIn("needs 100% coverage, has 75.0%", out)

    def test_unwaived_functions_still_fail_and_stale_waivers_are_named(self):
        fake = self.scorer([self.fn("Rate.parse", 12.0, 12, 1.0)])
        code, out = self.waive(fake, "Rate.swift | Rate.label | one switch")
        self.assertEqual(code, 1)
        self.assertIn("Rate.parse", out)
        self.assertIn("STALE WAIVER", out)

    def test_the_path_matches_whole_components_only(self):
        fake = self.scorer([self.fn("Rate.label", 8.0, 8, 1.0, file="Sources/XRate.swift")])
        code, _ = self.waive(fake, "Rate.swift | Rate.label | one switch")
        self.assertEqual(code, 1)

    def test_malformed_waivers_and_a_failed_scorer_cannot_measure(self):
        fake = self.scorer([self.fn("Rate.label", 8.0, 8, 1.0)])
        self.assertEqual(self.waive(fake, "Rate.swift | Rate.label |")[0], 2)
        broken = self.scorer([], stdout="crap: no such file", code=1)
        self.assertEqual(self.waive(broken, "Rate.swift | Rate.label | ok")[0], 2)


if __name__ == "__main__":
    unittest.main(verbosity=1)
