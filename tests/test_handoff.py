#!/usr/bin/env python3
"""End-to-end tests for skills/agent-gauntlet/scripts/gauntlet.sh.

Builds a throwaway git repo with the gate scripts tracked, then walks a run through
start -> stage -> commit -> handoff (audit, then queued) -> next stage ... -> human,
and checks every refusal the protocol promises. Stdlib only: python3 tests/test_handoff.py
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "agent-gauntlet" / "scripts"


def sh(cmd, cwd, check=True, stdin=None, env=None):
    p = subprocess.run(cmd, cwd=cwd, input=stdin, text=True, capture_output=True,
                       env={**os.environ, **(env or {})})
    if check and p.returncode != 0:
        raise AssertionError(f"{' '.join(map(str, cmd))} failed ({p.returncode})\n{p.stdout}\n{p.stderr}")
    return p


def git(repo, *args, **kw):
    return sh(["git", *args], cwd=repo, **kw)


class GauntletRepo(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gauntlet-test-"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "Test")
        git(self.repo, "config", "commit.gpgsign", "false")
        (self.repo / ".gitignore").write_text(".crap/\n.gauntlet/\n")
        dst = self.repo / "scripts" / "gauntlet"
        shutil.copytree(SCRIPTS, dst)
        (self.repo / "README.md").write_text("# demo\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")
        self.base = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        self.g = str(dst / "gauntlet.sh")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- helpers ---------------------------------------------------------------

    def run_g(self, *args, check=True, stdin=None, env=None, cwd=None):
        return sh([self.g, *args], cwd=cwd or self.repo, check=check, stdin=stdin, env=env)

    def start(self, slug="demo", stages=None, story="As a user I want a thing"):
        args = ["start", slug, "--story", "-"]
        if stages:
            args += ["--stages", stages]
        return self.run_g(*args, stdin=story)

    def field(self, out, key):
        m = re.search(rf"^{key}: (.*)$", out, re.M)
        self.assertIsNotNone(m, f"{key} missing in:\n{out}")
        return m.group(1).strip()

    def commit_in(self, wt, name, text, msg):
        p = Path(wt) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "-m", msg)
        return git(wt, "rev-parse", "HEAD").stdout.strip()

    def report(self, wt, text="did the thing\n"):
        (Path(wt) / ".gauntlet" / "report.md").write_text(text)

    def handoff(self, slug, stage, *extra, check=False):
        return self.run_g("handoff", slug, stage, *extra, check=check)

    def handoff_twice(self, slug, stage, *extra):
        first = self.handoff(slug, stage, *extra)
        self.assertEqual(first.returncode, 4, first.stdout + first.stderr)
        self.assertIn("AUDIT_REQUIRED", first.stdout)
        second = self.handoff(slug, stage, *extra)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        return second

    # -- start -------------------------------------------------------------------

    def test_start_creates_run_branch_and_first_handoff(self):
        out = self.start().stdout
        self.assertIn("RUN:", out)
        self.assertEqual(self.field(out, "BRANCH"), "gauntlet/demo")
        self.assertIn("specifier,coder,cleaner,hardener", self.field(out, "STAGES"))
        self.assertEqual(git(self.repo, "rev-parse", "gauntlet/demo").stdout.strip(), self.base)
        h = self.repo / ".gauntlet/runs/demo/handoffs/00_human_to_specifier.handoff"
        text = h.read_text()
        self.assertIn("from: human\nto: specifier\n", text)
        self.assertTrue(text.endswith("As a user I want a thing\n"))
        # runtime state never enters git
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, "")

    def test_start_with_qa_and_custom_stages(self):
        out = self.start(slug="two", stages="coder,cleaner", story="x").stdout
        self.assertEqual(self.field(out, "STAGES"), "coder,cleaner")
        out = self.run_g("start", "three", "--story", "-", "--qa", stdin="x").stdout
        self.assertTrue(self.field(out, "STAGES").endswith(",qa"))

    def test_start_refuses_bad_slug_duplicate_and_missing_story(self):
        p = self.run_g("start", "Bad_Slug", "--story", "-", stdin="x", check=False)
        self.assertEqual(p.returncode, 2)
        self.start()
        p = self.start(check=False) if False else self.run_g("start", "demo", "--story", "-", stdin="x", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("already exists", p.stderr)
        p = self.run_g("start", "nostory", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("story is required", p.stderr)

    def test_start_refuses_without_ignored_state_or_tracked_gates(self):
        (self.repo / ".gitignore").write_text(".crap/\n")
        git(self.repo, "commit", "-qam", "drop ignore")
        p = self.run_g("start", "x", "--story", "-", stdin="s", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn(".gauntlet/", p.stderr)
        (self.repo / ".gitignore").write_text(".crap/\n.gauntlet/\n")
        git(self.repo, "rm", "-rq", "scripts/gauntlet/crap-gate.sh")
        git(self.repo, "commit", "-qam", "untrack gate")
        # the script itself is still tracked, only the gate is gone
        p = self.run_g("start", "x", "--story", "-", stdin="s", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("not committed", p.stderr)
        p = self.run_g("start", "x", "--story", "-", "--allow-untracked-gates", stdin="s", check=False)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_start_warns_on_dirty_checkout(self):
        (self.repo / "README.md").write_text("dirty\n")
        p = self.start()
        self.assertIn("uncommitted changes", p.stderr)

    # -- stage -------------------------------------------------------------------

    def test_stage_creates_detached_worktree_and_prints_task(self):
        self.start()
        out = self.run_g("stage", "demo", "specifier").stdout
        self.assertTrue(out.startswith("TASK:"))
        self.assertEqual(self.field(out, "FROM"), "human")
        self.assertEqual(self.field(out, "COMMIT"), self.base)
        wt = self.field(out, "WORKTREE")
        self.assertTrue(Path(wt, "README.md").exists())
        self.assertTrue(Path(wt, "scripts/gauntlet/crap-gate.sh").exists())
        self.assertTrue(Path(wt, ".gauntlet/tmp").is_dir())
        self.assertEqual(git(wt, "rev-parse", "HEAD").stdout.strip(), self.base)
        self.assertEqual(git(wt, "symbolic-ref", "-q", "HEAD", check=False).returncode, 1)  # detached
        self.assertIn("As a user I want a thing", out.split("PAYLOAD:")[1])
        h = (self.repo / ".gauntlet/runs/demo/handoffs/00_human_to_specifier.handoff").read_text()
        self.assertIn("dequeued_at: ", h)
        # second call resumes rather than failing
        out2 = self.run_g("stage", "demo", "specifier").stdout
        self.assertTrue(out2.startswith("RESUME:"))

    def test_stage_no_task_for_later_stage(self):
        self.start()
        p = self.run_g("stage", "demo", "coder", check=False)
        self.assertEqual(p.returncode, 3)
        self.assertIn("NO_TASK", p.stdout)
        p = self.run_g("stage", "demo", "nope", check=False)
        self.assertEqual(p.returncode, 2)

    # -- handoff refusals ---------------------------------------------------------

    def test_handoff_refuses_uncommitted(self):
        self.start()
        wt = self.field(self.run_g("stage", "demo", "specifier").stdout, "WORKTREE")
        Path(wt, "features/demo.feature").parent.mkdir()
        Path(wt, "features/demo.feature").write_text("Feature: demo\n")
        self.report(wt)
        p = self.handoff("demo", "specifier")
        self.assertEqual(p.returncode, 1)
        self.assertIn("uncommitted", p.stderr)
        self.assertIn("features/demo.feature", p.stderr)

    def test_handoff_refuses_missing_byline(self):
        self.start()
        wt = self.field(self.run_g("stage", "demo", "specifier").stdout, "WORKTREE")
        self.commit_in(wt, "features/demo.feature", "Feature: demo\n", "spec: demo")
        self.report(wt)
        p = self.handoff("demo", "specifier")
        self.assertEqual(p.returncode, 1)
        self.assertIn("By specifier.", p.stderr)
        git(wt, "commit", "-q", "--amend", "-m", "spec: demo\n\nBy specifier.")
        p = self.handoff("demo", "specifier")
        self.assertEqual(p.returncode, 4)

    def test_handoff_refuses_non_descendant(self):
        self.start()
        wt = self.field(self.run_g("stage", "demo", "specifier").stdout, "WORKTREE")
        git(wt, "checkout", "-q", "--detach", "HEAD~0")
        # orphan commit that does not descend from base
        git(wt, "checkout", "-q", "--orphan", "tmp")
        git(wt, "commit", "-q", "--allow-empty", "-m", "orphan By specifier.")
        self.report(wt)
        git(wt, "add", "-A")  # report is ignored, nothing to add
        p = self.handoff("demo", "specifier")
        self.assertEqual(p.returncode, 1)
        self.assertIn("does not descend", p.stderr)

    def test_handoff_refuses_missing_report(self):
        self.start()
        wt = self.field(self.run_g("stage", "demo", "specifier").stdout, "WORKTREE")
        self.commit_in(wt, "features/demo.feature", "Feature: demo\n", "spec By specifier.")
        p = self.handoff("demo", "specifier")
        self.assertEqual(p.returncode, 1)
        self.assertIn("report missing", p.stderr)

    def test_handoff_requires_gate_for_coder_and_cleaner(self):
        self.start(stages="coder,cleaner")
        wt = self.field(self.run_g("stage", "demo", "coder").stdout, "WORKTREE")
        self.commit_in(wt, "src/a.txt", "a\n", "impl By coder.")
        self.report(wt)
        p = self.handoff("demo", "coder")
        self.assertEqual(p.returncode, 1)
        self.assertIn("must hand off with a gate", p.stderr)
        # env var form works too
        p = self.handoff("demo", "coder", env={"GAUNTLET_GATE_CODER": "true"}) if False else \
            sh([self.g, "handoff", "demo", "coder"], cwd=self.repo, check=False, env={"GAUNTLET_GATE_CODER": "true"})
        self.assertEqual(p.returncode, 4)

    def test_handoff_gate_failure_keeps_log(self):
        self.start(stages="coder")
        wt = self.field(self.run_g("stage", "demo", "coder").stdout, "WORKTREE")
        self.commit_in(wt, "src/a.txt", "a\n", "impl By coder.")
        self.report(wt)
        p = self.handoff("demo", "coder", "--gate", "echo boom; exit 7")
        self.assertEqual(p.returncode, 1)
        self.assertIn("GATE FAILED (exit 7)", p.stderr)
        logs = list((self.repo / ".gauntlet/runs/demo/gates").glob("*_coder.log"))
        self.assertEqual(len(logs), 1)
        self.assertIn("boom", logs[0].read_text())
        # the gate runs inside the worktree
        p = self.handoff("demo", "coder", "--gate", "test -f src/a.txt && test \"$(pwd)\" = " + wt)
        self.assertEqual(p.returncode, 4, p.stderr)

    def test_coder_may_not_edit_the_contract(self):
        self.start(stages="specifier,coder")
        wt = self.field(self.run_g("stage", "demo", "specifier").stdout, "WORKTREE")
        self.commit_in(wt, "features/demo.feature", "Feature: demo\n", "spec By specifier.")
        self.report(wt, "spec written\n")
        self.handoff_twice("demo", "specifier")
        wt2 = self.field(self.run_g("stage", "demo", "coder").stdout, "WORKTREE")
        self.commit_in(wt2, "features/demo.feature", "Feature: changed\n", "cheat By coder.")
        self.report(wt2)
        p = self.handoff("demo", "coder", "--gate", "true")
        self.assertEqual(p.returncode, 1)
        self.assertIn("edited the contract", p.stderr)

    # -- audit gate ----------------------------------------------------------------

    def test_audit_restarts_when_candidate_changes(self):
        self.start(stages="specifier")
        wt = self.field(self.run_g("stage", "demo", "specifier").stdout, "WORKTREE")
        self.commit_in(wt, "features/demo.feature", "Feature: demo\n", "spec By specifier.")
        self.report(wt)
        p = self.handoff("demo", "specifier")
        self.assertEqual(p.returncode, 4)
        self.assertIn("user-observable", p.stdout)  # specifier checklist
        self.commit_in(wt, "features/demo.qa.md", "1. do\n", "qa By specifier.")
        p = self.handoff("demo", "specifier")
        self.assertEqual(p.returncode, 4, "changed HEAD must re-trigger the audit")
        p = self.handoff("demo", "specifier")
        self.assertEqual(p.returncode, 0)

    # -- the full walk ----------------------------------------------------------------

    def test_full_pipeline_to_human(self):
        self.start(stages="specifier,coder,cleaner")
        # specifier
        wt = self.field(self.run_g("stage", "demo", "specifier").stdout, "WORKTREE")
        c1 = self.commit_in(wt, "features/demo.feature", "Feature: demo\n", "spec By specifier.")
        self.report(wt, "wrote features/demo.feature\n")
        out = self.handoff_twice("demo", "specifier").stdout
        self.assertIn("NEXT:", out)
        self.assertIn("stage demo coder", out)
        self.assertEqual(git(self.repo, "rev-parse", "gauntlet/demo").stdout.strip(), c1)
        h1 = self.repo / ".gauntlet/runs/demo/handoffs/01_specifier_to_coder.handoff"
        self.assertTrue(h1.exists())
        self.assertIn("wrote features/demo.feature", h1.read_text())
        self.assertIn("completed_at: ", (self.repo / ".gauntlet/runs/demo/handoffs/00_human_to_specifier.handoff").read_text())
        # specifier is done: stage again says NO_TASK
        self.assertEqual(self.run_g("stage", "demo", "specifier", check=False).returncode, 3)
        # coder starts from the specifier's commit and sees its file
        out = self.run_g("stage", "demo", "coder").stdout
        self.assertEqual(self.field(out, "COMMIT"), c1)
        self.assertEqual(self.field(out, "FROM"), "specifier")
        self.assertIn("wrote features/demo.feature", out)
        wt2 = self.field(out, "WORKTREE")
        self.assertTrue(Path(wt2, "features/demo.feature").exists())
        c2 = self.commit_in(wt2, "src/a.txt", "a\n", "impl By coder.")
        self.report(wt2, "impl + tests\n")
        out = self.handoff_twice("demo", "coder", "--gate", "true").stdout
        self.assertIn("gate: true", (self.repo / ".gauntlet/runs/demo/handoffs/02_coder_to_cleaner.handoff").read_text())
        # cleaner: no code change is still a valid forward
        out = self.run_g("stage", "demo", "cleaner").stdout
        wt3 = self.field(out, "WORKTREE")
        self.assertEqual(self.field(out, "COMMIT"), c2)
        self.report(wt3, "already clean\n")
        out = self.handoff_twice("demo", "cleaner", "--gate", "true").stdout
        self.assertIn("DONE:", out)
        self.assertIn("gauntlet/demo", out)
        h3 = self.repo / ".gauntlet/runs/demo/handoffs/03_cleaner_to_human.handoff"
        self.assertIn("to: human", h3.read_text())
        self.assertEqual(git(self.repo, "rev-parse", "gauntlet/demo").stdout.strip(), c2)
        # the developer's checkout never moved
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout.strip(), self.base)
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, "")
        # status shows the chain and a review hint
        st = self.run_g("status", "demo").stdout
        self.assertIn("specifier -> coder", st)
        self.assertIn("cleaner -> human", st)
        self.assertIn("awaiting review", st)
        self.assertIn("finish demo", st)
        # finish keeps branch + handoffs, purge removes both
        out = self.run_g("finish", "demo").stdout
        self.assertIn("KEPT", out)
        self.assertFalse(Path(wt2).exists())
        self.assertEqual(git(self.repo, "rev-parse", "gauntlet/demo").stdout.strip(), c2)
        self.assertIn("demo", self.run_g("list").stdout)
        self.run_g("finish", "demo", "--purge")
        self.assertNotEqual(git(self.repo, "rev-parse", "--verify", "gauntlet/demo", check=False).returncode, 0)
        self.assertFalse((self.repo / ".gauntlet/runs/demo").exists())
        self.assertEqual(git(self.repo, "worktree", "list").stdout.count("\n"), 1)

    def test_handoff_from_inside_worktree_copy_of_script(self):
        """The stage may call the copy of the script inside its own worktree."""
        self.start(stages="specifier")
        wt = self.field(self.run_g("stage", "demo", "specifier").stdout, "WORKTREE")
        self.commit_in(wt, "features/demo.feature", "Feature: demo\n", "spec By specifier.")
        self.report(wt)
        inner = str(Path(wt, "scripts/gauntlet/gauntlet.sh"))
        p = sh([inner, "handoff", "demo", "specifier"], cwd=wt, check=False)
        self.assertEqual(p.returncode, 4, p.stdout + p.stderr)
        p = sh([inner, "handoff", "demo", "specifier"], cwd=wt, check=False)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue((self.repo / ".gauntlet/runs/demo/handoffs/01_specifier_to_human.handoff").exists())

    def test_retry_saves_attempt_and_restarts(self):
        self.start(stages="specifier")
        wt = self.field(self.run_g("stage", "demo", "specifier").stdout, "WORKTREE")
        bad = self.commit_in(wt, "features/demo.feature", "garbage\n", "bad By specifier.")
        out = self.run_g("stage", "demo", "specifier", "--retry").stdout
        self.assertIn("RETRY: previous attempt saved as refs/gauntlet/demo/specifier/attempt-1", out)
        self.assertEqual(self.field(out, "COMMIT"), self.base)
        self.assertEqual(git(self.repo, "rev-parse", "refs/gauntlet/demo/specifier/attempt-1").stdout.strip(), bad)
        wt = self.field(out, "WORKTREE")
        self.assertFalse(Path(wt, "features/demo.feature").exists())
        self.assertEqual(git(wt, "rev-parse", "HEAD").stdout.strip(), self.base)

    # -- architect, approval, premise (0.5.0) -------------------------------------------

    def test_architect_goes_after_cleaner_and_needs_a_gate(self):
        out = self.run_g("start", "arch", "--story", "-", "--architect", "--qa", stdin="x").stdout
        self.assertEqual(self.field(out, "STAGES"), "specifier,coder,cleaner,architect,hardener,qa")
        p = self.run_g("start", "noclean", "--story", "-", "--stages", "coder", "--architect", stdin="x", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("after the cleaner", p.stderr)
        self.start(stages="architect")
        wt = self.field(self.run_g("stage", "demo", "architect").stdout, "WORKTREE")
        self.report(wt)
        p = self.handoff("demo", "architect")
        self.assertEqual(p.returncode, 1)
        self.assertIn("must hand off with a gate", p.stderr)
        p = self.handoff("demo", "architect", "--gate", "true")
        self.assertEqual(p.returncode, 4)
        self.assertIn("IO-near", p.stdout)  # architect checklist

    def test_stage_prints_run_base(self):
        self.start()
        out = self.run_g("stage", "demo", "specifier").stdout
        self.assertEqual(self.field(out, "RUN_BASE"), self.base)

    def test_approve_spec_waits_for_a_human(self):
        out = self.run_g("start", "demo", "--story", "-", "--stages", "specifier,coder", "--approve-spec", stdin="story").stdout
        self.assertIn("APPROVAL:", out)
        wt = self.field(self.run_g("stage", "demo", "specifier").stdout, "WORKTREE")
        c1 = self.commit_in(wt, "features/demo.feature", "Feature: demo\n", "spec By specifier.")
        self.report(wt, "spec v1\n")
        out = self.handoff_twice("demo", "specifier").stdout
        self.assertIn("AWAITING_APPROVAL", out)
        self.assertIn("features/demo.feature", out)
        self.assertNotIn("NEXT:", out)
        h = self.repo / ".gauntlet/runs/demo/handoffs/01_specifier_to_coder.handoff"
        self.assertIn("approval: pending", h.read_text())
        p = self.run_g("stage", "demo", "coder", check=False)
        self.assertEqual(p.returncode, 5)
        self.assertIn("AWAITING_APPROVAL", p.stdout)
        st = self.run_g("status", "demo").stdout
        self.assertIn("awaiting approval", st)
        self.assertIn("approve demo", st)
        self.assertEqual(git(self.repo, "rev-parse", "gauntlet/demo").stdout.strip(), c1)
        # reject: feedback reaches the specifier, the branch goes back, the handoff leaves the chain
        p = self.run_g("reject", "demo", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("needs feedback", p.stderr)
        out = self.run_g("reject", "demo", "--note", "-", stdin="Cover the empty list.").stdout
        self.assertIn("REJECTED", out)
        self.assertFalse(h.exists())
        self.assertEqual(len(list((self.repo / ".gauntlet/runs/demo/handoffs/rejected").glob("*.handoff"))), 1)
        self.assertEqual(git(self.repo, "rev-parse", "gauntlet/demo").stdout.strip(), self.base)
        out = self.run_g("stage", "demo", "specifier").stdout
        self.assertTrue(out.startswith("RESUME:"))
        payload = out.split("PAYLOAD:")[1]
        self.assertIn("story", payload)
        self.assertIn("## Review feedback", payload)
        self.assertIn("Cover the empty list.", payload)
        c2 = self.commit_in(wt, "features/demo.feature", "Feature: demo\n# empty list\n", "spec v2 By specifier.")
        self.report(wt, "spec v2\n")
        self.assertIn("AWAITING_APPROVAL", self.handoff_twice("demo", "specifier").stdout)
        self.assertIn("spec v2", h.read_text())
        # approve: the coder may start from the approved commit
        out = self.run_g("approve", "demo").stdout
        self.assertIn("NEXT:", out)
        self.assertIn("approval: approved", h.read_text())
        self.assertIn("approved_at: ", h.read_text())
        out = self.run_g("stage", "demo", "coder").stdout
        self.assertEqual(self.field(out, "COMMIT"), c2)
        p = self.run_g("approve", "demo", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("nothing", p.stderr)

    def test_approve_spec_needs_a_specifier(self):
        p = self.run_g("start", "x", "--story", "-", "--stages", "coder", "--approve-spec", stdin="s", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("specifier", p.stderr)

    def test_repeated_gate_failure_asks_to_attack_the_premise(self):
        self.start(stages="coder")
        wt = self.field(self.run_g("stage", "demo", "coder").stdout, "WORKTREE")
        self.commit_in(wt, "src/a.txt", "a\n", "impl By coder.")
        self.report(wt)
        first = self.handoff("demo", "coder", "--gate", "false")
        self.assertEqual(first.returncode, 1)
        self.assertNotIn("ATTACK_THE_PREMISE", first.stderr)
        second = self.handoff("demo", "coder", "--gate", "false")
        self.assertEqual(second.returncode, 1)
        self.assertIn("ATTACK_THE_PREMISE", second.stderr)
        self.assertIn("2 times in a row", second.stderr)
        # a pass resets the streak
        self.assertEqual(self.handoff("demo", "coder", "--gate", "true").returncode, 4)
        again = self.handoff("demo", "coder", "--gate", "false")
        self.assertNotIn("ATTACK_THE_PREMISE", again.stderr)

    def test_finish_refuses_dirty_worktree_without_force(self):
        self.start(stages="specifier")
        wt = self.field(self.run_g("stage", "demo", "specifier").stdout, "WORKTREE")
        Path(wt, "junk.txt").write_text("x")
        p = self.run_g("finish", "demo", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("uncommitted", p.stderr)
        self.run_g("finish", "demo", "--force")
        self.assertFalse(Path(wt).exists())


if __name__ == "__main__":
    unittest.main(verbosity=1)
