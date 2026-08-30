# agent-gauntlet

A multi-agent pipeline for feature development with **deterministic quality gates**, based on Robert C. Martin's (Uncle Bob) description of how he codes with agents ([interview, 2026](https://www.youtube.com/live/zcLPGC-tvgk)).

```
story ──▶ specifier ──▶ coder ──▶ cleaner ──▶ hardener ──▶ (qa: phase 2)
           Gherkin +     tests +    CRAP gate   mutation
           QA proc       impl       passes      score clean
```

The premise: agents treat prompt rules as vague suggestions and lose the middle of long instruction docs. Deterministic tools don't decay. So instead of steering with prose, each stage runs in a fresh context against a hard gate — complexity checker, coverage floor, mutation testing — and loops until the numbers pass.

## Install

**Any agent (open skill standard):**

```
npx skills add n0an/agent-gauntlet
```

**Claude Code (plugin — adds the `/gauntlet` command + subagents):**

```
/plugin marketplace add n0an/agent-gauntlet
/plugin install agent-gauntlet@agent-gauntlet
```

Then run a story:

```
/gauntlet Add a setting to auto-delete items older than 30 days
```

Without Claude Code, follow `skills/agent-gauntlet/SKILL.md` — the stage prompts in `agents/` work as standalone system prompts in any harness that can run staged sessions.

## What's in the box

- `skills/agent-gauntlet/SKILL.md` — the portable workflow: pipeline, stage contracts, gates, setup
- `skills/agent-gauntlet/scripts/` — Swift/SPM reference gates: `crap-gate.sh` (SwiftLint complexity + llvm-cov coverage floor), `swiftlint-gauntlet.yml`, `muter.conf.template.yml` (mutation testing)
- `agents/` — full stage prompts: `specifier`, `coder`, `cleaner`, `hardener`, `qa`
- `commands/gauntlet.md` — the `/gauntlet` orchestrator command for Claude Code

The gate scripts are Swift-first (that's where this was battle-tested), but the gate *shape* is stack-agnostic — SKILL.md lists equivalents for JS/TS, Python, JVM, and Rust.

## Philosophy, compressed

- Impose **values, not rituals**: coverage and complexity numbers, not TDD choreography.
- Specs are throwaway scaffolding; **code is the only source of truth**.
- Fresh context per stage — no trajectory contamination between stages.
- Zero unjustified surviving mutants: coverage proves tests ran the code, mutation testing proves they'd notice if it broke.

## License

MIT
