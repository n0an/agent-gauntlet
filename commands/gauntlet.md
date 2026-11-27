---
description: Run a story through the agent gauntlet (specify → code → clean → [architect] → harden → [qa]), one git worktree per stage, handoff files between them
---

Run this story through the gauntlet pipeline: $ARGUMENTS

Flags the user may add to the story: `--architect` (structural review stage after the cleaner), `--qa` (UI verification stage at the end), `--approve-spec` (the user approves the Gherkin before any code is written). Pass them through to `start`.

The runtime is `scripts/gauntlet/gauntlet.sh` in this repo (if it is missing, copy the skill's `scripts/` folder to `scripts/gauntlet/`, add `.gauntlet/` to `.gitignore`, commit, then continue). Every stage works in its own detached git worktree and hands off through a file; the developer's checkout is never touched and the result is the branch `gauntlet/<slug>`. Protocol details: `skills/agent-gauntlet/references/handoff-protocol.md`.

1. **start** - pick a short kebab-case `<slug>` for the story, then:
   ```
   scripts/gauntlet/gauntlet.sh start <slug> --story - [--architect] [--qa] [--approve-spec] <<'EOF'
   <story text>
   EOF
   ```
   If it refuses (untracked gates, missing `.gauntlet/` ignore, existing run), fix that first. If it warns about uncommitted changes in the checkout, tell the user: the run starts from the last commit.
2. **stages, sequentially** - for each stage the script names in `NEXT:` (`specifier`, `coder`, `cleaner`, `architect` only with `--architect`, `hardener`, then `qa` only with `--qa`), launch the subagent of that name with the Agent tool in a **fresh context**, passing only: the slug, the stage name, and the instruction to begin with `scripts/gauntlet/gauntlet.sh stage <slug> <stage>`. Do not paste the story or the previous stage's output into the prompt; the helper prints the payload from the handoff file. Wait for the subagent to finish, then run `scripts/gauntlet/gauntlet.sh status <slug>` and follow its `NEXT:` line.
   - `NEXT: … handoff <slug> <stage>` means the stage ended without handing off: read its worktree and report, then either relaunch the same stage (it resumes in its worktree) or `stage <slug> <stage> --retry` to start it over.
   - `AWAITING_APPROVAL` (after the specifier, with `--approve-spec`): show the user the `.feature` and `.qa.md` files it lists, plus the specifier's assumptions and open questions, and wait. On approval run `gauntlet.sh approve <slug>` and continue. On requested changes run `gauntlet.sh reject <slug> --note -` with the user's feedback on stdin, then relaunch the specifier; it resumes in its worktree with the feedback in its payload.
   - A stage that reports the spec is unimplementable, a design finding, or a gate it cannot pass: stop the pipeline and surface that to the user with the stage's report.
3. **finish** - when status says the last handoff is `awaiting review`, report to the user: one summary per stage from the handoff bodies under `.gauntlet/runs/<slug>/handoffs/` (spec scenarios, files changed, CRAP and DRY gates before/after, CRAP waivers, structural moves, mutation score + waivers, QA verdicts), total wall time, anything a stage flagged for human judgment, and the review commands (`git log`/`git diff <base>..gauntlet/<slug>`). Do not run `finish`; the user reviews the branch first and cleans up with `scripts/gauntlet/gauntlet.sh finish <slug>`.

Rules:
- Do not skip a failing stage and do not do a stage's work yourself. If a stage cannot get to green, stop and report exactly where and why; the worktree and the gate logs (`.gauntlet/runs/<slug>/gates/`) are the evidence.
- Nothing is merged or pushed. The pipeline's only output is the `gauntlet/<slug>` branch; the user decides what happens to it.
- If your own context was reset mid-run, `scripts/gauntlet/gauntlet.sh status <slug>` (or `list`) tells you where to continue.
