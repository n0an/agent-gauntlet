<h1 align="center">Agent Gauntlet</h1>

<p align="center">
    <img src="https://img.shields.io/badge/pipeline-5%20stages-2d7ff9.svg" alt="5 stages" />
    <img src="https://img.shields.io/badge/gates-deterministic-5cb85c.svg" alt="Deterministic gates" />
    <img src="https://img.shields.io/badge/reference%20gates-Swift%20%2F%20SPM-F05138.svg" alt="Swift / SPM reference gates" />
    <img src="https://img.shields.io/badge/version-0.1.0-blueviolet.svg" alt="Version 0.1.0" />
    <img src="https://img.shields.io/badge/license-MIT-lightgrey.svg" alt="MIT License" />
    <a href="https://agentskills.io/home">
        <img src="https://img.shields.io/badge/Agent%20Skills-Compatible-purple.svg" alt="Agent Skills Compatible" />
    </a>
</p>

> **⚙️ Don't stuff quality rules into prompts - wrap the agent in deterministic gates.** Based on Robert C. Martin's (Uncle Bob) description of how he codes with agents ([interview, 2026](https://www.youtube.com/live/zcLPGC-tvgk)).

An agent skill that helps AI coding agents like Claude Code, Codex, Cursor, and Gemini take a user story through a staged pipeline - specify, code, clean, harden - where every stage runs in a fresh context and loops against a hard gate (cyclomatic complexity, coverage floor, mutation score) until the numbers pass.

It uses the [Agent Skills](https://agentskills.io/home) format, so it works smoothly with Claude Code, Codex, Gemini, Cursor, and more.

```
story ──▶ specifier ──▶ coder ──▶ cleaner ──▶ hardener ──▶ (qa: phase 2)
           Gherkin +     tests +    CRAP gate   mutation
           QA proc       impl       passes      score clean
```

The premise: agents treat prompt rules as vague suggestions and lose the middle of long instruction docs. Deterministic tools don't decay. So instead of steering with prose, each stage runs against a checker that exits non-zero, and loops until it exits zero.


## The stages

| Stage | What it does |
|---|---|
| `specifier` | Story text to `features/<slug>.feature` (3-7 Given/When/Then scenarios, user-observable only, no implementation terms) plus `features/<slug>.qa.md`, a numbered manual QA procedure. Never writes code. |
| `coder` | Feature file to unit tests plus implementation until green. May not edit the feature file; if the spec is unimplementable it stops and reports. No refactoring of surrounding code. |
| `cleaner` | Refactors the changed files until the complexity + coverage gate passes. Behavior is frozen: structure changes only, tests stay green, assertions are never weakened. |
| `hardener` | Mutation testing scoped to the diff. Writes and strengthens tests until zero unjustified surviving mutants. Never weakens production code; every waiver carries a one-line justification. |
| `qa` (phase 2) | Compiles the QA procedure into an executable UI check and runs it, with a screenshot per verification step and a PASS/FAIL verdict per scenario. Opt-in. |

Stages run sequentially, each as a separate subagent or session. Handoff artifacts are files, not chat: the feature file is the contract, the git diff is the payload. A failing stage stops the pipeline, and nothing is committed or pushed - the human reviews the final working tree.


## What It Covers

- **The pipeline** - the five stage contracts, what each stage may and may not touch, the file-based handoff, and why every stage gets a fresh context ("born, do the task, die") instead of one long session that accumulates trajectory contamination
- **The deterministic gates** - tests green (coder), cyclomatic complexity plus a line-coverage floor (cleaner), and a diff-scoped mutation score (hardener), each a script with a hard exit code rather than a sentence in a prompt
- **Agent-calibrated thresholds** - Uncle Bob's values for agents rather than humans: complexity warns at 6 and hard-fails at 8, coverage floors at 70% per module, zero unjustified surviving mutants. Adjust the *thresholds*, keep the *values*, and don't impose human *disciplines* such as strict TDD choreography
- **Swift/SPM reference gates** - `crap-gate.sh` (SwiftLint complexity plus llvm-cov coverage, pointing the cleaner at the least-covered files when it fails), `swiftlint-gauntlet.yml` (gauntlet-only thresholds, deliberately not a repo-wide config), and `muter.conf.template.yml` for mutation testing
- **Other stacks** - the gate shape is stack-agnostic, with named equivalents for JS/TS, Python, JVM, and Rust: ESLint/ruff/detekt/clippy for complexity, c8/coverage.py/JaCoCo/cargo-llvm-cov for coverage, Stryker/mutmut/PIT/cargo-mutants for mutation
- **Setup** - where the scripts live in the target project, the tools to install, the env overrides (`GAUNTLET_MODULES_DIR`, `GAUNTLET_COV_FLOOR`), and how to scope a mutation run to the story's diff so the inner loop stays affordable
- **The working philosophy** - keep stories small; specs are throwaway scaffolding and code is the only source of truth; run the loop in fast host-testable modules, because test-loop speed decides whether the hardener is affordable at all


## Installing

You can install this skill into Claude Code, Codex, Gemini, Cursor, and more by using `npx`:

```bash
npx skills add n0an/agent-gauntlet --skill agent-gauntlet
```

If you get the error `npx: command not found`, it means you don't currently have Node installed. You need to run this command to install Node through Homebrew:

```bash
brew install node
```

And if *that* fails it usually means you need to [install Homebrew](https://brew.sh) first.

When using `npx`, you can select exactly which agents you want to use during the installation. You can also select whether the skill should be installed just for one project, or whether it should be made available for all your projects.

### Alternative install methods

**Claude Code** (installs the plugin: the `/gauntlet` command plus the five stage subagents):

```bash
/plugin marketplace add n0an/skills
/plugin install agent-gauntlet@n0an-skills
```

**Gemini:**

```bash
gemini extensions install https://github.com/n0an/agent-gauntlet.git --consent
```

Alternatively, you can clone this whole repository and install it however you want.


## Using the Gauntlet

In Claude Code the whole pipeline is one command - hand it a story:

```bash
/gauntlet Add a setting to auto-delete items older than 30 days
```

Add `--qa` to run the optional phase-2 QA stage after the hardener:

```bash
/gauntlet Add a setting to auto-delete items older than 30 days --qa
```

In Codex you would use `$agent-gauntlet`. You can also trigger the skill using natural language:

> Run this story through the gauntlet.

> Set up deterministic quality gates for this module.

Outside Claude Code, follow `skills/agent-gauntlet/SKILL.md`: the stage prompts in `skills/agent-gauntlet/stages/` work as standalone system prompts in any harness that can run staged sessions, and the gates are plain shell scripts.

Before the first run, put the gates in the target project:

```bash
# from the installed skill folder (or a clone of this repo)
cp -R agent-gauntlet/scripts <target-repo>/scripts/gauntlet
brew install swiftlint
brew install muter-mutation-testing/formulae/muter

cd <target-repo> && scripts/gauntlet/crap-gate.sh <ModuleName>
```


## Why Use an Agent Skill for This?

Agents are good at making tests pass and bad at noticing that passing tests prove nothing. Told in a prompt to "keep complexity low and coverage high", they:

- Write tests that execute the code without asserting anything meaningful, so coverage looks healthy while the suite would not notice a flipped operator
- Follow the rules at the top of a long instruction doc and drop the ones in the middle, which is exactly where quality rules usually sit
- Drift from refactoring into behavior changes, then adjust the tests to match the new behavior
- Carry the previous task's failed attempts into the next one, so a messy implementation session poisons the cleanup session
- Report "done, all tests pass" against a suite that grew weaker over the course of the session

This skill:

- **Replaces prose rules with exit codes** - a complexity checker, a coverage floor, and a mutation run decide when a stage is finished, and the agent loops until they agree
- **Splits the work into stages with hard boundaries** - the coder may not touch the spec, the cleaner may not change behavior, the hardener may not weaken production code
- **Gives every stage a fresh context** so nothing carries over except the files on disk
- **Proves the tests would catch a regression** - coverage shows the tests ran the code, mutation testing shows they would fail if the code were wrong
- **Keeps the human in the loop where it matters** - no commits, no pushes, and design findings, waived mutants, and spec ambiguities get surfaced rather than silently resolved


## Repository layout

```
skills/agent-gauntlet/               the portable Agent Skills folder
├── SKILL.md                         the workflow: pipeline, stage contracts, gates, setup
├── stages/                          the five stage prompts, one copy each
│   ├── specifier.md  coder.md  cleaner.md  hardener.md  qa.md
├── scripts/                         Swift/SPM reference gates
│   ├── crap-gate.sh                     SwiftLint complexity + llvm-cov coverage floor
│   ├── swiftlint-gauntlet.yml           gauntlet-only complexity thresholds
│   └── muter.conf.template.yml          mutation testing config template
└── agents/openai.yaml               Codex interface metadata
commands/gauntlet.md                 the /gauntlet orchestrator command for Claude Code
.claude-plugin/plugin.json           the plugin manifest
```

Everything the skill needs lives inside `skills/agent-gauntlet/`, so a standalone [Agent Skills](https://agentskills.io/home) install is self-contained: `SKILL.md` addresses its files as `stages/...` and `scripts/...`, with no path reaching outside the skill folder.

The Claude Code plugin layer reuses those same files instead of copying them. `commands/gauntlet.md` provides the `/gauntlet` orchestrator, and the `agents` key in `.claude-plugin/plugin.json` lists the five files under `skills/agent-gauntlet/stages/`, so they load as subagents from the one place they exist. Editing a stage prompt updates the plugin and the portable skill at once.


## Contributing

Contributions are welcome - whether adding gates for another stack, sharpening the stage prompts, or fixing typos.

- Keep Markdown concise. There is a token cost to using skills, so respect the token budgets of users.
- Do not repeat things LLMs already know. Focus on the gate mechanics, thresholds, and the failure modes the pipeline exists to catch.
- Gates must stay deterministic: one script, one hard exit code, runnable in a loop.
- All work must be licensed under the MIT license.


## License

Available under the [MIT License](LICENSE), which permits commercial use, modification, distribution, and private use.
