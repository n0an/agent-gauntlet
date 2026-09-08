#!/usr/bin/env bash
# CRAP gate for one SPM module: cyclomatic complexity (SwiftLint) + line coverage (llvm-cov).
# Approximation of the CRAP score's two ingredients as hard gates, per Uncle Bob's
# agent-calibrated thresholds (complexity warn 6 / error 8; coverage floor below).
#
# Usage: scripts/gauntlet/crap-gate.sh <ModuleName> [coverage-floor-percent]
# Env:   GAUNTLET_MODULES_DIR (default: Modules), GAUNTLET_COV_FLOOR (default: 70)
# Expects to live at <repo-root>/scripts/gauntlet/ in the target project.
# Exit 0 = gate passed. Non-zero = violations printed above.
# macOS only (needs xcrun + swiftlint).

set -uo pipefail

MODULE="${1:?Usage: crap-gate.sh <ModuleName> [coverage-floor-percent]}"
COV_FLOOR="${2:-${GAUNTLET_COV_FLOOR:-70}}"

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
MODULES_DIR="${GAUNTLET_MODULES_DIR:-Modules}"
MODULE_DIR="$REPO_ROOT/$MODULES_DIR/$MODULE"
LINT_CONFIG="$REPO_ROOT/scripts/gauntlet/swiftlint-gauntlet.yml"

[ -d "$MODULE_DIR" ] || { echo "FAIL: module dir not found: $MODULE_DIR"; exit 2; }
command -v swiftlint >/dev/null || { echo "FAIL: swiftlint not installed (brew install swiftlint)"; exit 2; }

FAILED=0

echo "== [1/2] Complexity gate (SwiftLint): $MODULE =="
if ! swiftlint lint --config "$LINT_CONFIG" --strict --quiet "$MODULE_DIR/Sources"; then
  echo "COMPLEXITY GATE: FAILED (violations above)"
  FAILED=1
else
  echo "COMPLEXITY GATE: OK"
fi

echo "== [2/2] Coverage gate (floor ${COV_FLOOR}%): $MODULE =="
cd "$MODULE_DIR"
if ! xcrun swift test --enable-code-coverage >/tmp/gauntlet-test-$MODULE.log 2>&1; then
  echo "COVERAGE GATE: FAILED - tests are red. Tail of log:"
  tail -20 /tmp/gauntlet-test-$MODULE.log
  exit 1
fi

BIN=$(find .build -name "${MODULE}PackageTests" -type f -path "*MacOS*" | head -1)
[ -z "$BIN" ] && BIN=$(find .build -name "${MODULE}PackageTests" -type f | head -1)
PROF=$(find .build -name "default.profdata" | head -1)
if [ -z "$BIN" ] || [ -z "$PROF" ]; then
  echo "COVERAGE GATE: FAILED - could not locate test binary or profdata under .build"
  exit 2
fi

PCT=$(xcrun llvm-cov export "$BIN" -instr-profile="$PROF" -summary-only \
        -ignore-filename-regex='Tests|\.build|Mocks' "Sources/$MODULE/" 2>/dev/null \
      | python3 -c 'import json,sys; print(round(json.load(sys.stdin)["data"][0]["totals"]["lines"]["percent"], 1))')

echo "Line coverage: ${PCT}% (floor: ${COV_FLOOR}%)"
if python3 -c "import sys; sys.exit(0 if float('$PCT') >= float('$COV_FLOOR') else 1)"; then
  echo "COVERAGE GATE: OK"
else
  echo "COVERAGE GATE: FAILED"
  # Show the least-covered files to point the cleaner at the gap:
  xcrun llvm-cov report "$BIN" -instr-profile="$PROF" \
    -ignore-filename-regex='Tests|\.build|Mocks' "Sources/$MODULE/" | sort -t'%' -k1 | head -15
  FAILED=1
fi

if [ "$FAILED" -eq 0 ]; then
  echo "== CRAP GATE PASSED: $MODULE =="
else
  echo "== CRAP GATE FAILED: $MODULE =="
fi
exit $FAILED
