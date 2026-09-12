# Hardener mutation evidence

The hardener must supply **both** a regular-test gate and a valid captured mutation bundle. `GAUNTLET_REQUIRE_GATE` cannot disable either requirement. `handoff` only parses/hashes saved files; it never reruns mutation testing. Python **3.8+**, standard library only, is required for capture and validation; the runtime shell remains Bash 3.2 compatible.

## JavaScript/TypeScript and language-neutral report capture

The shared gate accepts **Mutation Testing Report schema v1/v2**, not a Swift-specific score. This is the Stryker-family interchange format. `run-report` invokes a project-configured command, captures its fresh raw report, and binds it to the tested commit. It never imports an old report as a successful run.

For StrykerJS:

1. Install and pin `@stryker-mutator/core` and any chosen test-runner plugin in the target project; configure and verify `stryker.config.*` for its real tests. Copy the bundled scripts into `scripts/gauntlet/` as usual.
2. Copy `scripts/gauntlet/mutation-runner.template.json` to `mutation-runner.json`. Review its `include`/`exclude` patterns against the project's **production** files, including mixed-language changes. Commit the policy, Stryker config, dependencies/lockfile, sources and tests.
3. Run from the hardener worktree root:
   ```bash
   python3 scripts/gauntlet/mutation-evidence.py run-report \
     --base <MUTATION_BASE> --config mutation-runner.json
   ```
4. Strengthen tests for survivors and recapture after committing; then follow the same waiver and handoff steps as Swift below. Use the project's ordinary tests for `--gate`, e.g. `npm test`, not `swift test`.

Runner policy has exactly three fields: `include`, `exclude` (lists of Python `fnmatchcase` patterns against repository-relative paths), and `command` (argv, **not** a shell string). Here `*` spans `/`: `src/*.ts` includes nested TypeScript files. `{report}` is replaced by a fresh absolute report path, `{scope_file}` by a JSON array of changed source paths; both placeholders are mandatory. The command must use that scope and produce unmodified standard JSON. The bundled `stryker-runner.mjs` passes the scope to Stryker's programmatic API, sets a fresh JSON report path, disables incremental reuse, and allows survivors to reach the report (the gate rejects them). It rejects paths with glob metacharacters.

For another language, configure an actual mutation command that emits the same format, or implement a tested raw-output adapter. Stryker.NET/other emitters are format-compatible candidates, **not bundled or live-tested launchers**. No out-of-box claim is made for mutmut, PIT or cargo-mutants. Never hand-author scores or translate unknown outcomes to `Killed`.

The standard adapter requires exact file scope and source text, nonempty mutant lists, unique IDs, valid positions, and only `Killed`/`Survived` statuses. `NoCoverage`, `CompileError`, `RuntimeError`, `Timeout`, `Ignored`, `Pending` and unknown outcomes block completion; this is stricter than a tool's headline mutation score. Config, command receipt, scope, raw report and log hashes join commit/base/diff validation. The common waiver checker then enforces zero unjustified survivors.

## Swift: capture, repair, audit

1. In the printed hardener `WORKTREE`, configure each changed module with a **tracked** `muter.conf.yml`. Use `muter init` or the bundled SPM template; verify the test command actually runs the relevant tests. Commit all code, tests and configuration with `By hardener.` before the final mutation run.
2. Read the helper's `MUTATION_BASE:` (the run's original base, **not** the cleaner's inbound commit). From the worktree root:
   ```bash
   python3 scripts/gauntlet/mutation-evidence.py run-muter \
     --base <MUTATION_BASE> --module Modules/MyModule
   ```
   Omit `--module` for a root project; repeat it for disjoint module roots. The wrapper resolves `muter` from PATH, requires version `16`, records the executable SHA-256, and runs each module once using:
   ```text
   muter run --skip-update-check --skip-coverage --format json --output <fresh-raw-path> --files-to-mutate <comma-separated-module-relative-files>
   ```
   `--skip-coverage` prevents coverage-based skipping; it does not skip running the tests for mutants. No agent-supplied score summary is accepted. The JSON reporter's raw results, console output, config and invocation are captured automatically.
3. Read the capture summary and raw `raw-N.json` files. Strengthen tests for survivors; after any new commit, capture again. Each attempt needs a fresh output directory: e.g. `--output .gauntlet/mutation-final`. Failed/incomplete captures stay on disk for diagnosis and cannot pass handoff. Do not relabel old evidence with a new SHA.
4. Only for genuinely equivalent or meaningless telemetry mutants, put narrow waivers in the bundle's `waivers.json` (default `[]`):
   ```json
   [{"id":"<survivor_ids entry>","category":"equivalent","reason":"<why this exact mutation cannot alter behavior>","reviewed_by":"<reviewer or review reference>"}]
   ```
   IDs are derived from repository path, position, operator and snapshot. They must name unique **surviving** mutants in this exact bundle. Categories: `equivalent` or `telemetry`. Nonblank reasoning and review attribution are mandatory; audit the substance, not just the presence of strings. Never waive a timeout, build error, skipped/uncovered result, empty scope or zero mutants.
5. Write `.gauntlet/report.md` with before/after scores, killed counts, waiver reasoning and changed tests. Then:
   ```bash
   scripts/gauntlet/gauntlet.sh handoff <slug> hardener \
     --gate 'cd Modules/MyModule && swift test'
   # If using a nondefault capture directory, add:
   # --mutation /absolute/worktree/.gauntlet/mutation-final
   ```
   First valid call: `AUDIT_REQUIRED` (4). Recheck and repeat unchanged: queued (0). The test gate runs on both calls, mutation testing does not. Gate changes to HEAD or nonignored worktree files are refused.

## Scope and fail-closed policy

The fixed Swift adapter scope is **every added/modified/type-changed, nondeleted production `.swift` file in `git diff --no-renames <run-base> HEAD`**, entire files rather than changed lines. `Tests/` path components, `*Tests.swift`, and `Package.swift` are excluded by convention. Renames include the destination as an addition. Every scoped file must belong to exactly one supplied module and have at least one recorded mutation; no caller-provided file exclusions exist. Paths using Muter's glob/comma metacharacters are refused. Review nonstandard test layouts and production files misleadingly named like tests.

Validation requires matching worktree, full tested commit SHA, original base SHA, whole-diff SHA-256, exact computed scope, tracked config bytes, module invocations, successful exit receipts and artifact hashes. It re-derives counts and integer scores from raw mutants. Muter `failed` and `runtimeError` mean killed; `passed` means survived. `buildError`, `timeout`, `noCoverage`, unknown statuses, duplicate identities, omitted files, malformed JSON (including duplicate keys), invalid integers, count/score discrepancies and unjustified survivors fail closed.

**No zero/not-run exception is implemented.** A documentation-only/test-only story, deleted-only Swift scope, file with no mutation points, or unsupported stack stops at hardener with a concrete limitation, not a green fiction. The Muter adapter covers Swift only. The standard-report adapter selects scope from the committed project policy with no language restriction. Both refuse empty/deleted-only scopes and files with no mutations. A bundle only proves its declared scope: reviewers must check exclusions and mixed-language gaps, not mistake a passing partial run for full-story coverage.

## Bundle and retention

`run-muter` writes a new directory under worktree `.gauntlet/` (default `.gauntlet/mutation/`):

- `manifest.json`: schema `1`, adapter `muter-v16`, commit/base/diff/scope/modules, worktree/output paths, executable hash, exact argv and exit status per run, hashes of raw/config/log/version artifacts;
- `raw-N.json`: unmodified Muter JSON output per module;
- `run-N.log`, `config-N.yml`, `version.json`: captured console output, committed config and version receipt;
- `waivers.json`: reviewed exceptions, initially empty.

The validator rejects missing, unexpected, nested or symlinked bundle entries. The digest covers **all bundle bytes**, including manifest formatting, raw outputs, logs and waivers. Validated bytes are retained as `gates/mutation/<digest>/` under the run before the audit. The handoff records `mutation_sha256` and relative `mutation_evidence` headers. Any valid evidence change restarts the audit; invalid changes block it. Normal `finish` removes worktrees but keeps these captures; `finish --purge` removes the run and its evidence. Failed capture attempts remain in the worktree until cleanup; retain them separately before `finish` if needed.

For `run-report`, the bundle instead contains `manifest.json` (adapter `mutation-testing-report`), `config.json`, `scope.json`, `raw.json`, `run.log` and `waivers.json`. Its manifest stores the committed policy path, command argv/exit receipt, worktree/output, commit/base/diff/scope and artifact hashes. Both formats share fingerprinting, archiving, waivers and audit invalidation.

## Adapter source and trust boundary

The standard report evidence fields were checked against [mutation-testing-elements at b27e5622](https://github.com/stryker-mutator/mutation-testing-elements/blob/b27e56222ec839d4e64151c97a3e93f44225c46c/packages/report-schema/src/mutation-testing-report-schema.json). The bundled StrykerJS runner uses `Stryker(...).runMutationTest()`, `mutate`, JSON reporter options and incremental controls checked in [stryker-js at f2a49ff0](https://github.com/stryker-mutator/stryker-js/tree/f2a49ff02437e3b7fe2682dba808ac93039895bf/packages/core/src). Fixtures test JavaScript and C# source data; the generic adapter validates the evidence subset, not every optional report/UI field.


CLI/schema were checked against official [Muter source at 7f1f2584](https://github.com/muter-mutation-testing/muter/tree/7f1f2584e0a27fc05c952a5c8cdd52b10cc9513f) (version `16`):

- `Sources/muterCore/CLICommands/RunCommand/{Run.swift,RunOptions.swift,Arguments/ReportArguments.swift,Arguments/RunArguments.swift}`: `run`, `--files-to-mutate` comma splitting, `--format json`, `--output`, coverage/update flags.
- `Sources/muterCore/TestReporting/{MuterTestReport.swift,TestSuiteOutcome.swift,mutationScoring.swift}`: nested file/operator reports, outcome meanings and integer truncation of scores. JSON file reports omit their own path; `mutationPoint.filePath` contains a temporary-project path. The adapter maps it by a unique module-relative suffix and refuses ambiguity.
- `Sources/muterCore/MutationSchemata/{MutationSchema.swift,MutationPosition.swift}` and `MutationOperators/MutationOperator.swift`: point/snapshot fields.
- `Sources/muterCore/Configuration/MuterConfiguration.swift`: configuration uses **`exclude`**, not the former template's `excludeList`.

Tests use fixtures modeled on those types and an explicitly fake executable; they do **not** claim to run real Swift mutations. Version changes need source/schema review and adapter tests, not a guessed flag or fabricated JSON.

This is deterministic **consistency/provenance checking within a trusted local workflow**, not cryptographic attestation against malicious agents. A process with write access can forge receipts/raw output, replace the executable or checker, change git/runtime state, supply `true` as its test command, or invent a reviewer. Hashes detect drift; they do not prove execution or independent approval. A reviewer must verify tool provenance, tests, config, scope conventions and waiver reasoning. For adversarial assurance, run trusted pinned tooling in separately controlled CI with protected artifacts/review policies. Ignored build inputs and changes made and reverted during a run are also outside the clean-tree check.
