---
description: Run a story through the agent gauntlet (specify → code → clean → harden)
---

Run this story through the gauntlet pipeline: $ARGUMENTS

Execute the stages **sequentially** - each stage's output is the next stage's input. Use the Agent tool with the named subagent for each stage; give every stage a fresh context (that's the point - born, do the task, die).

1. **specify** - launch the `specifier` subagent with the story text. It writes `features/<slug>.feature` + `features/<slug>.qa.md`. Wait for the file paths.
2. **code** - launch the `coder` subagent, pointing it at the .feature file. Wait for its report: changed files + green tests. If it reports the spec is unimplementable, stop and surface that to the user.
3. **clean** - launch the `cleaner` subagent with the list of changed modules/files. It must end with the CRAP gate (`scripts/gauntlet/crap-gate.sh <Module>` or `crap-gate.sh --lcov/--cobertura <coverage> <src>`) passing and tests green.
4. **harden** - launch the `hardener` subagent for the changed module(s). It must end with zero unjustified surviving mutants in the diff scope.
5. Report to the user: one summary per stage (spec scenarios, files changed, gate before/after, mutation score + waivers), total wall time, and anything a stage flagged for human judgment (design findings, waived mutants, spec ambiguities).

Rules:
- Do not skip a failing stage. If a stage cannot get to green, stop the pipeline and report exactly where and why.
- No commits, no pushes - the human reviews the working tree and decides.
- The `qa` subagent is phase 2 - run it only if the user explicitly asks for `/gauntlet ... --qa`.
