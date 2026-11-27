# The handoff protocol

Every stage of the gauntlet works in **its own git worktree** and passes work on through a **handoff file**, never through chat. `scripts/gauntlet/gauntlet.sh` is the whole runtime: Bash 3.2 + git, no daemon, with a Python 3.8+ stdlib helper for mutation evidence. This document is the contract it enforces.

The shape follows Uncle Bob's [swarm-forge](https://github.com/unclebob/swarm-forge) handoff protocol, reduced to what a strictly sequential, single-story pipeline needs: no mail daemon, no batch mode, no back-propagation. What survived is the part that fixes real agent failures - durable handoff files, commit-first with a stage byline, one worktree per role, helper-printed task payloads, the audit gate that rejects the first "done", and (opt-in) the operator's approval of the spec before any code is written.

## Why

- **The developer's checkout is never touched.** Stages work on detached worktrees under `.gauntlet/runs/<slug>/worktrees/<stage>/`; the only thing the pipeline produces is a branch `gauntlet/<slug>`. The developer keeps working, uncommitted or not, and reviews a branch when the run ends.
- **Every stage boundary is a commit.** The next stage checks out exactly what the previous one committed. No "I think the coder left the files in this state"; `git diff base..head` per stage is the evidence, and a stage that went wrong is retried from its inbound commit.
- **The task is a file, not a memory.** A stage's payload is printed by the helper, taken verbatim from the previous stage's report. Fresh context per stage stays fresh: nothing arrives except the handoff and the tree.
- **The audit gate.** Agents declare completion too early. The first valid `handoff` call is refused on purpose with a stage-specific checklist; only the unchanged second call queues. Anything that changes between the calls (commit, report, gate command, mutation evidence) restarts the audit.

## Layout

```
<repo>/.gauntlet/                 gitignored; runtime state, never committed
└── runs/<slug>/
    ├── run.conf                  base_commit, base_branch, stages, created_at
    ├── handoffs/                 the chain, in order
    │   ├── 00_human_to_specifier.handoff
    │   ├── 01_specifier_to_coder.handoff
    │   ├── 02_coder_to_cleaner.handoff
    │   ├── 03_cleaner_to_hardener.handoff
    │   └── 04_hardener_to_human.handoff
    ├── gates/NN_<stage>.log      full output of each gate run
    ├── handoffs/rejected/        specs a human rejected (approve-spec runs), kept for the trail
    ├── gates/mutation/<digest>/  validated raw mutation evidence; retained by finish
    ├── gate_failures/<stage>     consecutive gate failures, for ATTACK_THE_PREMISE
    ├── audit_pending/<stage>     the candidate awaiting its second call
    └── worktrees/<stage>/        detached worktree per stage, removed by `finish`
        └── .gauntlet/            report.md (the stage's payload) + tmp/ scratch
```

Refs: branch `gauntlet/<slug>` (fast-forwarded on every handoff, ends at the last stage's commit) and `refs/gauntlet/<slug>/<stage>/attempt-N` (a retried stage's abandoned attempt, kept for inspection).

## Handoff file

Header block, blank line, body. The body is the previous stage's report, verbatim.

```
id: 20260910T091502Z_01_from_specifier
from: specifier
to: coder
task: auto-delete-30d
commit: 4f1c2e9...        what the receiver checks out
base: a91b0c3...          what the sender started from (diff: base..commit)
created_at: 2026-09-10T09:15:02Z
gate: swift test          (when a gate ran)
gate_status: pass
mutation_sha256: ...       hardener bundle digest
mutation_evidence: gates/mutation/<digest>
approval: pending         specifier handoff in an --approve-spec run; then approved
approved_at: ...          written by `approve`
dequeued_at: ...          written by `stage` when the receiver starts
completed_at: ...         written by `handoff` when the receiver hands off

<report body>
```

The first handoff comes from `human` and carries the story. The last goes `to: human` and carries the final report; nothing checks it out.

## Commands

```
gauntlet.sh start   <slug> --story <file>|- [--base <ref>] [--stages a,b,c] [--architect] [--qa] [--approve-spec]
gauntlet.sh stage   <slug> <stage> [--retry]
gauntlet.sh handoff <slug> <stage> [--gate "<cmd>"] [--report <file>] [--mutation <bundle>]
gauntlet.sh approve <slug>
gauntlet.sh reject  <slug> --note <file>|-
gauntlet.sh status  <slug>
gauntlet.sh finish  <slug> [--force] [--purge]
gauntlet.sh list
```

Exit codes: 0 ok, 1 refused (fix and rerun), 2 usage or setup error, 3 `NO_TASK`, 4 `AUDIT_REQUIRED`, 5 `AWAITING_APPROVAL`.

**start** creates the branch at `--base` (default `HEAD`), resolves the stage list (`--architect` inserts `architect` after `cleaner`, `--qa` appends `qa`, `--approve-spec` needs a `specifier`), writes `run.conf`, queues `00_human_to_<first>.handoff` with the story as body, prints `RUN:`, `BRANCH:`, `NEXT:`. Refuses when `.gauntlet/` is not gitignored, when the run or branch exists, when the slug is not `[a-z0-9-]`, and when `scripts/gauntlet/crap-gate.sh` is not committed at the base (worktrees only contain committed files, so untracked gates would vanish; `--allow-untracked-gates` overrides). Warns when the developer's checkout is dirty: those edits are invisible to the run.

**stage** finds the latest handoff addressed to the stage, creates the worktree at its `commit` (detached HEAD), writes `dequeued_at`, and prints:

```
TASK: <handoff path>         (RESUME: when the worktree already exists)
STAGE: coder
FROM: specifier
COMMIT: 4f1c2e9...
WORKTREE: /repo/.gauntlet/runs/auto-delete-30d/worktrees/coder
REPORT: <worktree>/.gauntlet/report.md
RUN_BASE: a91b0c3...         the story's base commit (dry-gate.sh --base, mutation scope)
HANDOFF: /repo/scripts/gauntlet/gauntlet.sh handoff auto-delete-30d coder
PAYLOAD:
<body of the handoff>
```

`NO_TASK` (exit 3) when nothing has been handed to that stage yet, or when it already completed. `AWAITING_APPROVAL` (exit 5) when its inbound handoff is a spec still waiting for a human. `--retry` saves the current worktree HEAD as `refs/gauntlet/<slug>/<stage>/attempt-N`, removes the worktree, clears the audit and `completed_at`, and starts the stage over from its inbound commit.

**handoff** is the enforcement point. In order, it refuses when:

1. no gate was given and the stage is in `GAUNTLET_REQUIRE_GATE` (default `coder,cleaner,architect,hardener`; `--gate` or `GAUNTLET_GATE_<STAGE>` supplies one); hardener always requires a gate regardless of this environment variable;
2. the worktree has uncommitted or untracked files (a forgotten `git add` is lost work);
3. HEAD does not descend from the inbound commit (no reset or rebase past what was received; zero new commits is fine - a stage with nothing to change still forwards);
4. any new commit lacks the byline `By <stage>.` in its message (fix with `git commit --amend`);
5. the stage is `coder` and the diff touches `features/*.feature` or `features/*.qa.md` (the contract belongs to the specifier);
6. the report is missing or empty (`<worktree>/.gauntlet/report.md`, or `--report <file>`);
7. the gate exits non-zero: it runs inside the worktree, its output is kept under `gates/`, the last lines are echoed. From the second consecutive failure of a stage's gate (`GAUNTLET_PREMISE_AFTER`, default 2) the refusal adds `ATTACK_THE_PREMISE`: write the premise the failed fixes shared in one sentence, check it, and back the fixes out if it is wrong instead of stacking another one (ub-mode's rule). A passing gate or `stage --retry` resets the count;
8. the gate moves HEAD or leaves nonignored uncommitted files;
9. hardener mutation evidence is missing, malformed, stale, incomplete, contains invalid counts/statuses or unjustified survivors. Validation is mandatory regardless of `GAUNTLET_REQUIRE_GATE`, and never reruns mutation testing. See [mutation-evidence.md](mutation-evidence.md) for capture commands, exact scope, waivers and trust limits. Default bundle: `<worktree>/.gauntlet/mutation`; override with `--mutation <bundle>`. Validated bytes are archived under `gates/mutation/<digest>/` and hashed into the audit candidate.

Then the audit: the first call that passes all checks prints `AUDIT_REQUIRED` with the stage's checklist and exits 4. The identical second call queues `NN_<stage>_to_<next>.handoff` (report as body, `gate`/`gate_status` headers when a gate ran), stamps `completed_at` on the inbound handoff, fast-forwards `gauntlet/<slug>`, and prints `HANDOFF:` and `NEXT: … stage <slug> <next>`, `AWAITING_APPROVAL:` with the spec files when the run waits for a human, or `DONE:` with the review commands when the next receiver is `human`. It also warns when the main checkout changed during the stage, in case someone edited there by mistake.

The stage may run the copy of `gauntlet.sh` inside its own worktree (`scripts/gauntlet/gauntlet.sh`); both copies resolve the main checkout through `git rev-parse --git-common-dir` and operate on the same run.

**approve** (runs started with `--approve-spec`) marks the specifier's pending handoff `approval: approved`; the next stage may start. **reject --note** moves it to `handoffs/rejected/`, appends `## Review feedback` with the note to the specifier's inbound handoff, reopens that handoff and resets `gauntlet/<slug>` to the commit the specifier started from. The specifier's `stage` call resumes in its worktree with the feedback in its payload.

**status** lists the chain with each handoff's state (queued, awaiting approval, in process, completed, awaiting review), the diff span per stage, the worktrees and their uncommitted counts, and the next command. An orchestrator resuming after a crash reads this and continues.

**finish** removes the worktrees (refusing on uncommitted changes unless `--force`) and keeps the branch and the handoff files as the audit trail. `--purge` deletes the branch, the attempt refs and the run directory.

## What a stage does

Every stage prompt carries the same block:

1. Run `scripts/gauntlet/gauntlet.sh stage <slug> <stage>` and work **only** in the printed `WORKTREE`. Use only the task information the helper prints; do not go looking for the story elsewhere.
2. Scratch files go in `<worktree>/.gauntlet/tmp/` (gitignored), never `/tmp` and never the main checkout.
3. Commit the work in the worktree; every message ends with `By <stage>.`. Small commits are fine. Never push.
4. Write the final report to `<worktree>/.gauntlet/report.md`: what the next stage needs, plus anything for the human.
5. Run the printed `HANDOFF:` command with the stage's gate. Expect `AUDIT_REQUIRED` once: actually re-check the list, fix what it finds, commit, and run the exact same command again.

The gate per stage: `coder`, `cleaner` and `architect` must pass a gate (tests; CRAP and DRY for cleaner and architect); `hardener` must pass regular tests **and** captured mutation-evidence validation; `qa` may supply a gate; `specifier` has none. Hardener `stage` also prints `MUTATION_BASE:` (the original run base) and `MUTATION:` (default bundle path). Mutation prose alone is never sufficient.

## Retrying and resuming

A stage that fails its gate keeps looping in its worktree; `handoff` is cheap to rerun. A stage that ends up in a bad state is restarted with `stage --retry`, which preserves the failed attempt under `refs/gauntlet/…/attempt-N`. An orchestrator that lost its context runs `status` and follows `NEXT:`. Nothing in the protocol depends on the orchestrator's memory.

## Cost

Each worktree is a full checkout with its own build directory, so a stage pays a cold build and, for the CRAP gate, its own `.crap/venv`. That is the price of isolation; on an SPM module it is seconds, on an Xcode app it is a minute. Runs are meant to be short-lived: `finish` as soon as the branch is reviewed.
