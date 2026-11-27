#!/usr/bin/env bash
# The gauntlet runtime: one git worktree per stage, durable handoff files between them.
#
#   gauntlet.sh start   <slug> [--story <file>|-] [--base <ref>] [--stages a,b,c]
#                              [--architect] [--qa] [--approve-spec]
#   gauntlet.sh stage   <slug> <stage> [--retry]
#   gauntlet.sh handoff <slug> <stage> [--gate "<cmd>"] [--report <file>] [--mutation <bundle>]
#   gauntlet.sh approve <slug>
#   gauntlet.sh reject  <slug> --note <file>|-
#   gauntlet.sh status  <slug>
#   gauntlet.sh finish  <slug> [--force] [--purge]
#   gauntlet.sh list
#
# A run lives under <repo>/.gauntlet/runs/<slug>/ and on the branch gauntlet/<slug>.
# `start` creates the branch at the base commit and queues the story as the first
# handoff. `stage` checks the stage's inbound handoff out into a detached worktree
# and prints the task. The stage commits there ("By <stage>." in every message),
# writes its report, and calls `handoff`, which refuses anything uncommitted, runs
# the stage's gate, demands one audit pass, then fast-forwards the branch and queues
# the next handoff. The last stage hands off to `human`: nothing ever touches the
# developer's own checkout, and nothing is pushed. With --approve-spec the spec
# waits for a human `approve` (or `reject --note`) before the coder may start.
#
# Exit codes: 0 ok, 1 refused, 2 usage/setup error, 3 NO_TASK, 4 AUDIT_REQUIRED,
# 5 AWAITING_APPROVAL.
# Portable: bash 3.2+, git 2.31+, coreutils; hardener evidence needs Python 3.8+.

set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SELF="$HERE/$(basename "$0")"
DEFAULT_STAGES="specifier,coder,cleaner,hardener"
REQUIRE_GATE="${GAUNTLET_REQUIRE_GATE:-coder,cleaner,architect,hardener}"
# A stage whose gate fails this many times in a row is told to attack its premise.
PREMISE_AFTER="${GAUNTLET_PREMISE_AFTER:-2}"

# ---- helpers -----------------------------------------------------------------

die()  { echo "ERROR: $*" >&2; exit 2; }
refuse() { echo "HANDOFF REFUSED: $1" >&2; shift; for l in "$@"; do echo "  $l" >&2; done; exit 1; }
now()  { date -u +%Y-%m-%dT%H:%M:%SZ; }
stamp() { date -u +%Y%m%dT%H%M%SZ; }

sha256() {  # sha256 < stdin
  if command -v sha256sum >/dev/null; then sha256sum | cut -d' ' -f1
  else shasum -a 256 | cut -d' ' -f1; fi
}

# The main checkout, whichever copy of this script (main or worktree) is running.
main_root() {
  local common
  common="$(git -C "$HERE" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" \
    || die "not inside a git repository: $HERE"
  dirname "$common"
}

MAIN="$(main_root)"
RUNS="$MAIN/.gauntlet/runs"

run_dir()   { echo "$RUNS/$1"; }
conf_get()  { sed -n "s/^$2=//p" "$(run_dir "$1")/run.conf" | head -1; }
stages_of() { conf_get "$1" stages | tr ',' '\n'; }
branch_of() { echo "gauntlet/$1"; }
wt_of()     { echo "$(run_dir "$1")/worktrees/$2"; }

next_stage() {  # next_stage <slug> <stage>  -> following stage or "human"
  local found=0 s
  for s in $(stages_of "$1"); do
    if [ "$found" = 1 ]; then echo "$s"; return; fi
    [ "$s" = "$2" ] && found=1
  done
  echo human
}

has_stage() { stages_of "$1" | grep -qx "$2"; }

inbound_of() {  # latest handoff addressed to <stage>
  local f last=""
  for f in "$(run_dir "$1")"/handoffs/*.handoff; do
    [ -f "$f" ] || continue
    [ "$(header "$f" to)" = "$2" ] && last="$f"
  done
  echo "$last"
}

header() { sed -n "/^\$/q; s/^$2: //p" "$1" | head -1; }   # header <file> <key>
body()   { awk 'blank { print; next } /^$/ { blank = 1 }' "$1"; }

set_header() {  # set_header <file> <key> <value>: add or replace within the header block
  local f="$1" k="$2" v="$3" tmp="$1.tmp.$$"
  awk -v k="$k" -v v="$v" '
    !done && /^$/      { if (!seen) print k ": " v; done = 1 }
    !done && $0 ~ "^" k ": " { print k ": " v; seen = 1; next }
    { print }
  ' "$f" > "$tmp" && mv "$tmp" "$f"
}

require_run() { [ -f "$(run_dir "$1")/run.conf" ] || die "no run named '$1' (see: gauntlet.sh list)"; }
require_stage() { has_stage "$1" "$2" || die "'$2' is not a stage of run '$1' (stages: $(conf_get "$1" stages))"; }

main_status_hash() { git -C "$MAIN" status --porcelain 2>/dev/null | sha256; }

# ---- start -------------------------------------------------------------------

cmd_start() {
  local slug="${1:-}"; shift || true
  [ -n "$slug" ] || die "usage: gauntlet.sh start <slug> [--story <file>|-] [--base <ref>] [--stages a,b,c] [--architect] [--qa] [--approve-spec]"
  local story="" base="HEAD" stages="$DEFAULT_STAGES" qa=0 architect=0 approve_spec=0 allow_untracked=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --story)  story="$2"; shift 2 ;;
      --base)   base="$2"; shift 2 ;;
      --stages) stages="$2"; shift 2 ;;
      --qa)     qa=1; shift ;;
      --architect) architect=1; shift ;;
      --approve-spec) approve_spec=1; shift ;;
      --allow-untracked-gates) allow_untracked=1; shift ;;
      *) die "unknown option: $1" ;;
    esac
  done
  if [ "$architect" = 1 ]; then
    # The architect reviews structure after the cleaner and before mutation hardening.
    echo ",$stages," | grep -q ",cleaner," || die "--architect goes after the cleaner; this run has no cleaner (name it in --stages instead)"
    echo ",$stages," | grep -q ",architect," || stages="$(echo ",$stages," | sed 's/,cleaner,/,cleaner,architect,/; s/^,//; s/,$//')"
  fi
  [ "$qa" = 1 ] && stages="$stages,qa"
  if [ "$approve_spec" = 1 ]; then
    echo ",$stages," | grep -q ",specifier," || die "--approve-spec needs a specifier stage"
  fi

  echo "$slug" | grep -Eq '^[a-z0-9][a-z0-9-]*$' \
    || die "slug must be lowercase letters, digits and hyphens (no underscores): '$slug'"
  local s; for s in $(echo "$stages" | tr ',' '\n'); do
    echo "$s" | grep -Eq '^[a-z][a-z0-9-]*$' || die "bad stage name '$s'"
  done
  local dir; dir="$(run_dir "$slug")"
  [ -e "$dir" ] && die "run '$slug' already exists: $dir (gauntlet.sh status $slug, or finish --purge)"
  git -C "$MAIN" show-ref --verify --quiet "refs/heads/$(branch_of "$slug")" \
    && die "branch $(branch_of "$slug") already exists"

  local base_sha; base_sha="$(git -C "$MAIN" rev-parse --verify "$base^{commit}" 2>/dev/null)" \
    || die "cannot resolve base ref '$base'"
  local base_branch; base_branch="$(git -C "$MAIN" symbolic-ref --short -q HEAD || echo detached)"

  # The worktrees only see what is committed, so the gates must be tracked and the
  # runtime state must be ignored, or every stage trips over it.
  # (probe a file inside the directory: a `dir/` pattern only matches once git knows it is a dir)
  git -C "$MAIN" check-ignore -q .gauntlet/runs/probe \
    || die "add '.gauntlet/' to .gitignore (and commit it) - the runtime state must never enter a commit"
  git -C "$MAIN" check-ignore -q .crap/probe \
    || echo "WARN: '.crap/' is not ignored; the CRAP gate keeps its venv and exports there" >&2
  if ! git -C "$MAIN" cat-file -e "$base_sha:scripts/gauntlet/crap-gate.sh" 2>/dev/null; then
    [ "$allow_untracked" = 1 ] \
      || die "scripts/gauntlet/ is not committed at $base - stages run in fresh worktrees and would have no gates (commit it, or --allow-untracked-gates)"
  fi

  # The story is the first handoff's body.
  local story_text=""
  if [ "$story" = "-" ]; then story_text="$(cat)"
  elif [ -n "$story" ]; then [ -f "$story" ] || die "story file not found: $story"; story_text="$(cat "$story")"
  fi
  [ -n "$story_text" ] || die "a story is required: --story <file> or --story - (stdin)"

  if [ -n "$(git -C "$MAIN" status --porcelain)" ]; then
    echo "WARN: your checkout has uncommitted changes; the pipeline starts from $base_sha and will not see them" >&2
  fi

  mkdir -p "$dir/handoffs" "$dir/worktrees" "$dir/gates" "$dir/audit_pending" || die "cannot create $dir"
  git -C "$MAIN" branch "$(branch_of "$slug")" "$base_sha" >/dev/null || die "cannot create branch"
  cat > "$dir/run.conf" <<EOF
slug=$slug
base_commit=$base_sha
base_branch=$base_branch
stages=$stages
approve_spec=$approve_spec
created_at=$(now)
main_status_hash=$(main_status_hash)
EOF
  local first; first="$(echo "$stages" | cut -d, -f1)"
  local f="$dir/handoffs/00_human_to_$first.handoff"
  {
    echo "id: $(stamp)_000000_from_human"
    echo "from: human"
    echo "to: $first"
    echo "task: $slug"
    echo "commit: $base_sha"
    echo "base: $base_sha"
    echo "created_at: $(now)"
    echo
    echo "$story_text"
  } > "$f.tmp" && mv "$f.tmp" "$f"

  echo "RUN: $dir"
  echo "BRANCH: $(branch_of "$slug")"
  echo "BASE: $base_sha ($base_branch)"
  echo "STAGES: $stages"
  [ "$approve_spec" = 1 ] && echo "APPROVAL: the spec waits for a human approve before the next stage starts"
  echo "NEXT: $SELF stage $slug $first"
}

# ---- stage -------------------------------------------------------------------

cmd_stage() {
  local slug="${1:-}" stage="${2:-}"; shift 2 2>/dev/null || die "usage: gauntlet.sh stage <slug> <stage> [--retry]"
  local retry=0
  while [ $# -gt 0 ]; do case "$1" in --retry) retry=1; shift ;; *) die "unknown option: $1" ;; esac; done
  require_run "$slug"; require_stage "$slug" "$stage"

  local inbound; inbound="$(inbound_of "$slug" "$stage")"
  if [ -z "$inbound" ]; then
    echo "NO_TASK: nothing has been handed to '$stage' yet (gauntlet.sh status $slug)"; exit 3
  fi
  if [ -n "$(header "$inbound" completed_at)" ] && [ "$retry" = 0 ]; then
    echo "NO_TASK: '$stage' already completed $(basename "$inbound") (use --retry to redo it)"; exit 3
  fi
  if [ "$(header "$inbound" approval)" = pending ]; then
    echo "AWAITING_APPROVAL: $(basename "$inbound") waits for a human decision"
    echo "  approve: $SELF approve $slug"
    echo "  reject:  $SELF reject $slug --note <file>|-"
    exit 5
  fi
  local commit; commit="$(header "$inbound" commit)"
  local wt; wt="$(wt_of "$slug" "$stage")"
  local mode=TASK

  if [ -d "$wt" ]; then
    if [ "$retry" = 1 ]; then
      # Keep the failed attempt reachable, then start over from the inbound commit.
      local n=1; while git -C "$MAIN" show-ref --verify --quiet "refs/gauntlet/$slug/$stage/attempt-$n"; do n=$((n+1)); done
      local old; old="$(git -C "$wt" rev-parse HEAD 2>/dev/null || true)"
      [ -n "$old" ] && git -C "$MAIN" update-ref "refs/gauntlet/$slug/$stage/attempt-$n" "$old"
      git -C "$MAIN" worktree remove --force "$wt" >/dev/null 2>&1 || rm -rf "$wt"
      git -C "$MAIN" worktree prune
      rm -f "$(run_dir "$slug")/audit_pending/$stage" "$(run_dir "$slug")/gate_failures/$stage"
      [ -n "$(header "$inbound" completed_at)" ] && set_header "$inbound" completed_at ""
      echo "RETRY: previous attempt saved as refs/gauntlet/$slug/$stage/attempt-$n"
    else
      mode=RESUME
    fi
  fi
  if [ ! -d "$wt" ]; then
    git -C "$MAIN" worktree add --detach "$wt" "$commit" >/dev/null 2>&1 \
      || die "cannot create worktree at $wt from $commit"
  fi
  mkdir -p "$wt/.gauntlet/tmp"
  [ -n "$(header "$inbound" dequeued_at)" ] || set_header "$inbound" dequeued_at "$(now)"

  echo "$mode: $inbound"
  echo "STAGE: $stage"
  echo "FROM: $(header "$inbound" from)"
  echo "COMMIT: $commit"
  echo "WORKTREE: $wt"
  echo "REPORT: $wt/.gauntlet/report.md"
  echo "RUN_BASE: $(conf_get "$slug" base_commit)"
  if [ "$stage" = hardener ]; then
    echo "MUTATION_BASE: $(conf_get "$slug" base_commit)"
    echo "MUTATION: $wt/.gauntlet/mutation"
  fi
  echo "HANDOFF: $SELF handoff $slug $stage"
  echo "PAYLOAD:"
  body "$inbound"
}

# ---- handoff -----------------------------------------------------------------

audit_checklist() {
  case "$1" in
    specifier) cat <<'EOF'
  - Every scenario is user-observable: no class names, no "state is updated".
  - 3-7 numbered scenarios covering happy path, key edge cases, error states; both files exist.
  - Assumptions are written as comments at the top of the .feature file; open questions are in the report.
EOF
    ;;
    coder) cat <<'EOF'
  - Every scenario has a test that you saw fail before the code existed, for the reason you expected.
  - No test would still pass if every function returned nothing; tests assert behavior, not structure.
  - The tests are green in THIS worktree, with the command recorded in the report.
  - features/ is untouched; anything unimplementable is reported, not reinterpreted.
EOF
    ;;
    cleaner) cat <<'EOF'
  - The CRAP and DRY gates pass and the tests are green; no assertion was weakened or deleted.
  - Behavior is unchanged: every edit is structural; wanted behavior changes are reported.
  - Every new CRAP waiver is one switch answering one question, at full coverage, with its reason in the report.
  - Nothing outside the diff was touched except what the refactor forced.
EOF
    ;;
    architect) cat <<'EOF'
  - Dependencies point from IO-near code toward policy; no new cycle, no framework type in core.
  - No adapter re-answers a domain question that a core module already answers.
  - Behavior is unchanged, the tests and the CRAP and DRY gates are green, and every move is in the report.
EOF
    ;;
    hardener) cat <<'EOF'
  - Zero unjustified survivors in the diff scope; every waiver has a one-line reason.
  - Production code was never weakened to kill a mutant; only unreachable code was deleted, and the report says so.
  - Design findings are reported.
  - The module's regular tests are still green.
EOF
    ;;
    qa) cat <<'EOF'
  - Every scenario has a PASS/FAIL/SKIPPED verdict with an evidence path.
  - No scenario is PASS without having been executed in this run.
EOF
    ;;
    *) echo "  - Every requirement in the inbound payload maps to work and to verification evidence." ;;
  esac
}

attack_the_premise() {  # attack_the_premise <stage> <failures>
  cat <<EOF
ATTACK_THE_PREMISE: the gate failed for '$1' $2 times in a row.
  Stop fixing symptoms. Before the next change:
  - Write in one sentence the premise your last fixes shared (where the fault is,
    what the test or the data must look like).
  - Check that premise against the code and the gate output, not against your last fix.
  - If it is wrong, back those fixes out (git revert) instead of stacking another one,
    then fix the cause. Put the premise and the decision in the report.
EOF
}

cmd_handoff() {
  local slug="${1:-}" stage="${2:-}"; shift 2 2>/dev/null || die "usage: gauntlet.sh handoff <slug> <stage> [--gate \"<cmd>\"] [--report <file>]"
  local gate="" report="" mutation=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --gate)   gate="$2"; shift 2 ;;
      --report) report="$2"; shift 2 ;;
      --mutation) mutation="$2"; shift 2 ;;
      *) die "unknown option: $1" ;;
    esac
  done
  require_run "$slug"; require_stage "$slug" "$stage"
  local dir; dir="$(run_dir "$slug")"
  local wt; wt="$(wt_of "$slug" "$stage")"
  [ -d "$wt" ] || die "no worktree for stage '$stage' - run: gauntlet.sh stage $slug $stage"
  local inbound; inbound="$(inbound_of "$slug" "$stage")"
  [ -n "$inbound" ] || die "no inbound handoff for '$stage'"
  [ -z "$(header "$inbound" completed_at)" ] || die "'$stage' already handed off $(basename "$inbound")"
  local base; base="$(header "$inbound" commit)"
  local next; next="$(next_stage "$slug" "$stage")"

  # Gate command: explicit, or from the environment (GAUNTLET_GATE_CLEANER=...).
  local envkey; envkey="GAUNTLET_GATE_$(echo "$stage" | tr '[:lower:]-' '[:upper:]_')"
  [ -n "$gate" ] || gate="$(eval "printf '%s' \"\${$envkey:-}\"")"
  # Hardener tests and evidence are mandatory, independent of REQUIRE_GATE.
  if [ -z "$gate" ] && { [ "$stage" = hardener ] || echo ",$REQUIRE_GATE," | grep -q ",$stage,"; }; then
    refuse "stage '$stage' must hand off with a gate" \
      "--gate \"<the test or gate command that proves this stage is done>\"" \
      "(or export $envkey; GAUNTLET_REQUIRE_GATE cannot disable the hardener gate)"
  fi

  # 1. Everything is committed. Untracked files count: a forgotten `git add` is lost work.
  local dirty; dirty="$(git -C "$wt" status --porcelain -uall)"
  [ -z "$dirty" ] || refuse "uncommitted changes in $wt" \
    "$(echo "$dirty" | head -20 | sed 's/^/    /')" \
    "commit them in the worktree first (git add -A && git commit -m '... By $stage.')"

  # 2. HEAD descends from the inbound commit (no rebasing away from the chain).
  local head; head="$(git -C "$wt" rev-parse HEAD)"
  git -C "$wt" merge-base --is-ancestor "$base" "$head" \
    || refuse "HEAD $head does not descend from the inbound commit $base" \
      "the stage must build on what it received; do not reset or rebase past it"

  # 3. Every new commit carries the stage byline, so the branch log reads per stage.
  local missing="" c
  for c in $(git -C "$wt" rev-list "$base..$head"); do
    git -C "$wt" log -1 --format=%B "$c" | grep -qF "By $stage." \
      || missing="$missing$(git -C "$wt" log -1 --format='%h %s' "$c")"$'\n'
  done
  [ -z "$missing" ] || refuse "commits without the byline 'By $stage.':" \
    "$(echo "$missing" | sed 's/^/    /')" \
    "amend the message (git commit --amend) or reword with an interactive rebase"

  # 4. Stage-specific contracts that can be checked mechanically.
  if [ "$stage" = coder ]; then
    local spec_changes; spec_changes="$(git -C "$wt" diff --name-only "$base" "$head" -- 'features/*.feature' 'features/*.qa.md')"
    [ -z "$spec_changes" ] || refuse "the coder edited the contract:" \
      "$(echo "$spec_changes" | sed 's/^/    /')" \
      "features/ belongs to the specifier; if a scenario is unimplementable, report it instead"
  fi

  # 5. The report is the payload the next stage reads. Files, not chat.
  [ -n "$report" ] || report="$wt/.gauntlet/report.md"
  [ -s "$report" ] || refuse "report missing or empty: $report" \
    "write the stage's final report there (files changed, commands run, results, anything for the human)"

  # 6. Drift guard: the pipeline only sees the worktree, not the developer's checkout.
  if [ "$(main_status_hash)" != "$(conf_get "$slug" main_status_hash)" ]; then
    echo "WARN: the main checkout ($MAIN) changed during this run; edits made there are invisible to the pipeline" >&2
  fi

  # 7. The gate, run in the worktree, output kept as evidence.
  local gate_status="" seq; seq="$(printf '%02d' "$(ls "$dir/handoffs"/*.handoff 2>/dev/null | wc -l | tr -d ' ')")"
  if [ -n "$gate" ]; then
    local log="$dir/gates/${seq}_$stage.log"
    ( cd "$wt" && bash -c "$gate" ) > "$log" 2>&1
    local rc=$?
    local fails="$dir/gate_failures/$stage"
    if [ "$rc" != 0 ]; then
      mkdir -p "$dir/gate_failures"
      local n=$(( $(cat "$fails" 2>/dev/null || echo 0) + 1 ))
      echo "$n" > "$fails"
      echo "GATE FAILED (exit $rc): $gate" >&2
      tail -25 "$log" | sed 's/^/    /' >&2
      echo "full output: $log" >&2
      [ "$n" -ge "$PREMISE_AFTER" ] && attack_the_premise "$stage" "$n" >&2
      exit 1
    fi
    rm -f "$fails"
    gate_status=pass
  fi

  # The test command must not move HEAD or leave uncommitted work after our checks.
  [ "$(git -C "$wt" rev-parse HEAD)" = "$head" ] && [ -z "$(git -C "$wt" status --porcelain -uall)" ] \
    || refuse "gate changed HEAD or left uncommitted changes; commit and rerun"

  # Cheap validation of captured tool output, NEVER a second mutation run.
  local mutation_hash=""
  if [ "$stage" = hardener ]; then
    command -v python3 >/dev/null || refuse "hardener mutation evidence requires Python 3.8+"
    [ -n "$mutation" ] || mutation="$wt/.gauntlet/mutation"
    mutation_hash="$(python3 "$HERE/mutation-evidence.py" validate \
      --repo "$wt" --base "$(conf_get "$slug" base_commit)" --head "$head" \
      --bundle "$mutation" --archive "$dir/gates/mutation")" \
      || refuse "mutation evidence validation failed; capture current tool evidence (see references/mutation-evidence.md)"
  elif [ -n "$mutation" ]; then
    refuse "--mutation is only valid for hardener"
  fi

  # 8. One audit pass: the first valid attempt is rejected on purpose, the identical
  #    second attempt goes through. Anything changed in between restarts the audit.
  local candidate; candidate="$(printf '%s|%s|%s|%s|%s' "$stage" "$head" "$(sha256 < "$report")" "$gate" "$mutation_hash" | sha256)"
  local pending="$dir/audit_pending/$stage"
  if [ ! -f "$pending" ] || [ "$(cat "$pending")" != "$candidate" ]; then
    echo "$candidate" > "$pending"
    echo "AUDIT_REQUIRED: not queued yet. Re-read the inbound payload ($inbound) and check:"
    audit_checklist "$stage"
    echo "  - Passing checks alone do not establish completeness; trace every requirement to evidence."
    echo "Fix anything you find, commit, and rerun this exact command. Unchanged = queued."
    exit 4
  fi
  rm -f "$pending"

  # 9. Queue the handoff, complete the inbound, advance the branch.
  local f="$dir/handoffs/${seq}_${stage}_to_${next}.handoff"
  local approval=""
  [ "$stage" = specifier ] && [ "$next" != human ] && [ "$(conf_get "$slug" approve_spec)" = 1 ] && approval=pending
  {
    echo "id: $(stamp)_${seq}_from_$stage"
    echo "from: $stage"
    echo "to: $next"
    echo "task: $slug"
    echo "commit: $head"
    echo "base: $base"
    echo "created_at: $(now)"
    [ -n "$gate" ] && echo "gate: $gate"
    [ -n "$gate_status" ] && echo "gate_status: $gate_status"
    if [ -n "$mutation_hash" ]; then
      echo "mutation_sha256: $mutation_hash"
      echo "mutation_evidence: gates/mutation/$mutation_hash"
    fi
    [ -n "$approval" ] && echo "approval: $approval"
    echo
    cat "$report"
  } > "$f.tmp" && mv "$f.tmp" "$f"
  set_header "$inbound" completed_at "$(now)"
  git -C "$MAIN" branch -f "$(branch_of "$slug")" "$head" >/dev/null || die "cannot advance branch"

  echo "HANDOFF: $f"
  echo "BRANCH: $(branch_of "$slug") -> $head"
  if [ "$next" = human ]; then
    local base0; base0="$(conf_get "$slug" base_commit)"
    echo "DONE: the pipeline finished; review the branch, nothing was merged or pushed"
    echo "  git log --oneline $base0..$(branch_of "$slug")"
    echo "  git diff $base0..$(branch_of "$slug")"
    echo "  per-stage diffs: $SELF status $slug"
    echo "  cleanup after review: $SELF finish $slug"
  elif [ -n "$approval" ]; then
    echo "AWAITING_APPROVAL: a human reviews the spec before '$next' starts"
    git -C "$wt" diff --name-only "$base" "$head" -- features/ | sed "s|^|  $wt/|"
    echo "  approve: $SELF approve $slug"
    echo "  reject:  $SELF reject $slug --note <file>|-   (the feedback reaches the $stage)"
  else
    echo "NEXT: $SELF stage $slug $next"
  fi
}

# ---- approve / reject ----------------------------------------------------------

pending_approval() {  # the handoff waiting for a human decision, if any
  local f; for f in "$(run_dir "$1")"/handoffs/*.handoff; do
    [ -f "$f" ] && [ "$(header "$f" approval)" = pending ] && { echo "$f"; return; }
  done
}

cmd_approve() {
  local slug="${1:-}"; [ -n "$slug" ] || die "usage: gauntlet.sh approve <slug>"
  require_run "$slug"
  local f; f="$(pending_approval "$slug")"
  [ -n "$f" ] || die "nothing in run '$slug' is awaiting approval"
  set_header "$f" approval approved
  set_header "$f" approved_at "$(now)"
  echo "APPROVED: $(basename "$f")"
  echo "NEXT: $SELF stage $slug $(header "$f" to)"
}

cmd_reject() {
  local slug="${1:-}"; shift || true
  [ -n "$slug" ] || die "usage: gauntlet.sh reject <slug> --note <file>|-"
  local note=""
  while [ $# -gt 0 ]; do case "$1" in --note) note="$2"; shift 2 ;; *) die "unknown option: $1" ;; esac; done
  require_run "$slug"
  local f; f="$(pending_approval "$slug")"
  [ -n "$f" ] || die "nothing in run '$slug' is awaiting approval"
  local text=""
  if [ "$note" = "-" ]; then text="$(cat)"
  elif [ -n "$note" ]; then [ -f "$note" ] || die "note file not found: $note"; text="$(cat "$note")"
  fi
  [ -n "$text" ] || die "a rejection needs feedback: --note <file> or --note - (stdin)"
  local dir; dir="$(run_dir "$slug")"
  local author; author="$(header "$f" from)"
  local inbound; inbound="$(inbound_of "$slug" "$author")"
  local accepted; accepted="$(header "$f" base)"
  # The rejected handoff leaves the chain; the author gets its task back, with the feedback,
  # and the branch goes back to the last commit a human did not reject.
  mkdir -p "$dir/handoffs/rejected"
  mv "$f" "$dir/handoffs/rejected/$(basename "$f" .handoff).$(stamp).handoff"
  set_header "$inbound" completed_at ""
  printf '\n## Review feedback (%s)\n\n%s\n' "$(now)" "$text" >> "$inbound"
  rm -f "$dir/audit_pending/$author"
  git -C "$MAIN" branch -f "$(branch_of "$slug")" "$accepted" >/dev/null || die "cannot reset $(branch_of "$slug") to $accepted"
  echo "REJECTED: the feedback was appended to $(basename "$inbound")"
  echo "NEXT: $SELF stage $slug $author   (resumes in its worktree)"
}

# ---- status ------------------------------------------------------------------

cmd_status() {
  local slug="${1:-}"; [ -n "$slug" ] || die "usage: gauntlet.sh status <slug>"
  require_run "$slug"
  local dir; dir="$(run_dir "$slug")"
  local base; base="$(conf_get "$slug" base_commit)"
  local br; br="$(branch_of "$slug")"
  local head; head="$(git -C "$MAIN" rev-parse --short "$br" 2>/dev/null || echo '(branch gone)')"
  echo "RUN: $slug   base ${base:0:10}   branch $br @ $head   stages $(conf_get "$slug" stages)"
  local f next="" inproc="" awaiting=0
  for f in "$dir"/handoffs/*.handoff; do
    [ -f "$f" ] || continue
    local from to c d done_at state
    from="$(header "$f" from)"; to="$(header "$f" to)"; c="$(header "$f" commit)"
    d="$(header "$f" dequeued_at)"; done_at="$(header "$f" completed_at)"
    if [ -n "$done_at" ]; then state="completed $done_at"
    elif [ "$(header "$f" approval)" = pending ]; then state="awaiting approval"; awaiting=1
    elif [ -n "$d" ]; then state="in process since $d"; inproc="$to"
    elif [ "$to" = human ]; then state="awaiting review"
    else state="queued"; next="$to"; fi
    local span=""; [ -n "$(header "$f" base)" ] && [ "$(header "$f" base)" != "$c" ] \
      && span="  diff: git diff $(header "$f" base | cut -c1-10)..${c:0:10}"
    printf '  %s  %s -> %s  @ %s  %s%s\n' "$(basename "$f" .handoff | cut -d_ -f1)" "$from" "$to" "${c:0:10}" "$state" "$span"
  done
  local w; for w in "$dir"/worktrees/*/; do
    [ -d "$w" ] || continue
    local st; st="$(git -C "$w" status --porcelain 2>/dev/null | wc -l | tr -d ' ')"
    echo "  worktree $(basename "$w"): $(git -C "$w" rev-parse --short HEAD 2>/dev/null)  ($st uncommitted)"
  done
  if [ "$awaiting" = 1 ]; then echo "NEXT: a human reviews the spec: $SELF approve $slug, or $SELF reject $slug --note -"
  elif [ -n "$inproc" ]; then echo "NEXT: $SELF handoff $slug $inproc   (stage '$inproc' is in process)"
  elif [ -n "$next" ]; then echo "NEXT: $SELF stage $slug $next"
  else echo "NEXT: review and $SELF finish $slug"; fi
}

# ---- finish / list -----------------------------------------------------------

cmd_finish() {
  local slug="${1:-}"; shift || true; [ -n "$slug" ] || die "usage: gauntlet.sh finish <slug> [--force] [--purge]"
  local force=0 purge=0
  while [ $# -gt 0 ]; do case "$1" in --force) force=1; shift ;; --purge) purge=1; shift ;; *) die "unknown option: $1" ;; esac; done
  require_run "$slug"
  local dir; dir="$(run_dir "$slug")"
  local w; for w in "$dir"/worktrees/*/; do
    [ -d "$w" ] || continue
    if [ "$force" = 0 ] && [ -n "$(git -C "$w" status --porcelain 2>/dev/null)" ]; then
      die "worktree $(basename "$w") has uncommitted changes; commit them or use --force to discard"
    fi
    git -C "$MAIN" worktree remove --force "$w" >/dev/null 2>&1 || rm -rf "$w"
  done
  git -C "$MAIN" worktree prune
  echo "REMOVED: worktrees of $slug"
  if [ "$purge" = 1 ]; then
    git -C "$MAIN" branch -D "$(branch_of "$slug")" >/dev/null 2>&1 && echo "REMOVED: branch $(branch_of "$slug")"
    git -C "$MAIN" for-each-ref --format='%(refname)' "refs/gauntlet/$slug/" | while read -r r; do git -C "$MAIN" update-ref -d "$r"; done
    rm -rf "$dir" && echo "REMOVED: $dir"
  else
    echo "KEPT: branch $(branch_of "$slug") and $dir/handoffs (audit trail); --purge removes both"
  fi
}

cmd_list() {
  local d; for d in "$RUNS"/*/; do
    [ -f "$d/run.conf" ] || continue
    echo "$(basename "$d")  created $(sed -n 's/^created_at=//p' "$d/run.conf")  handoffs $(ls "$d"/handoffs/*.handoff 2>/dev/null | wc -l | tr -d ' ')"
  done
}

# ---- dispatch ----------------------------------------------------------------

case "${1:-}" in
  start)   shift; cmd_start "$@" ;;
  stage)   shift; cmd_stage "$@" ;;
  handoff) shift; cmd_handoff "$@" ;;
  approve) shift; cmd_approve "$@" ;;
  reject)  shift; cmd_reject "$@" ;;
  status)  shift; cmd_status "$@" ;;
  finish)  shift; cmd_finish "$@" ;;
  list)    cmd_list ;;
  *) awk 'NR == 1 { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "$0"; exit 2 ;;
esac
