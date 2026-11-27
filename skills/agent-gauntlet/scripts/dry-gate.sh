#!/usr/bin/env bash
# DRY gate: structural duplication measured by Uncle Bob's dryer
# (github.com/unclebob/dryer: Clojure, Java, Go, TypeScript, Rust, Python, Swift).
# dryer normalizes each function (names, locals and literals drop out, calls,
# operators and tree shape stay) and scores pairs by Jaccard similarity.
#
# Usage:
#   dry-gate.sh --base <ref> <src-dir>...   fail on pairs touching lines changed since <ref>
#   dry-gate.sh <src-dir>...                fail on any pair (whole-tree mode)
#
# In a gauntlet stage, <ref> is the RUN_BASE the `stage` command prints: the story
# answers for the duplication it wrote or edited, not for pairs it never touched.
#
# Env:
#   GAUNTLET_DRY_THRESHOLD   minimum similarity that counts (default 0.8, ub-mode's value)
#   GAUNTLET_DRY_MIN_LINES   smallest function compared (default 4, dryer's default)
#   GAUNTLET_DRYER           a dryer executable to use instead of the pinned install
#   GAUNTLET_DRYER_REF       dryer commit to install (default pinned below)
#
# Expects to live at <repo-root>/scripts/gauntlet/ in the target project. The first
# run installs dryer into <repo-root>/.crap/dryer-venv (needs Python 3.11+ and network)
# and writes dryer's snapshot under .crap/dry/, so the worktree stays clean.
# Exit 0 = gate passed. 1 = duplicates in scope. 2 = could not measure.

set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$HERE/../.." && pwd)"
THRESHOLD="${GAUNTLET_DRY_THRESHOLD:-0.8}"
MIN_LINES="${GAUNTLET_DRY_MIN_LINES:-4}"
DRYER_REF="${GAUNTLET_DRYER_REF:-ad371d460854b937039410d2c3889a4da94a753a}"

BASE=""
if [ "${1:-}" = "--base" ]; then BASE="${2:?Usage: dry-gate.sh --base <ref> <src-dir>...}"; shift 2; fi
[ $# -gt 0 ] || { echo "Usage: dry-gate.sh [--base <ref>] <src-dir>..."; exit 2; }

# --- dryer: an explicit executable, otherwise the pinned install under .crap -----------
dryer_bin() {
  if [ -n "${GAUNTLET_DRYER:-}" ]; then echo "$GAUNTLET_DRYER"; return; fi
  local venv="$REPO_ROOT/.crap/dryer-venv"
  if [ ! -x "$venv/bin/dryer" ] || [ "$(cat "$venv/.ref" 2>/dev/null)" != "$DRYER_REF" ]; then
    python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
      || { echo "FAIL: dryer needs Python 3.11+ (python3 is $(python3 -V 2>&1)); or set GAUNTLET_DRYER" >&2; return 2; }
    echo "== installing dryer@${DRYER_REF:0:12} into $venv ==" >&2
    rm -rf "$venv"
    # pip first: it trusts its own bundled certifi, not the system store.
    python3 -m venv "$venv" \
      && "$venv/bin/pip" install -q --upgrade 'pip>=26.2.2' 'certifi>=2026.10.19' \
      && "$venv/bin/pip" install -q "dryer @ git+https://github.com/unclebob/dryer@$DRYER_REF" \
      || { echo "FAIL: could not install dryer" >&2; return 2; }
    echo "$DRYER_REF" > "$venv/.ref"
  fi
  echo "$venv/bin/dryer"
}

SRC=()
for src in "$@"; do
  case "$src" in /*) abs="$src" ;; *) abs="$REPO_ROOT/$src" ;; esac
  [ -e "$abs" ] || { echo "FAIL: source path not found: $src"; exit 2; }
  SRC+=("$abs")
done

DRYER="$(dryer_bin)" || exit 2
mkdir -p "$REPO_ROOT/.crap/dry"
echo "== DRY: structural duplicates >= $THRESHOLD (dryer) =="
# Absolute source paths plus --root under .crap: dryer writes .metrics/ into its root,
# and a stray .metrics/ in a gauntlet worktree would block the handoff.
"$DRYER" --root "$REPO_ROOT/.crap/dry" --threshold "$THRESHOLD" --min-lines "$MIN_LINES" \
  "${SRC[@]}" > "$REPO_ROOT/.crap/dry/report.txt" 2> "$REPO_ROOT/.crap/dry/stderr.log"
RC=$?
[ $RC -eq 0 ] || { echo "FAIL: dryer exited $RC:"; tail -5 "$REPO_ROOT/.crap/dry/stderr.log"; exit 2; }
if grep -q "No source files to analyze" "$REPO_ROOT/.crap/dry/report.txt"; then
  echo "FAIL: dryer found no source file in a language it reads under: $*"; exit 2
fi

SCOPE=(--repo "$REPO_ROOT")
[ -n "$BASE" ] && SCOPE+=(--base "$BASE")
python3 "$HERE/dry-scope.py" "${SCOPE[@]}" < "$REPO_ROOT/.crap/dry/report.txt"
RC=$?
case $RC in
  0) echo "== DRY GATE PASSED ==" ;;
  1) echo "== DRY GATE FAILED: extract the shared shape, or make the two forms say different things ==" ;;
  *) echo "== DRY GATE: could not measure ==" ;;
esac
exit $RC
