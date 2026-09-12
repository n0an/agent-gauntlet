#!/usr/bin/env python3
"""Capture mutation tool output and validate it cheaply at handoff (Python 3.8+, stdlib).

Adapter contract: muter-mutation-testing/muter@7f1f2584e0a27fc05c952a5c8cdd52b10cc9513f
See references/mutation-evidence.md for scope, schema, provenance and trust limits.
"""
import argparse
import fnmatch
import hashlib
import json
import re
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys


class EvidenceError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise EvidenceError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON key: " + key)
        result[key] = value
    return result


def decode(data):
    return json.loads(data, object_pairs_hook=unique_object,
                      parse_constant=lambda x: require(False, "invalid JSON constant: " + x))


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.PIPE)


def clean_head(repo):
    require(not git(repo, "status", "--porcelain", "-uall"), "worktree is dirty")
    return git(repo, "rev-parse", "HEAD").decode().strip()


def scope_for(repo, base, head):
    require(git(repo, "rev-parse", "--verify", base + "^{commit}").decode().strip() == base,
            "base must be a full commit SHA")
    git(repo, "merge-base", "--is-ancestor", base, head)
    paths = git(repo, "diff", "--no-renames", "--name-only", "--diff-filter=ACMT", "-z", base, head).decode().split("\0")
    # Deliberately fixed policy, not an agent-supplied include/exclude list.
    scope = sorted(p for p in paths if p.endswith(".swift") and
                   "Tests" not in PurePosixPath(p).parts and
                   PurePosixPath(p).name != "Package.swift" and not p.endswith("Tests.swift"))
    require(scope, "no changed production Swift files; zero/not-run mutation evidence is not accepted")
    for path in scope:
        require(not any(c in path for c in ",*?[]\n\r"), "unsupported Muter glob/comma path: " + path)
        require((repo / path).is_file() and not (repo / path).is_symlink(), "not a regular source file: " + path)
    diff = git(repo, "diff", "--no-ext-diff", "--no-textconv", "--binary", base, head, "--")
    return scope, digest(diff)


def relative_path(value):
    require(isinstance(value, str) and value and not value.startswith("/"), "expected relative path")
    p = PurePosixPath(value)
    require(".." not in p.parts and str(p) == value, "non-canonical path: " + value)
    return p


def partition(scope, modules):
    require(isinstance(modules, list) and modules and len(set(modules)) == len(modules), "invalid modules")
    for module in modules:
        relative_path(module)
    result = {module: [] for module in modules}
    for path in scope:
        owners = [m for m in modules if m == "." or path.startswith(m + "/")]
        require(len(owners) == 1, "each scope file must have exactly one module: " + path)
        result[owners[0]].append(path)
    require(all(result.values()), "module has no changed production Swift files")
    return result


def command_for(executable, module, scope, raw):
    files = [str(PurePosixPath(p).relative_to(module)) for p in scope]
    # Verified Run.swift, RunOptions.swift, ReportArguments.swift, RunArguments.swift.
    return [executable, "run", "--skip-update-check", "--skip-coverage", "--format", "json",
            "--output", str(raw), "--files-to-mutate", ",".join(files)]


def integer(value, name, minimum=0):
    require(type(value) is int and value >= minimum, "invalid integer: " + name)
    return value


def nonempty(value, name):
    require(isinstance(value, str) and value.strip(), "missing " + name)
    return value


def parse_muter(raw, module, scope):
    """Return stable mutant IDs -> statuses, validating raw counts and every scope file."""
    report = decode(raw)
    require(isinstance(report, dict), "Muter report must be an object")
    files = report["fileReports"]
    require(isinstance(files, list) and files, "empty fileReports")
    mutants, seen_files = {}, set()
    for file_report in files:
        operators = file_report["appliedOperators"]
        require(isinstance(operators, list) and operators, "file has no mutation results")
        file_paths, statuses = set(), []
        for op in operators:
            status = op["testSuiteOutcome"]
            require(status in ("failed", "runtimeError", "passed"),
                    "unacceptable/unknown Muter status: " + str(status))
            point = op["mutationPoint"]
            path = nonempty(point["filePath"], "mutation filePath")
            # Muter reports its temporary project paths, not the original checkout.
            matches = [p for p in scope if path.endswith("/" + str(PurePosixPath(p).relative_to(module)))]
            require(len(matches) == 1, "out-of-scope or ambiguous mutation path: " + path)
            source = matches[0]
            require(file_report["fileName"] == PurePosixPath(source).name, "fileName/path mismatch")
            line = integer(point["position"]["line"], "line", 1)
            column = integer(point["position"]["column"], "column", 1)
            operator = nonempty(point["mutationOperatorId"], "mutationOperatorId")
            snapshot = op["mutationSnapshot"]
            require(isinstance(snapshot, dict) and all(isinstance(snapshot[k], str) for k in ("before", "after", "description")),
                    "missing mutation snapshot")
            identity = digest(encode([source, line, column, operator, snapshot]))
            require(identity not in mutants, "duplicate mutant identity")
            mutants[identity] = status
            file_paths.add(source)
            statuses.append(status)
        require(len(file_paths) == 1 and not (file_paths & seen_files), "duplicate/mixed file report")
        seen_files.update(file_paths)
        killed = sum(s != "passed" for s in statuses)
        require(integer(file_report["mutationScore"], "file mutationScore") == int(killed / len(statuses) * 100),
                "file mutationScore mismatch")
    require(seen_files == set(scope), "report omits scoped source files")
    total, killed = len(mutants), sum(s != "passed" for s in mutants.values())
    require(integer(report["totalAppliedMutationOperators"], "total") == total, "total count mismatch")
    require(integer(report["numberOfKilledMutants"], "killed") == killed, "killed count mismatch")
    require(integer(report["globalMutationScore"], "globalMutationScore") == int(killed / total * 100), "global score mismatch")
    nonempty(report["timeElapsed"], "timeElapsed")
    return mutants


def load_bundle(bundle, repo, base, head, enforce_waivers=True):
    require(bundle.is_dir() and not bundle.is_symlink(), "missing/unsafe mutation bundle: " + str(bundle))
    blobs = {}
    for p in bundle.iterdir():
        require(p.is_file() and not p.is_symlink(), "bundle must contain only regular files")
        blobs[p.name] = p.read_bytes()
    manifest = decode(blobs["manifest.json"])
    require(isinstance(manifest, dict), "manifest must be an object")
    if manifest.get("adapter") == "mutation-testing-report":
        return load_standard_bundle(blobs, manifest, repo, base, head, enforce_waivers)
    require(type(manifest["schema"]) is int and manifest["schema"] == 1 and manifest["adapter"] == "muter-v16", "unknown evidence schema/adapter")
    require(manifest["commit"] == head and manifest["base"] == base, "stale mutation commit/base")
    scope, diff_hash = scope_for(repo, base, head)
    require(manifest["scope"] == scope and manifest["diff_sha256"] == diff_hash, "stale mutation scope/diff")
    modules = partition(scope, manifest["modules"])
    require(manifest["worktree"] == str(repo), "mutation worktree provenance mismatch")
    version = decode(blobs["version.json"])
    require(version == {"stdout": "16", "exit_code": 0} and type(version["exit_code"]) is int,
            "unsupported Muter version")
    nonempty(manifest["executable"], "executable")
    binary_hash = manifest["executable_sha256"]
    require(isinstance(binary_hash, str) and len(binary_hash) == 64 and all(c in "0123456789abcdef" for c in binary_hash), "invalid executable hash")
    expected = {"manifest.json", "waivers.json", "version.json"}
    mutants = {}
    require(len(manifest["runs"]) == len(modules), "missing module runs")
    for i, (module, module_scope) in enumerate(modules.items()):
        run = manifest["runs"][i]
        raw, log, config = "raw-%d.json" % i, "run-%d.log" % i, "config-%d.yml" % i
        expected.update((raw, log, config))
        require(run["module"] == module and type(run["exit_code"]) is int and run["exit_code"] == 0, "unsuccessful module run")
        require(run["argv"] == command_for(manifest["executable"], module, module_scope, Path(manifest["output"]) / raw), "unexpected Muter invocation")
        require(blobs[config] == (repo / module / "muter.conf.yml").read_bytes(), "stale Muter configuration")
        results = parse_muter(blobs[raw], module, module_scope)
        require(not (mutants.keys() & results.keys()), "duplicate module results")
        mutants.update(results)
    require(set(blobs) == expected, "missing or unexpected evidence files")
    require(set(manifest["artifacts"]) == expected - {"manifest.json", "waivers.json"}, "missing artifact provenance")
    for name, sha in manifest["artifacts"].items():
        require(digest(blobs[name]) == sha, "artifact hash mismatch: " + name)
    return finish_bundle(blobs, mutants, enforce_waivers)


def finish_bundle(blobs, mutants, enforce_waivers):
    """Adapter-independent survivor policy and artifact fingerprint."""
    require(mutants, "zero/not-run mutation evidence is not accepted")
    waivers = decode(blobs["waivers.json"])
    require(isinstance(waivers, list), "waivers must be a list")
    waived = set()
    for waiver in waivers:
        require(set(waiver) == {"id", "category", "reason", "reviewed_by"}, "invalid waiver fields")
        identity = waiver["id"]
        require(identity in mutants and mutants[identity] == "passed" and identity not in waived, "waiver must name a unique surviving mutant")
        require(waiver["category"] in ("equivalent", "telemetry"), "invalid waiver category")
        nonempty(waiver["reason"], "waiver reason")
        nonempty(waiver["reviewed_by"], "waiver reviewer")
        waived.add(identity)
    survivors = {k for k, v in mutants.items() if v == "passed"}
    if enforce_waivers:
        require(survivors == waived, "unjustified survivors: " + ", ".join(sorted(survivors - waived)))
    summary = {"total": len(mutants), "killed": len(mutants) - len(survivors), "waived": len(waived),
               "survivor_ids": sorted(survivors)}
    fingerprint = digest(encode({name: digest(data) for name, data in blobs.items()}))
    return fingerprint, blobs, summary


def report_config(repo, path, head):
    """The project's committed policy selects source scope and real tool command."""
    relative_path(path)
    config_path = repo / path
    require(config_path.is_file() and not config_path.is_symlink(), "unsafe runner config")
    raw = config_path.read_bytes()
    require(git(repo, "show", head + ":" + path) == raw, "commit runner config before capture")
    config = decode(raw)
    require(set(config) == {"include", "exclude", "command"}, "invalid runner config fields")
    for name in ("include", "exclude", "command"):
        require(isinstance(config[name], list) and all(isinstance(s, str) and s.strip() for s in config[name]), "invalid " + name)
    require(config["include"] and config["command"], "include and command cannot be empty")
    require(any("{report}" in s for s in config["command"]), "command must use {report}")
    require(any("{scope_file}" in s for s in config["command"]), "command must use {scope_file}")
    return config, raw


def standard_scope(repo, base, head, config):
    require(git(repo, "rev-parse", "--verify", base + "^{commit}").decode().strip() == base, "base must be a full commit SHA")
    git(repo, "merge-base", "--is-ancestor", base, head)
    paths = git(repo, "diff", "--no-renames", "--name-only", "--diff-filter=ACMT", "-z", base, head).decode().split("\0")
    scope = sorted(p for p in paths if p and any(fnmatch.fnmatchcase(p, g) for g in config["include"])
                   and not any(fnmatch.fnmatchcase(p, g) for g in config["exclude"]))
    require(scope, "no changed production files in configured scope; cannot pass hardener")
    for path in scope:
        relative_path(path)
        require((repo / path).is_file() and not (repo / path).is_symlink(), "unsafe source path")
    return scope, digest(git(repo, "diff", "--no-ext-diff", "--no-textconv", "--binary", base, head, "--"))


def report_argv(config, output):
    return [s.replace("{report}", str(output / "raw.json")).replace("{scope_file}", str(output / "scope.json")) for s in config["command"]]


def parse_standard_report(raw, scope, repo):
    """Validate evidence subset of Mutation Testing Report schema v1/v2, not optional UI properties."""
    report = decode(raw)
    require(isinstance(report, dict), "mutation report must be an object")
    require(isinstance(report.get("schemaVersion"), str) and
            re.fullmatch(r"[12](?:\.(?:0|[1-9][0-9]*)){0,2}", report["schemaVersion"]), "unsupported report version")
    thresholds = report["thresholds"]
    require(isinstance(thresholds, dict), "invalid thresholds")
    for key in ("high", "low"):
        require(integer(thresholds[key], key) <= 100, "invalid threshold")
    files = report["files"]
    require(isinstance(files, dict) and set(files) == set(scope), "report scope mismatch/omitted files")
    mutants, ids = {}, set()
    for path, file in files.items():
        relative_path(path)
        nonempty(file["language"], "source language")
        source = (repo / path).read_text(encoding="utf-8")
        require(file["source"] == source, "stale report source: " + path)
        items = file["mutants"]
        require(isinstance(items, list) and items, "scoped file has no mutation results")
        for mutant in items:
            tool_id = nonempty(mutant["id"], "mutant id")
            require((path, tool_id) not in ids, "duplicate mutant id")
            ids.add((path, tool_id))
            status = mutant["status"]
            require(status in ("Killed", "Survived"), "unexecuted/unknown mutant status: " + str(status))
            location = mutant["location"]
            positions, lines = [], source.split("\n")
            for key in ("start", "end"):
                pos = location[key]
                line, column = integer(pos["line"], "line", 1), integer(pos["column"], "column", 1)
                require(line <= len(lines), "mutation outside source lines")
                require(column <= len(lines[line - 1].encode("utf-16-le")) // 2 + 1, "mutation outside source columns")
                positions.append((line, column))
            require(positions[0] <= positions[1], "reversed mutation location")
            operator = nonempty(mutant["mutatorName"], "mutatorName")
            require("replacement" not in mutant or isinstance(mutant["replacement"], str), "invalid replacement")
            identity = digest(encode([path, tool_id, location, operator, mutant.get("replacement")]))
            mutants[identity] = "failed" if status == "Killed" else "passed"
    require(mutants, "empty mutation report")
    return mutants


def load_standard_bundle(blobs, manifest, repo, base, head, enforce_waivers):
    require(type(manifest["schema"]) is int and manifest["schema"] == 1, "unknown evidence schema")
    expected = {"manifest.json", "waivers.json", "config.json", "scope.json", "raw.json", "run.log"}
    require(set(blobs) == expected, "missing or unexpected evidence files")
    require(manifest["commit"] == head and manifest["base"] == base, "stale mutation commit/base")
    require(manifest["worktree"] == str(repo), "mutation worktree provenance mismatch")
    config, config_raw = report_config(repo, manifest["config"], head)
    require(config_raw == blobs["config.json"], "stale runner config")
    scope, diff_hash = standard_scope(repo, base, head, config)
    require(scope == manifest["scope"] == decode(blobs["scope.json"]), "mutation scope mismatch")
    require(diff_hash == manifest["diff_sha256"], "stale mutation diff")
    require(manifest["argv"] == report_argv(config, Path(manifest["output"])), "unexpected runner invocation")
    require(type(manifest["exit_code"]) is int and manifest["exit_code"] == 0, "unsuccessful mutation command")
    require(set(manifest["artifacts"]) == expected - {"manifest.json", "waivers.json"}, "missing artifact provenance")
    for name, sha in manifest["artifacts"].items():
        require(digest(blobs[name]) == sha, "artifact hash mismatch: " + name)
    return finish_bundle(blobs, parse_standard_report(blobs["raw.json"], scope, repo), enforce_waivers)


def capture_report(args):
    repo = args.repo.resolve()
    head = clean_head(repo)
    config, config_raw = report_config(repo, args.config, head)
    scope, diff_hash = standard_scope(repo, args.base, head, config)
    output = (repo / args.output).resolve()
    require(repo / ".gauntlet" in output.parents, "output must be under worktree .gauntlet/")
    require(not output.exists(), "output already exists; use a fresh --output")
    output.mkdir(parents=True)
    (output / "config.json").write_bytes(config_raw)
    (output / "scope.json").write_bytes(encode(scope))
    (output / "waivers.json").write_bytes(encode([]))
    argv = report_argv(config, output)
    with (output / "run.log").open("wb") as log:
        result = subprocess.run(argv, cwd=repo, stdout=log, stderr=subprocess.STDOUT)
    require(result.returncode == 0, "mutation command failed; inspect " + str(output / "run.log"))
    require(clean_head(repo) == head, "HEAD changed during mutation run")
    manifest = {"schema": 1, "adapter": "mutation-testing-report", "commit": head, "base": args.base,
                "config": args.config, "scope": scope, "diff_sha256": diff_hash, "worktree": str(repo),
                "output": str(output), "argv": argv, "exit_code": result.returncode,
                "artifacts": {p.name: digest(p.read_bytes()) for p in output.iterdir() if p.name != "waivers.json"}}
    (output / "manifest.json").write_bytes(encode(manifest))
    _, _, summary = load_bundle(output, repo, args.base, head, enforce_waivers=False)
    print(json.dumps({"bundle": str(output), **summary}, sort_keys=True))


def capture(args):
    repo = args.repo.resolve()
    head = clean_head(repo)
    scope, diff_hash = scope_for(repo, args.base, head)
    modules = partition(scope, args.module or ["."])
    executable = shutil.which(args.muter)
    require(executable, "Muter executable not found")
    executable = str(Path(executable).resolve())
    binary_hash = digest(Path(executable).read_bytes())
    version = subprocess.run([executable, "--version"], capture_output=True, text=True, check=True)
    require(version.stdout.strip() == "16", "adapter supports Muter version 16 only")
    output = (repo / args.output).resolve()
    require(repo / ".gauntlet" in output.parents, "capture output must be under worktree .gauntlet/")
    require(not output.exists(), "output already exists; use a new --output for each attempt")
    output.mkdir(parents=True)
    (output / "version.json").write_bytes(encode({"stdout": version.stdout.strip(), "exit_code": version.returncode}))
    (output / "waivers.json").write_bytes(encode([]))
    runs = []
    for i, (module, module_scope) in enumerate(modules.items()):
        config_path = repo / module / "muter.conf.yml"
        require(not config_path.is_symlink(), "configuration must not be a symlink")
        config = config_path.read_bytes()
        require(git(repo, "show", head + ":" + str(config_path.relative_to(repo))) == config, "commit Muter config before capture")
        (output / ("config-%d.yml" % i)).write_bytes(config)
        argv = command_for(executable, module, module_scope, output / ("raw-%d.json" % i))
        with (output / ("run-%d.log" % i)).open("wb") as log:
            result = subprocess.run(argv, cwd=repo / module, stdout=log, stderr=subprocess.STDOUT)
        runs.append({"module": module, "argv": argv, "exit_code": result.returncode})
        require(result.returncode == 0, "Muter failed; see " + str(output))
    require(clean_head(repo) == head, "HEAD changed during mutation run")
    require(digest(Path(executable).read_bytes()) == binary_hash, "Muter executable changed during capture")
    manifest = {"schema": 1, "adapter": "muter-v16", "commit": head, "base": args.base,
                "scope": scope, "diff_sha256": diff_hash, "modules": list(modules),
                "worktree": str(repo), "output": str(output), "executable": executable,
                "executable_sha256": binary_hash, "runs": runs,
                "artifacts": {p.name: digest(p.read_bytes()) for p in output.iterdir() if p.name != "waivers.json"}}
    (output / "manifest.json").write_bytes(encode(manifest))
    _, _, summary = load_bundle(output, repo, args.base, head, enforce_waivers=False)
    print(json.dumps({"bundle": str(output), **summary}, sort_keys=True))


def validate(args):
    repo = args.repo.resolve()
    require(clean_head(repo) == args.head, "HEAD changed after gate")
    fingerprint, blobs, summary = load_bundle(args.bundle.absolute(), repo, args.base, args.head)
    if args.archive:
        archive = args.archive / fingerprint
        require(not archive.is_symlink(), "unsafe archive directory")
        archive.mkdir(parents=True, exist_ok=True)
        # Reconstruct from already validated bytes: never recopy mutable source files.
        for name, data in blobs.items():
            path = archive / name
            require(not path.is_symlink(), "unsafe archive file")
            if path.exists():
                require(path.read_bytes() == data, "archived evidence changed")
            else:
                path.write_bytes(data)
    print(fingerprint)
    print("MUTATION PASS: " + json.dumps(summary, sort_keys=True), file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run-muter", help="capture one real Muter run per module on a clean committed tree")
    run.add_argument("--repo", type=Path, default=Path.cwd())
    run.add_argument("--base", required=True)
    run.add_argument("--module", action="append", help="repo-relative module root; repeat for disjoint modules")
    run.add_argument("--muter", default="muter")
    run.add_argument("--output", default=".gauntlet/mutation")
    generic = sub.add_parser("run-report", help="capture configured command producing Mutation Testing Report v1/v2 JSON")
    generic.add_argument("--repo", type=Path, default=Path.cwd())
    generic.add_argument("--base", required=True)
    generic.add_argument("--config", required=True, help="committed repo-relative runner policy JSON")
    generic.add_argument("--output", default=".gauntlet/mutation")
    check = sub.add_parser("validate", help="cheap handoff validation; never invokes Muter")
    check.add_argument("--repo", required=True, type=Path)
    check.add_argument("--base", required=True)
    check.add_argument("--head", required=True)
    check.add_argument("--bundle", required=True, type=Path)
    check.add_argument("--archive", type=Path)
    args = parser.parse_args()
    try:
        {"run-muter": capture, "run-report": capture_report, "validate": validate}[args.command](args)
    except (EvidenceError, OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
        print("MUTATION REFUSED: " + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
