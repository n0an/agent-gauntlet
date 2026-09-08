---
name: agent-gauntlet
description: Multi-stage agent pipeline for feature development with deterministic quality gates - a specifier writes Gherkin acceptance criteria, a coder implements to green tests, a cleaner refactors until a complexity+coverage gate passes, a hardener kills surviving mutants via mutation testing. Use when implementing a user story with verifiable quality, when asked to "run the gauntlet", or when setting up quality gates for agent-written code.
license: MIT
metadata:
  author: Anton Novoselov
  version: "0.1"
---

# The Agent Gauntlet

Uncle Bob's multi-agent methodology, as a portable skill. Core idea: **don't stuff quality rules into prompts - wrap the agent in deterministic gates.** Agents treat written rules as vague suggestions and forget the middle of long instructions; tools don't decay. Put the agent in a loop against a checker until the numbers pass.

## The pipeline

```
story ──▶ specifier ──▶ coder ──▶ cleaner ──▶ hardener ──▶ (qa: phase 2)
           Gherkin +     tests +    CRAP gate   mutation
           QA proc       impl       passes      score clean
```

Each stage runs in a **fresh context** ("born, do the task, die") - this is deliberate. Handoff artifacts are files, not chat: `features/<slug>.feature` (Gherkin) and `features/<slug>.qa.md` (QA procedure) are the contract; the git diff is the payload. A fresh context per stage means no trajectory contamination from the previous stage's struggles.

## Stage contracts

Run each stage as a separate subagent/session. Full stage prompts live in `stages/` next to this file (`specifier.md`, `coder.md`, `cleaner.md`, `hardener.md`, `qa.md`) - use them as the stage's system prompt, or read them and follow them directly if your harness has no subagents. Summary:

1. **specifier** - story text → `features/<slug>.feature` (3-7 Given/When/Then scenarios, user-observable only, no implementation terms) + `features/<slug>.qa.md` (numbered manual QA steps). Never writes code.
2. **coder** - feature file → unit tests + implementation until green. May not edit the feature file; if the spec is unimplementable, it stops and reports. No refactoring of surrounding code.
3. **cleaner** - changed files → refactor until the complexity+coverage gate passes. Behavior frozen: structure changes only, tests stay green, assertions never weakened.
4. **hardener** - changed modules → mutation testing scoped to the diff; write/strengthen tests until zero unjustified surviving mutants. Never weakens production code; waivers require one-line justification each.
5. **qa** (phase 2, optional) - QA procedure → executable UI check with screenshot evidence, PASS/FAIL per scenario.

Pipeline rules: stages run sequentially; a failing stage stops the pipeline (no skipping); nothing commits or pushes - the human reviews the final working tree.

## The deterministic gates

| Gate | Tool (Swift reference) | Stage | Threshold |
|---|---|---|---|
| Tests green | `swift test` / project test cmd | coder | 100% pass |
| Cyclomatic complexity | SwiftLint (`swiftlint-gauntlet.yml`) | cleaner | warn 6, fail 8 |
| Line coverage | llvm-cov via `crap-gate.sh` | cleaner | floor 70% (tune per module) |
| Mutation score | muter, diff-scoped | hardener | zero unjustified survivors |

Thresholds are Uncle Bob's agent-calibrated values: agents handle more complexity than humans (perfect short-term memory), so the complexity gate warns at 6 and hard-fails at 8. Adjust *thresholds* for agents, keep *values*; don't impose human *disciplines* (no strict TDD choreography).

### Other stacks

The gate concept is stack-agnostic; swap tools:

- Complexity: ESLint `complexity` rule, ruff/radon (Python), detekt (Kotlin), clippy (Rust)
- Coverage: c8/istanbul, coverage.py, JaCoCo, cargo-llvm-cov
- Mutation: Stryker (JS/TS/C#), mutmut (Python), PIT (JVM), cargo-mutants (Rust)

Keep the shape: one script, hard exit code, run in a loop until green.

## Setup (Swift/SPM reference implementation)

1. Copy `scripts/` from this skill into the target project as `scripts/gauntlet/` (the gate script expects to live at `<repo-root>/scripts/gauntlet/`).
2. Install tools on the macOS host: `brew install swiftlint` and `brew install muter-mutation-testing/formulae/muter` (Xcode toolchain assumed).
3. Gate a module: `scripts/gauntlet/crap-gate.sh <ModuleName>` - env overrides: `GAUNTLET_MODULES_DIR` (default `Modules`), `GAUNTLET_COV_FLOOR` (default 70).
4. Mutation config: copy `muter.conf.template.yml` into the module as `muter.conf.yml`; inner loop uses `muter --files-to-mutate <changed files>`.

## Practical notes

- Keep stories small (one story, 3-7 scenarios). Cost of change is ~zero; iterate instead of plan-maxing.
- Specs are **throwaway scaffolding**, not documentation: the feature file lives for one story cycle; the code is the only source of truth. Don't build a spec↔code sync habit - it never pays off.
- Prefer running the loop in fast, host-testable modules (SPM packages, workspace packages): mutation testing rebuilds per mutant, so test-loop speed decides whether the hardener is affordable.
- In Claude Code with this repo installed as a plugin, the whole pipeline is one command: `/gauntlet <story text>` (add `--qa` for phase 2).
