#!/usr/bin/env python3
"""Apply reviewed CRAP waivers on top of the vendored scorer.

Uncle Bob's rule (swarm-forge six-pack): a single switch that answers one question
may stay over the CRAP threshold; do not split it into helpers that take booleans
the caller already knew. A per-function gate cannot tell such a switch from a
tangle, so the exception is written down, committed and reviewed instead.

    crap-waivers.py --waivers crap-waivers.txt -- <crap.py> <crap.py args...>

Waiver file, one per line (blank lines and # comments ignored):

    Sources/Billing/Rate.swift | Rate.label | one switch over the Rate enum, one case per rate

A waiver matches a scored function when the function's file ends with the path and
its name contains the function text. It only applies at 100% coverage, where the
score is the complexity alone: a waiver never hides untested code. Waivers that
match nothing over the threshold are reported as stale.

Exit 0 = gate passed. 1 = functions over threshold. 2 = could not measure.
Stdlib only, Python 3.8+.
"""
import argparse
import json
import subprocess
import sys
from pathlib import PurePosixPath


def load_waivers(path):
    waivers = []
    with open(path, encoding="utf-8") as handle:
        for number, raw in enumerate(handle, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            fields = [f.strip() for f in line.split("|", 2)]
            if len(fields) != 3 or not all(fields):
                raise ValueError(f"{path}:{number}: expected 'file | function | reason', got: {line}")
            waivers.append({"line": number, "file": fields[0], "function": fields[1], "reason": fields[2], "used": False})
    return waivers


def path_ends_with(path, suffix):
    whole, tail = PurePosixPath(path).parts, PurePosixPath(suffix).parts
    return len(tail) <= len(whole) and whole[-len(tail):] == tail


def matching(row, waivers):
    for waiver in waivers:
        if path_ends_with(row["file"], waiver["file"]) and waiver["function"] in row["name"]:
            return waiver
    return None


def judge(rows, threshold, waivers):
    """-> (failing rows with a note, waived rows with their waiver)."""
    failing, waived = [], []
    for row in rows:
        if row["crap"] <= threshold:
            continue
        waiver = matching(row, waivers)
        if waiver is None:
            failing.append((row, ""))
        elif row["coverage"] < 1.0:
            waiver["used"] = True
            failing.append((row, f"waiver line {waiver['line']} needs 100% coverage, has {row['coverage'] * 100:.1f}%"))
        else:
            waiver["used"] = True
            waived.append((row, waiver))
    return failing, waived


def location(row):
    return f"{PurePosixPath(row['file']).name}:{row['line']}  {row['name']}"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--" not in argv:
        print("usage: crap-waivers.py --waivers <file> --threshold N -- <crap.py> <args...>")
        return 2
    split = argv.index("--")
    parser = argparse.ArgumentParser()
    parser.add_argument("--waivers", required=True)
    parser.add_argument("--threshold", type=float, required=True)
    args = parser.parse_args(argv[:split])
    scorer = argv[split + 1:]
    try:
        waivers = load_waivers(args.waivers)
    except (OSError, ValueError) as exc:
        print(f"FAIL: {exc}")
        return 2

    done = subprocess.run([sys.executable, *scorer, "--threshold", str(args.threshold), "--json", "--all"],
                          capture_output=True, text=True)
    try:
        report = json.loads(done.stdout)
    except json.JSONDecodeError:
        print(f"FAIL: the scorer did not produce a report (exit {done.returncode}): {done.stderr.strip()}")
        return 2

    failing, waived = judge(report["functions"], args.threshold, waivers)
    print(f"   CRAP   CX     COV  LOCATION   (threshold {args.threshold:g}, {report['scored']} scored)")
    for row, note in sorted(failing, key=lambda f: -f[0]["crap"]):
        suffix = f"   <- {note}" if note else ""
        print(f"{row['crap']:7.1f}! {row['complexity']:3d} {row['coverage'] * 100:6.1f}%  {location(row)}{suffix}")
    for row, waiver in waived:
        print(f"{row['crap']:7.1f}w {row['complexity']:3d} {row['coverage'] * 100:6.1f}%  {location(row)}   waived: {waiver['reason']}")
    for waiver in waivers:
        if not waiver["used"]:
            print(f"STALE WAIVER {args.waivers}:{waiver['line']}: '{waiver['function']}' is not over the threshold; delete the line")
    if report.get("unmatched"):
        print(f"{report['unmatched']} function(s) had no coverage data and were scored as 0% covered.")
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main())
