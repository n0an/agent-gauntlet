#!/usr/bin/env bash
# Sync the vendored CRAP scorer from its source of truth, n0an/crap-check.
#
# The gauntlet ships its own copy of crap.py so a target project needs nothing but
# scripts/gauntlet/ and python3: no second skill install, no harness-specific skill
# path, no network at gate time. The price is drift. This script pays it.
#
# Usage:
#   scripts/sync-crap.sh            pull crap.py + test_crap.py from crap-check main, run tests, show diff
#   scripts/sync-crap.sh --check    exit 1 if the vendored copy differs from crap-check main (CI-friendly)
#   CRAP_CHECK_REF=<sha|branch> scripts/sync-crap.sh    pin a specific upstream ref
#
# Maintainer tool. Not part of the skill folder, never copied into target projects.

set -euo pipefail

UPSTREAM="n0an/crap-check"
REF="${CRAP_CHECK_REF:-main}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST_PY="$ROOT/skills/agent-gauntlet/scripts/crap.py"
DEST_TEST="$ROOT/tests/test_crap.py"
CHECK=0; [ "${1:-}" = "--check" ] && CHECK=1

command -v python3 >/dev/null || { echo "FAIL: python3 required"; exit 2; }

SHA=$(git ls-remote "https://github.com/$UPSTREAM" "$REF" | cut -f1)
[ -n "$SHA" ] || SHA="$REF"   # a raw commit sha does not resolve via ls-remote; use it as-is
[ ${#SHA} -eq 40 ] || { echo "FAIL: could not resolve $UPSTREAM@$REF"; exit 2; }
RAW="https://raw.githubusercontent.com/$UPSTREAM/$SHA"

TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
curl -fsSL "$RAW/crap-check/scripts/crap.py" -o "$TMP/crap.py"
curl -fsSL "$RAW/tests/test_crap.py"        -o "$TMP/test_crap.py"
[ -s "$TMP/crap.py" ] && [ -s "$TMP/test_crap.py" ] || { echo "FAIL: empty download from $RAW"; exit 2; }

# Vendored copy = upstream file + one provenance line after the shebang. A comment
# between the shebang and the docstring keeps the module docstring intact.
PIN="# vendored from $UPSTREAM@${SHA:0:12} (sync: scripts/sync-crap.sh)"
{ sed -n 1p "$TMP/crap.py"; echo "$PIN"; sed -n '2,$p' "$TMP/crap.py"; } > "$TMP/crap.vendored.py"
# Tests are identical except for where the scorer lives in this repo.
sed 's#ROOT / "crap-check" / "scripts" / "crap.py"#ROOT / "skills" / "agent-gauntlet" / "scripts" / "crap.py"#' \
  "$TMP/test_crap.py" > "$TMP/test_crap.vendored.py"
grep -q '"skills" / "agent-gauntlet"' "$TMP/test_crap.vendored.py" \
  || { echo "FAIL: upstream test layout changed, SCRIPT path rewrite did not apply"; exit 2; }

strip_pin() { grep -v '^# vendored from ' "$1"; }
DRIFT=0
if ! diff -q <(strip_pin "$DEST_PY") "$TMP/crap.py" >/dev/null; then DRIFT=1; fi
if ! diff -q "$DEST_TEST" "$TMP/test_crap.vendored.py" >/dev/null; then DRIFT=1; fi
CURRENT_PIN=$(grep -o 'crap-check@[0-9a-f]*' "$DEST_PY" 2>/dev/null || echo "crap-check@(unpinned)")

if [ "$CHECK" -eq 1 ]; then
  if [ "$DRIFT" -eq 0 ]; then
    echo "OK: vendored crap.py and test_crap.py match $UPSTREAM@${SHA:0:12} ($CURRENT_PIN)"
    exit 0
  fi
  echo "DRIFT: vendored copy ($CURRENT_PIN) differs from $UPSTREAM@${SHA:0:12}"
  diff -u <(strip_pin "$DEST_PY") "$TMP/crap.py" | head -60 || true
  diff -u "$DEST_TEST" "$TMP/test_crap.vendored.py" | head -40 || true
  echo "Run scripts/sync-crap.sh to update."
  exit 1
fi

if [ "$DRIFT" -eq 0 ] && grep -q "crap-check@${SHA:0:12}" "$DEST_PY"; then
  echo "Already in sync with $UPSTREAM@${SHA:0:12}. Nothing to do."
  exit 0
fi

cp "$TMP/crap.vendored.py" "$DEST_PY"
cp "$TMP/test_crap.vendored.py" "$DEST_TEST"
chmod +x "$DEST_PY"

echo "== fixture tests against the new copy =="
python3 "$DEST_TEST"

echo "== synced to $UPSTREAM@${SHA:0:12} (was $CURRENT_PIN) =="
git -C "$ROOT" --no-pager diff --stat -- "$DEST_PY" "$DEST_TEST"
echo "Review with: git diff -- skills/agent-gauntlet/scripts/crap.py tests/test_crap.py"
