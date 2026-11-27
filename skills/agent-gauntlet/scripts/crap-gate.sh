#!/usr/bin/env bash
# CRAP gate: per-function change risk = complexity^2 * (1 - coverage)^3 + complexity.
# Complexity comes from lizard (27 languages, real line spans), coverage from whatever
# the stack already exports, and scripts/gauntlet/crap.py joins them and ranks.
#
# Usage:
#   crap-gate.sh <ModuleName>                     Swift/SPM module under $GAUNTLET_MODULES_DIR
#   crap-gate.sh --lcov <file> <src-dir>...       any lizard language, lcov already exported
#   crap-gate.sh --cobertura <file> <src-dir>...  same, Cobertura XML
#   crap-gate.sh --xcresult <bundle> <src-dir>... iOS/macOS APP project (see below)
#
# Env:
#   GAUNTLET_CRAP_THRESHOLD  per-function CRAP ceiling (default 6; Uncle Bob's agent value)
#   GAUNTLET_COV_FLOOR       module line-coverage floor, SPM mode only (default 70, 0 disables)
#   GAUNTLET_MODULES_DIR     where SPM modules live (default Modules; absolute path allowed)
#   GAUNTLET_XCCOV_INCLUDE   --xcresult mode: override the path filter (default: the src-dirs)
#   GAUNTLET_CRAP_WAIVERS    reviewed exceptions (default <repo-root>/crap-waivers.txt, used when
#                            present): one switch answering one question may stay over the
#                            threshold at 100% coverage. Format in crap-waivers.py.
#
# Use --xcresult for an app project, where SPM mode cannot run: an app target cannot be
# built by `swift test`, and neither can a package whose dependencies are iOS-only, so
# there is no profdata for llvm-cov. Those projects test through the simulator and an
# .xcresult is their only coverage artifact:
#
#   xcodebuild test -workspace App.xcworkspace -scheme App \
#     -destination 'platform=iOS Simulator,name=iPhone 17 Pro' \
#     -enableCodeCoverage YES -resultBundlePath .crap/cov.xcresult
#
# Expects to live at <repo-root>/scripts/gauntlet/ in the target project.
# Exit 0 = gate passed. 1 = something is over threshold. 2 = could not measure.
# SPM mode needs macOS or a Linux swift toolchain; --xcresult needs macOS + Xcode;
# lcov/Cobertura mode needs only python3.

set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$HERE/../.." && pwd)"
CRAP_PY="$HERE/crap.py"
THRESHOLD="${GAUNTLET_CRAP_THRESHOLD:-6}"
COV_FLOOR="${GAUNTLET_COV_FLOOR:-70}"
WAIVERS="${GAUNTLET_CRAP_WAIVERS:-$REPO_ROOT/crap-waivers.txt}"
case "$WAIVERS" in /*) ;; *) WAIVERS="$REPO_ROOT/$WAIVERS" ;; esac

[ -f "$CRAP_PY" ] || { echo "FAIL: $CRAP_PY missing (copy the whole scripts/ folder)"; exit 2; }

# --- lizard: prefer one on PATH, otherwise a venv under <repo-root>/.crap ---------------
lizard_bin() {
  if command -v lizard >/dev/null; then command -v lizard; return; fi
  local venv="$REPO_ROOT/.crap/venv"
  if [ ! -x "$venv/bin/lizard" ]; then
    echo "== installing lizard into $venv ==" >&2
    # pip first: it trusts its own bundled certifi, not the system store.
    python3 -m venv "$venv" \
      && "$venv/bin/pip" install -q --upgrade 'pip>=26.2.2' 'certifi>=2026.10.19' \
      && "$venv/bin/pip" install -q lizard \
      || { echo "FAIL: could not install lizard"; exit 2; }
  fi
  echo "$venv/bin/lizard"
}

run_lizard() {  # run_lizard <out.csv> <dir>...
  local out="$1"; shift
  local lz; lz=$(lizard_bin) || exit 2
  "$lz" --csv "$@" > "$out"
  [ -s "$out" ] || { echo "FAIL: lizard produced no functions for: $*"; exit 2; }
  echo "lizard: $(wc -l < "$out" | tr -d ' ') functions"
}

score() {  # score <lizard.csv> <--lcov|--cobertura|--coverage|--xcresult> <file> [extra...]
  local lizard_csv="$1" kind="$2" cov="$3"; shift 3
  echo "== CRAP per function (threshold $THRESHOLD) =="
  if [ -f "$WAIVERS" ]; then
    echo "waivers: $WAIVERS"
    python3 "$HERE/crap-waivers.py" --waivers "$WAIVERS" --threshold "$THRESHOLD" -- \
      "$CRAP_PY" --lizard "$lizard_csv" "$kind" "$cov" "$@"
  else
    python3 "$CRAP_PY" --lizard "$lizard_csv" "$kind" "$cov" --threshold "$THRESHOLD" "$@"
  fi
}

# --- generic mode: coverage already exported by the project's own tooling --------------
if [ "${1:-}" = "--lcov" ] || [ "${1:-}" = "--cobertura" ] || [ "${1:-}" = "--xcresult" ]; then
  KIND="$1"; COV="${2:?Usage: crap-gate.sh $1 <file> <src-dir>...}"; shift 2
  [ $# -gt 0 ] || { echo "Usage: crap-gate.sh $KIND <file> <src-dir>..."; exit 2; }
  EXTRA=()
  if [ "$KIND" = "--xcresult" ]; then
    # A bundle is a directory, so -s would reject it.
    [ -e "$COV" ] || { echo "FAIL: result bundle not found: $COV"; exit 2; }
    command -v xcrun >/dev/null || { echo "FAIL: --xcresult needs Xcode's xccov (macOS only)"; exit 2; }
    # xccov costs one invocation per file, ~0.7s, and an app bundle holds hundreds.
    # Scope it to the sources being scored, which is what the caller already named.
    if [ -n "${GAUNTLET_XCCOV_INCLUDE:-}" ]; then
      EXTRA+=(--xccov-include "$GAUNTLET_XCCOV_INCLUDE")
    else
      for src in "$@"; do EXTRA+=(--xccov-include "$src"); done
    fi
  else
    [ -s "$COV" ] || { echo "FAIL: coverage file missing or empty: $COV"; exit 2; }
  fi
  cd "$REPO_ROOT" && mkdir -p .crap
  run_lizard .crap/lizard.csv "$@"
  score .crap/lizard.csv "$KIND" "$COV" ${EXTRA[@]+"${EXTRA[@]}"}
  RC=$?
  [ $RC -eq 0 ] && echo "== CRAP GATE PASSED ==" || echo "== CRAP GATE FAILED =="
  exit $RC
fi

# --- SPM mode ---------------------------------------------------------------------------
MODULE="${1:?Usage: crap-gate.sh <ModuleName> | --lcov|--cobertura|--xcresult <file> <src-dir>...}"
MODULES_DIR="${GAUNTLET_MODULES_DIR:-Modules}"
case "$MODULES_DIR" in /*) MODULE_DIR="$MODULES_DIR/$MODULE" ;; *) MODULE_DIR="$REPO_ROOT/$MODULES_DIR/$MODULE" ;; esac

[ -d "$MODULE_DIR/Sources" ] || { echo "FAIL: module sources not found: $MODULE_DIR/Sources"; exit 2; }
command -v swift >/dev/null || { echo "FAIL: swift toolchain not on PATH"; exit 2; }
if command -v xcrun >/dev/null; then LLVM_COV="xcrun llvm-cov"; else LLVM_COV="llvm-cov"; fi

cd "$MODULE_DIR" && mkdir -p .crap
FAILED=0

echo "== [1/3] Complexity (lizard): $MODULE =="
run_lizard .crap/lizard.csv "$MODULE_DIR/Sources"

echo "== [2/3] Tests + coverage export: $MODULE =="
if ! swift test --enable-code-coverage > .crap/test.log 2>&1; then
  echo "FAILED - tests are red. Tail of .crap/test.log:"
  tail -20 .crap/test.log
  exit 1
fi
# -L matters: .build/debug is a symlink to .build/<triple>/debug and find will not
# descend into it otherwise, leaving BIN empty.
BIN=$(find -L .build/debug -maxdepth 1 -name '*.xctest' -print -quit)
[ -d "$BIN/Contents/MacOS" ] && BIN="$BIN/Contents/MacOS/$(basename "$BIN" .xctest)"
PROF=".build/debug/codecov/default.profdata"
[ -n "$BIN" ] && [ -f "$PROF" ] || { echo "FAIL: test binary or profdata not found under .build/debug"; exit 2; }
# No --summary-only: it strips per-function regions and every function would read as 0%.
$LLVM_COV export -instr-profile "$PROF" "$BIN" \
  -ignore-filename-regex='Tests|\.build|Mocks|\.crap' "$MODULE_DIR/Sources" > .crap/cov.json 2>.crap/llvm-cov.log \
  || { echo "FAIL: llvm-cov export failed:"; tail -5 .crap/llvm-cov.log; exit 2; }

echo "== [3/3] Score: $MODULE =="
score .crap/lizard.csv --coverage .crap/cov.json || FAILED=1

if [ "$COV_FLOOR" != "0" ]; then
  # Module-level floor is the coarse safety net: it catches files the tests never load,
  # which per-function CRAP reports as "not in the coverage report" rather than a score.
  PCT=$(python3 -c 'import json,sys; print(round(json.load(open(sys.argv[1]))["data"][0]["totals"]["lines"]["percent"], 1))' .crap/cov.json)
  echo "Module line coverage: ${PCT}% (floor ${COV_FLOOR}%)"
  python3 -c "import sys; sys.exit(0 if float('$PCT') >= float('$COV_FLOOR') else 1)" || { echo "COVERAGE FLOOR: FAILED"; FAILED=1; }
fi

if command -v swiftlint >/dev/null && [ -f "$HERE/swiftlint-gauntlet.yml" ]; then
  # Optional structure rules (body length, nesting, file length). Complexity itself is
  # already scored above, so this is a bonus gate, skipped when swiftlint is absent.
  echo "== SwiftLint structure rules (optional) =="
  swiftlint lint --config "$HERE/swiftlint-gauntlet.yml" --strict --quiet "$MODULE_DIR/Sources" || FAILED=1
fi

if [ "$FAILED" -eq 0 ]; then echo "== CRAP GATE PASSED: $MODULE =="; else echo "== CRAP GATE FAILED: $MODULE =="; fi
exit $FAILED
