from __future__ import annotations

import json
import operator
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from glob import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, Unpack

from .cache import (
    cache_entries,
    context_directory,
    context_identity,
    executable_digest,
    file_digest,
    input_digest,
    locked,
    read_result,
    validate_inputs,
    write_result,
)
from .dependencies import clang_arguments, compiler_dependencies, needs_native_command
from .engine import Finding
from .headercheck import removal_required
from .parallel import ordered_map, parallelism
from .process import EVIDENCE, Failure, command_log, require
from .process import compiler_run as run
from .qt import qt_mapping
from .read_mode import parser_identity, read_arguments
from .standard import standard_mapping

if TYPE_CHECKING:
    from collections.abc import Callable

    from .scope import Scope


class IncludeOptions(TypedDict):
    fix: bool
    completed: NotRequired[set[int] | None]
    artifacts: NotRequired[Path | None]
    applicable: NotRequired[set[int] | None]
    dependencies: NotRequired[dict[int, set[str]] | None]


def context_mappings(entry: dict[str, Any], executable: str, arguments: list[str]) -> list[str]:
    try:
        dependencies = entry.get("lintmax-cache", {}).get(
            "dependencies",
            entry.get("lintmax-iwyu-judged-dependencies"),
        )
        if dependencies is None:
            dependencies = compiler_dependencies(entry, [executable, "-E", "-fdirectives-only", *arguments])
        mapping = qt_mapping([executable, *arguments], Path(entry["directory"]), executable, dependencies)
        return [*mapping, *standard_mapping(dependencies, executable)]
    except Failure as error:
        msg = f"IWYU analysis blocked: {error}"
        raise Failure(msg) from error


def suggestions(entry: dict[str, Any], executable: str, headers: list[str]) -> dict[str, list[tuple[str, int, str]]]:
    entry = include_entry(entry, executable)
    checks = [argument for header in headers for argument in ("-Xiwyu", f"--check_also=*/{escape(header)}")]
    arguments = iwyu_arguments(entry, executable)
    directory = Path(entry["directory"])
    mapping = context_mappings(entry, executable, arguments)
    mappings = {
        argument: file_digest(Path(argument.split("=", 1)[1])) for argument in mapping if "--mapping_file=" in argument
    }
    cached = context_directory(
        entry,
        "IWYU",
        executable,
        [arguments, checks, mappings, parser_identity()],
    )
    saved = read_result(cached)
    entry["lintmax-hit-IWYU"] = saved is not None
    if saved is not None:
        return verified_reports(entry, saved["output"], directory)
    result = run([executable, "-Xiwyu", "--error=1", "-Xiwyu", "--verbose=3", *mapping, *checks, *arguments], directory)
    output = result.stdout + result.stderr
    if result.returncode not in {0, 1} or re.search(r"(?:fatal )?error:", output):
        if EVIDENCE.get() is not None:
            command_log(result, directory)
        msg = f"IWYU analysis blocked: {output}"
        raise Failure(msg)
    reports = verified_reports(entry, output, directory)
    validate_inputs(entry)
    write_result(cached, {"output": output})
    return reports


def verified_reports(entry: dict[str, Any], output: str, directory: Path) -> dict[str, list[tuple[str, int, str]]]:
    return verified_edits(entry, parse_reports(output, directory))


def verified_edits(
    entry: dict[str, Any],
    reports: dict[str, list[tuple[str, int, str]]],
) -> dict[str, list[tuple[str, int, str]]]:
    accepted: dict[Path, tuple[set[int], list[str]]] = {}
    for name, items in reports.items():
        path = Path(name)
        additions = [text for kind, _, text in items if kind == "add"]
        reports[name] = [
            (kind, number, text)
            for kind, number, text in items
            if kind != "remove" or not removal_required(entry, path, number, additions, accepted=accepted)
        ]
    return reports


def compiler_args(entry: dict[str, Any]) -> list[str]:
    original = read_arguments(entry.get("lintmax-iwyu-arguments", entry["arguments"]), Path(entry["directory"]))
    return original[1:]


def iwyu_arguments(entry: dict[str, Any], executable: str) -> list[str]:
    original = entry.get("lintmax-iwyu-arguments", entry["arguments"])
    return clang_arguments(entry, executable, [original[0], *compiler_args(entry)])[1:]


def matching_include_scan(entry: dict[str, Any], arguments: list[str], saved: dict[str, Any]) -> bool:
    command = [arguments[0], "-M", "-MT", "lintmax", "-MF", "-", *arguments[3:]]
    return bool(
        saved["command"] == command
        and saved["directory"] == entry["directory"]
        and saved["compiler"] == executable_digest(arguments[0], Path(entry["directory"]))
        and str(Path(entry["file"]).resolve()) in saved["fingerprints"],
    )


def include_fingerprints(entry: dict[str, Any], arguments: list[str]) -> dict[str, tuple[str, bool]]:
    saved = entry.get("lintmax-iwyu-dependency-scan")
    if saved is not None and not needs_native_command(arguments) and matching_include_scan(entry, arguments, saved):
        fingerprints = {str(name): input_digest(Path(name)) for name in saved["fingerprints"]}
        if fingerprints == saved["fingerprints"]:
            return fingerprints
    if needs_native_command(arguments):
        resolved: dict[str, Any] = {}
        dependencies = compiler_dependencies(entry, arguments, resolved=resolved)
        entry["lintmax-iwyu-resolved-command"] = resolved
    else:
        dependencies = compiler_dependencies(entry, arguments)
    return {path: input_digest(Path(path)) for path in dependencies}


def include_entry(entry: dict[str, Any], executable: str) -> dict[str, Any]:
    if entry.get("lintmax-iwyu-prepared"):
        return entry
    entry = {
        **entry,
        "arguments": entry.get("lintmax-iwyu-arguments", entry["arguments"]),
        "lintmax-iwyu-prepared": True,
    }
    if "lintmax-cache" in entry:
        arguments = [executable, "-E", "-fdirectives-only", *iwyu_arguments(entry, executable)]
        fingerprints = include_fingerprints(entry, arguments)
        dependencies = sorted(fingerprints)
        metadata = entry["lintmax-cache"]
        entry["lintmax-cache"] = {
            **metadata,
            "identity": context_identity(
                {
                    "file": entry["file"],
                    "directory": entry["directory"],
                    "compiler": executable_digest(arguments[0], Path(entry["directory"])),
                    "arguments": arguments,
                    **(
                        {"resolved-command": entry["lintmax-iwyu-resolved-command"]}
                        if needs_native_command(arguments)
                        else {}
                    ),
                    "volatile": time.time_ns()
                    if any(value[1] for value in fingerprints.values())
                    or any(
                        token in str([arguments, entry.get("lintmax-iwyu-resolved-command")])
                        for token in ("__DATE__", "__TIME__", "__TIMESTAMP__")
                    )
                    else None,
                },
                {path: value[0] for path, value in fingerprints.items()},
            ),
            "dependencies": dependencies,
            "digests": {path: value[0] for path, value in fingerprints.items()},
        }
    return entry


def report_uses(output: str, directory: Path) -> tuple[dict[str, list[tuple[str, int, str]]], list[tuple[str, int, str]]]:
    reports: dict[str, list[tuple[str, int, str]]] = {}
    declarations: list[tuple[str, int, str]] = []
    for line in output.splitlines():
        use = re.match(r'^(.*?):(\d+):\d+: warning: .* is defined in ([<"].*?[>"]), which isn.t directly #included', line)
        if use:
            reports.setdefault(str((directory / use[1]).resolve()), []).append(
                ("use", int(use[2]), "#include " + use[3]),
            )
        declaration = re.match(r"^(.*?):(\d+):\d+: warning: (.*?) needs a declaration,", line)
        if declaration:
            declarations.append((str((directory / declaration[1]).resolve()), int(declaration[2]), declaration[3]))
    return reports, declarations


def parse_reports(output: str, directory: Path) -> dict[str, list[tuple[str, int, str]]]:
    reports, declarations = report_uses(output, directory)
    current = None
    kind = ""
    complete = "has correct #includes/fwd-decls" in output
    for line in output.splitlines():
        match = re.match(r"^(.*?) should (add|remove) these lines:$", line)
        if match:
            path = (directory / match[1]).resolve()
            current = str(path)
            kind = match[2]
            reports.setdefault(current, [])
            complete = True
        elif line.startswith("The full include-list for") or line == "---":
            current = None
        elif current is not None and line.strip():
            location = re.search(r"// lines (\d+)-\d+", line)
            text = re.sub(r"\s+//.*$", "", line.removeprefix("- ")).strip()
            reports[current].append((kind, int(location[1]) if location else 0, text))
    if not complete:
        msg = f"IWYU did not finish analysis: {output}"
        raise Failure(msg)
    for path, number, symbol in declarations:
        additions = [text for action, _, text in reports.get(path, []) if action == "add" and not text.startswith("#")]
        for text in additions:
            if all(re.search(rf"\b{re.escape(part)}\b", text) for part in symbol.split("::")):
                reports[path].append(("use", number, text))
    return reports


def context_reports(
    scope: Scope,
    entry: dict[str, Any],
    executable: str,
    headers: list[str],
    baseline: Path,
) -> tuple[dict[str, list[tuple[str, int, str]]], dict[str, list[tuple[str, int, str]]]] | Exception:
    error = entry.get("lintmax-iwyu-preparation-error")
    if isinstance(error, Exception):
        return error
    try:
        result = cached_reports(scope, entry, executable, headers, baseline)
    except (Failure, OSError, ValueError, KeyError, TypeError) as error:
        return error
    else:
        return result


def restore_reports(payload: dict[str, Any], root: Path) -> dict[str, list[tuple[str, int, str]]]:
    return {
        str(root / name): [(str(kind), int(line), str(text)) for kind, line, text in items]
        for name, items in payload.items()
    }


def cached_reports(
    scope: Scope,
    entry: dict[str, Any],
    executable: str,
    headers: list[str],
    baseline: Path,
) -> tuple[dict[str, list[tuple[str, int, str]]], dict[str, list[tuple[str, int, str]]]]:
    caller = entry
    entry = include_entry(entry, executable)
    if caller.get("lintmax-collect-dependencies"):
        dependencies = entry.get("lintmax-cache", {}).get("dependencies", entry.get("lintmax-iwyu-judged-dependencies"))
        if dependencies is None:
            arguments = [executable, "-E", "-fdirectives-only", *iwyu_arguments(entry, executable)]
            dependencies = compiler_dependencies(entry, arguments)
        entry["lintmax-iwyu-judged-dependencies"] = dependencies
        caller["lintmax-iwyu-judged-dependencies"] = dependencies
    report = suggestions(entry, executable, headers)
    allowed = {str(scope.root / header) for header in headers}
    for name in list(report):
        if Path(name).suffix.lower() in {".h", ".hh", ".hpp", ".hxx"} and name not in allowed:
            del report[name]
    caller["lintmax-hit-IWYU"] = entry.get("lintmax-hit-IWYU", False)
    validate_report_uses(scope, report)
    scoped = report_edits(scope, report, {}, baseline)
    cached = context_directory(entry, "IWYU-verdict", executable, scoped)
    saved = read_result(cached)
    if saved is None:
        safe = verified_edits(entry, {name: list(items) for name, items in scoped.items()})
        write_result(cached, {"safe": safe})
    else:
        safe = restore_reports(saved["safe"], scope.root)
    for name, items in report.items():
        report[name] = [item for item in items if item not in scoped.get(name, []) or item in safe.get(name, [])]
    old: dict[str, list[tuple[str, int, str]]] = {}
    return report, old


def validate_report_uses(scope: Scope, report: dict[str, list[tuple[str, int, str]]]) -> None:
    for name, items in report.items():
        try:
            relative = Path(name).relative_to(scope.root).as_posix()
        except ValueError:
            continue
        if relative not in scope.lines or scope.lines[relative] is None or scope.lines[relative] == []:
            continue
        uses = {text for kind, _, text in items if kind == "use"}
        anchors = [number for kind, number, _ in items if kind == "remove" and scope.contains(name, number)]
        anchors.extend(
            number
            for number, line in enumerate(Path(name).read_text(encoding="utf-8").splitlines(), 1)
            if scope.contains(name, number) and re.match(r"^\s*#\s*include\b", line)
        )
        for kind, _, text in list(items):
            if kind == "add" and text not in uses:
                items.extend(("use", number, text) for number in anchors)


def prepare_baseline(scope: Scope, baseline: Path) -> None:
    with locked(baseline.parent):
        if not baseline.exists():
            require(["git", "clone", "--quiet", "--shared", "--no-checkout", str(scope.root), str(baseline)], scope.root)
            require(["git", "checkout", "--quiet", "--detach", str(scope.base)], baseline)


def compare_reports(
    scope: Scope,
    entry: dict[str, Any],
    executable: str,
    headers: list[str],
    baseline: Path,
) -> tuple[dict[str, list[tuple[str, int, str]]], dict[str, list[tuple[str, int, str]]]]:
    report = suggestions(entry, executable, headers)
    old: dict[str, list[tuple[str, int, str]]] = {}
    original = Path(entry["file"]).resolve()
    try:
        relative = original.relative_to(scope.root)
    except ValueError:
        relative = None
    differential = {str(scope.root / name) for name, spans in scope.lines.items() if spans is not None and spans != []}
    compare = any(name in differential and any(kind == "add" for kind, _, _ in items) for name, items in report.items())
    if scope.base is not None and compare and relative is not None:
        prepare_baseline(scope, baseline)
    if scope.base is not None and compare and relative is not None and (baseline / relative).is_file():
        baseline_entry = dict(entry)
        baseline_entry.pop("lintmax-cache", None)
        baseline_entry["file"] = str(baseline / relative)
        for key in ("arguments", "lintmax-iwyu-arguments"):
            if key in entry:
                baseline_entry[key] = [
                    str(baseline / relative) if arg == str(original) else baseline_arg(arg, scope.root, baseline)
                    for arg in entry[key]
                ]
        baseline_entry["directory"] = str(baseline) if Path(entry["directory"]) == scope.root else entry["directory"]
        old = suggestions(baseline_entry, executable, [name for name in headers if (baseline / name).is_file()])
    return report, old


def report_edits(
    scope: Scope,
    report: dict[str, list[tuple[str, int, str]]],
    _old: dict[str, list[tuple[str, int, str]]],
    _baseline: Path,
) -> dict[str, list[tuple[str, int, str]]]:
    edits: dict[str, list[tuple[str, int, str]]] = {}
    for name, items in report.items():
        try:
            relative_name = Path(name).relative_to(scope.root).as_posix()
        except ValueError:
            continue
        if relative_name not in scope.lines or scope.lines[relative_name] == []:
            continue
        used = {text for kind, line, text in items if kind == "use" and scope.contains(name, line)}
        for kind, number, text in items:
            if kind == "use":
                continue
            line = number
            if kind == "remove" and not scope.contains(name, line):
                continue
            if kind == "add" and scope.lines[relative_name] is not None and text not in used:
                continue
            if kind == "add" and scope.lines[relative_name] is not None:
                line = min(
                    number
                    for action, number, include in items
                    if action == "use" and include == text and scope.contains(name, number)
                )
            edits.setdefault(name, []).append((kind, line, text))
    return edits


def matches_removal(line: str, text: str) -> bool:
    if line == text:
        return True
    declaration = re.fullmatch(r"(?:namespace [\w:]+ \{ )+((?:class|struct|union) \w+;)(?: \})+", text)
    return declaration is not None and str(declaration[1]) == line and text.count("{") == text.count("}")


def apply_edits(scope: Scope, edits: dict[str, set[tuple[str, int, str]]]) -> list[Finding]:
    findings = []
    for name, items in edits.items():
        path = Path(name)
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        line_numbers = list(range(1, len(lines) + 1))
        for kind, line, text in sorted(items, key=operator.itemgetter(1), reverse=True):
            if kind == "remove":
                if not matches_removal(lines[line - 1].strip(), text):
                    msg = f"IWYU removal mismatch: {name}:{line}"
                    raise Failure(msg)
                del lines[line - 1]
                del line_numbers[line - 1]
        additions = sorted({text + "\n" for kind, _, text in items if kind == "add"})
        if additions:
            unplaced = insert_additions(scope, path, lines, additions, line_numbers)
            findings.extend(unplaced)
            if unplaced:
                continue
        path.write_text("".join(lines), encoding="utf-8")
    return findings


def insert_additions(
    scope: Scope,
    path: Path,
    lines: list[str],
    additions: list[str],
    line_numbers: list[int],
) -> list[Finding]:
    spans = scope.lines[path.relative_to(scope.root).as_posix()]
    position = (
        0
        if spans is None
        else next(
            (
                index
                for index, line in enumerate(lines)
                if scope.contains(path, line_numbers[index]) and re.match(r"^\s*#\s*include\b", line)
            ),
            -1,
        )
    )
    if position < 0:
        return [Finding("IWYU", path.relative_to(scope.root).as_posix(), 0, "add", text.rstrip()) for text in additions]
    lines[position:position] = additions
    return []


def record_dependencies(
    index: int,
    entry: dict[str, Any],
    result: object,
    dependencies: dict[int, set[str]] | None,
) -> Failure | None:
    if dependencies is None or result is None or isinstance(result, Exception):
        return None
    judged = entry.get("lintmax-iwyu-judged-dependencies")
    if judged is None:
        return Failure("IWYU dependency inventory missing after analysis")
    dependencies[index] = set(judged)
    return None


def include_jobs(
    entries: list[dict[str, Any]],
    applicable: set[int] | None,
    excluded: Callable[[tuple[int, dict[str, Any]]], object],
) -> list[tuple[int, dict[str, Any]]]:
    jobs = []
    for job in enumerate(entries):
        if applicable is None or job[0] in applicable:
            jobs.append(job)
        else:
            excluded(job)
    return jobs


def verify_consumers(
    edits: dict[str, set[tuple[str, int, str]]],
    entries: list[dict[str, Any]],
    dependencies: dict[int, set[str]],
) -> None:
    headers = {
        name
        for name, items in edits.items()
        if Path(name).suffix in {".h", ".hh", ".hpp", ".hxx"}
        and any(kind == "remove" and text.startswith("#include") for kind, _, text in items)
    }
    for index, paths in dependencies.items():
        plan = {name: sorted(edits[name]) for name in sorted(headers.intersection(paths))}
        if plan:
            for name, safe in verified_edits(entries[index], plan).items():
                edits[name].intersection_update(safe)


def include_findings(scope: Scope, edits: dict[str, set[tuple[str, int, str]]]) -> list[Finding]:
    return [
        Finding("IWYU", Path(name).relative_to(scope.root).as_posix(), line, kind, text)
        for name, selected in edits.items()
        for kind, line, text in sorted(selected)
    ]


def header_owners(
    root: Path,
    headers: list[str],
    entries: list[dict[str, Any]],
    inventory: dict[int, set[str]],
) -> dict[int, list[str]]:
    paths = {str((root / name).resolve()): name for name in headers}
    candidates: dict[str, list[int]] = {}
    for index, inputs in inventory.items():
        for path in paths.keys() & inputs:
            candidates.setdefault(path, []).append(index)
    owners: dict[int, list[str]] = {}
    for path in sorted(candidates):
        header = Path(path)

        def priority(index: int, target: Path = header) -> tuple[bool, str, str, list[str]]:
            entry = entries[index]
            source = Path(entry["file"]).resolve()
            return (
                source.with_suffix("") != target.with_suffix(""),
                str(source),
                str(entry["directory"]),
                list(entry.get("lintmax-iwyu-arguments", entry["arguments"])),
            )

        owners.setdefault(min(candidates[path], key=priority), []).append(paths[path])
    return owners


def prepare_owners(
    scope: Scope,
    headers: list[str],
    entries: list[dict[str, Any]],
    executable: str,
    jobs: list[tuple[int, dict[str, Any]]],
) -> dict[int, list[str]]:
    if not headers or len(jobs) <= 1:
        return {index: headers for index, _ in jobs}

    def prepare(job: tuple[int, dict[str, Any]]) -> set[str]:
        index, original = job
        try:
            entry = include_entry(original, executable)
            inputs = entry.get("lintmax-cache", {}).get("dependencies")
            if inputs is None:
                arguments = [executable, "-E", "-fdirectives-only", *iwyu_arguments(entry, executable)]
                inputs = compiler_dependencies(entry, arguments)
        except (Failure, OSError, ValueError, KeyError, TypeError) as error:
            entries[index] = {**original, "lintmax-iwyu-preparation-error": error}
            return set()
        entry["lintmax-iwyu-judged-dependencies"] = inputs
        entries[index] = entry
        return set(inputs)

    scans = ordered_map(
        prepare,
        jobs,
        lambda width: ThreadPoolExecutor(max_workers=width),
        lambda: parallelism().contexts,
    )
    inventory = {index: inputs for (index, _), inputs in zip(jobs, scans, strict=True)}
    return header_owners(scope.root, headers, entries, inventory)


def includes(
    scope: Scope,
    entries: list[dict[str, Any]],
    executable: str,
    **options: Unpack[IncludeOptions],
) -> list[Finding]:
    completed = options.get("completed")
    artifacts = options.get("artifacts")
    applicable = options.get("applicable")
    dependencies = options.get("dependencies")
    entries = list(cache_entries(entries, fix=options["fix"]))
    findings = []
    headers = scope.files({".h", ".hh", ".hpp", ".hxx"})
    if dependencies is None and headers and len(entries) > 1:
        dependencies = {}
    with tempfile.TemporaryDirectory(prefix="lintmax-iwyu-") as temporary:
        baseline = Path(temporary) / "base"
        edits: dict[str, set[tuple[str, int, str]]] = {}

        def record(
            job: tuple[int, dict[str, Any]],
        ) -> tuple[dict[str, list[tuple[str, int, str]]], dict[str, list[tuple[str, int, str]]]] | Exception | None:
            index, _ = job
            entry = entries[index]
            if dependencies is not None:
                entry["lintmax-collect-dependencies"] = True
            result = (
                context_reports(scope, entry, executable, owners.get(index, []), baseline)
                if applicable is None or index in applicable
                else None
            )
            result = record_dependencies(index, entry, result, dependencies) or result
            if artifacts is not None:
                artifacts.mkdir(parents=True, exist_ok=True)
                payload = {
                    "applicable": result is not None,
                    "file": entry["file"],
                    "completed": result is not None and not isinstance(result, Exception),
                    "error": str(result) if isinstance(result, Exception) else None,
                    "reports": result if not isinstance(result, Exception) else None,
                    "cached": entry.get("lintmax-hit-IWYU", False),
                    "dependencies": entry.get("lintmax-iwyu-judged-dependencies"),
                }
                (artifacts / f"context-{index}.json").write_text(json.dumps(payload, indent=2) + "\n")
            return result

        jobs = include_jobs(entries, applicable, record)
        owners = prepare_owners(scope, headers, entries, executable, jobs)
        results = ordered_map(
            record,
            jobs,
            lambda width: ThreadPoolExecutor(max_workers=width),
            lambda: parallelism().contexts,
        )
        for (index, entry), result in zip(jobs, results, strict=True):
            if result is None:
                continue
            if isinstance(result, Exception):
                findings.append(Finding("IWYU", entry["file"], 0, "failure", str(result)))
                continue
            report, old = result
            if completed is not None:
                completed.add(index)
            for name, items in report_edits(scope, report, old, baseline).items():
                edits.setdefault(name, set()).update(items)
        verify_consumers(edits, entries, dependencies or {})
        findings.extend(apply_edits(scope, edits) if options["fix"] else include_findings(scope, edits))
    return list(dict.fromkeys(findings))


def baseline_arg(arg: str, root: Path, baseline: Path) -> str:
    marker = str(root)
    if marker not in arg:
        return arg
    prefix, relative = arg.split(marker, 1)
    mapped = baseline / relative.lstrip("/")
    return prefix + str(mapped) if mapped.exists() else arg
