#!/usr/bin/env python3
"""Scope a dryer duplicate report to the lines a change touched.

dryer (github.com/unclebob/dryer) reports every pair of structurally similar
functions in the trees it is given, and always exits 0. A gate needs a verdict,
and a story should answer only for the duplication it touched, not for pairs that
were already in the codebase. This script reads dryer's text report on stdin and
fails when a reported pair overlaps a line changed since --base.

    dryer --threshold 0.8 /abs/src | dry-scope.py --repo <root> --base <ref>
    dryer --threshold 0.8 /abs/src | dry-scope.py --repo <root>      (no base: every pair counts)

A pair is in scope when either side overlaps a changed line: lines added or edited
since --base in the working tree (tracked files) or any line of an untracked file.
Exit 0 = no duplicate in scope, 1 = duplicates in scope, 2 = could not measure.
Stdlib only, Python 3.8+.
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

PAIR = re.compile(r"^DUPLICATE score=([0-9.]+)\s*$")
SPAN = re.compile(r"^\s+(.+):(\d+)-(\d+)\s*$")
TARGET = re.compile(r"^\+\+\+ (?:b/)?(.*)$")
HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@")
WHOLE_FILE = None  # marker: every line of the file changed


def parse_report(text):
    """dryer text report -> [(score, [(path, start, end), (path, start, end)])]."""
    pairs, current = [], None
    for line in text.splitlines():
        head = PAIR.match(line)
        if head:
            current = (float(head.group(1)), [])
            pairs.append(current)
            continue
        span = SPAN.match(line)
        if span and current is not None and len(current[1]) < 2:
            current[1].append((span.group(1), int(span.group(2)), int(span.group(3))))
    broken = [p for p in pairs if len(p[1]) != 2]
    if broken:
        raise ValueError(f"unexpected dryer report shape near score={broken[0][0]}")
    return pairs


def parse_diff(text):
    """`git diff -U0` -> {path: set of new-side line numbers}."""
    changed, path = {}, None
    for line in text.splitlines():
        target = TARGET.match(line)
        if target:
            path = None if target.group(1) == "/dev/null" else target.group(1)
            if path is not None:
                changed.setdefault(path, set())
            continue
        hunk = HUNK.match(line)
        if hunk and path is not None:
            start = int(hunk.group(1))
            count = 1 if hunk.group(2) is None else int(hunk.group(2))
            if count == 0:
                # A pure deletion still edits the form it sat in: mark both neighbours.
                changed[path].update({max(start, 1), start + 1})
            else:
                changed[path].update(range(start, start + count))
    return changed


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout


def changed_lines(repo, base):
    git(repo, "rev-parse", "--verify", f"{base}^{{commit}}")
    changed = parse_diff(git(repo, "diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames", base, "--"))
    for path in git(repo, "ls-files", "--others", "--exclude-standard").splitlines():
        changed[path] = WHOLE_FILE
    return changed


def relative(path, repo):
    resolved = Path(path)
    if not resolved.is_absolute():
        resolved = repo / resolved
    try:
        return resolved.resolve().relative_to(repo).as_posix()
    except ValueError:
        return Path(path).as_posix()


def touches(side, changed, repo):
    path, start, end = side
    lines = changed.get(relative(path, repo), set())
    return lines is WHOLE_FILE or any(start <= n <= end for n in lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", required=True, help="repository root the report paths belong to")
    parser.add_argument("--base", help="only pairs touching lines changed since this ref fail")
    args = parser.parse_args(argv)
    repo = Path(args.repo).resolve()
    try:
        pairs = parse_report(sys.stdin.read())
        changed = changed_lines(repo, args.base) if args.base else None
    except (ValueError, RuntimeError) as exc:
        print(f"FAIL: {exc}")
        return 2

    in_scope, outside = [], 0
    for score, sides in pairs:
        if changed is None or any(touches(side, changed, repo) for side in sides):
            in_scope.append((score, sides))
        else:
            outside += 1
    for score, sides in sorted(in_scope, key=lambda p: -p[0]):
        left, right = (f"{relative(p, repo)}:{a}-{b}" for p, a, b in sides)
        print(f"  DUPLICATE {score:.2f}  {left}  <->  {right}")
    scope = f"touching lines changed since {args.base}" if args.base else "whole tree"
    print(f"duplicates {scope}: {len(in_scope)}")
    if outside:
        print(f"pre-existing pairs outside the change (not gated): {outside}")
    return 1 if in_scope else 0


if __name__ == "__main__":
    sys.exit(main())
