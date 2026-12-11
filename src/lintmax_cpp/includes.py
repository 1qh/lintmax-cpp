from __future__ import annotations

import json
import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from glob import escape
from pathlib import Path
from typing import Any

from .engine import Finding
from .process import Failure, require, run
from .parallel import parallelism
from .scope import Scope


def suggestions(entry: dict[str, Any], executable: str, headers: list[str]) -> dict[str, list[tuple[str, int, str]]]:
    args = []
    skip = False
    for arg in entry["arguments"][1:]:
        if skip:
            skip = False
        elif arg in ("-o", "-MF", "-MT", "-MQ"):
            skip = True
        elif arg not in ("-c", "-MD", "-MMD", "-Weverything", "-Werror"):
            args.append(arg)
    checks = [argument for header in headers for argument in ("-Xiwyu", f"--check_also=*/{escape(header)}")]
    result = run([executable, "-Xiwyu", "--error=1", *checks, *args], Path(entry["directory"]))
    output = result.stdout + result.stderr
    if result.returncode not in (0, 1) or re.search(r"(?:fatal )?error:", output):
        raise Failure(f"IWYU analysis blocked: {output}")
    reports: dict[str, list[tuple[str, int, str]]] = {}
    current = None
    kind = ""
    complete = "has correct #includes/fwd-decls" in output
    for line in output.splitlines():
        match = re.match(r"^(.*?) should (add|remove) these lines:$", line)
        if match:
            path = (Path(entry["directory"]) / match[1]).resolve()
            current = str(path)
            kind = match[2]
            reports.setdefault(current, [])
            complete = True
        elif line.startswith("The full include-list for") or line == "---":
            current = None
        elif current and line.strip():
            location = re.search(r"// lines (\d+)-\d+", line)
            text = re.sub(r"\s+//.*$", "", line.removeprefix("- ")).strip()
            reports[current].append((kind, int(location[1]) if location else 0, text))
    if not complete:
        raise Failure(f"IWYU did not finish analysis: {output}")
    return reports


def context_reports(scope: Scope, entry: dict[str, Any], executable: str, headers: list[str], baseline: Path) -> tuple[dict[str, list[tuple[str, int, str]]], dict[str, list[tuple[str, int, str]]]] | Exception:
    try:
        report = suggestions(entry, executable, headers)
        old: dict[str, list[tuple[str, int, str]]] = {}
        original = Path(entry['file']).resolve()
        try:
            relative = original.relative_to(scope.root)
        except ValueError:
            relative = None
        differential = {str(scope.root / name) for name, spans in scope.lines.items() if spans is not None and spans != []}
        compare = any(name in differential and any(kind == 'add' for kind, _, _ in items) for name, items in report.items())
        if scope.base and compare and relative is not None and (baseline / relative).is_file():
            baseline_entry = dict(entry)
            baseline_entry['file'] = str(baseline / relative)
            baseline_entry['arguments'] = [baseline_arg(arg, scope.root, baseline) for arg in entry['arguments']]
            baseline_entry['arguments'] = [str(baseline / relative) if arg == str(original) else arg for arg in baseline_entry['arguments']]
            baseline_entry['directory'] = str(baseline) if Path(entry['directory']) == scope.root else entry['directory']
            old = suggestions(baseline_entry, executable, [name for name in headers if (baseline / name).is_file()])
        return report, old
    except (Failure, OSError, ValueError, KeyError, TypeError) as error:
        return error


def includes(scope: Scope, entries: list[dict[str, Any]], executable: str, fix: bool, completed: set[int] | None = None, artifacts: Path | None = None, applicable: set[int] | None = None) -> list[Finding]:
    findings = []
    headers = scope.files({".h", ".hh", ".hpp", ".hxx"})
    with tempfile.TemporaryDirectory(prefix="lintmax-iwyu-") as temporary:
        baseline = Path(temporary) / "base"
        if scope.base:
            require(["git", "clone", "--quiet", "--shared", "--no-checkout", str(scope.root), str(baseline)], scope.root)
            require(["git", "checkout", "--quiet", "--detach", scope.base], baseline)
        edits: dict[str, set[tuple[str, int, str]]] = {}

        def record(job: tuple[int, dict[str, Any]]) -> tuple[dict[str, list[tuple[str, int, str]]], dict[str, list[tuple[str, int, str]]]] | Exception | None:
            index, entry = job
            result = context_reports(scope, entry, executable, headers, baseline) if applicable is None or index in applicable else None
            if artifacts is not None:
                artifacts.mkdir(parents=True, exist_ok=True)
                payload = {'applicable': result is not None, 'file': entry['file'], 'completed': result is not None and not isinstance(result, Exception), 'error': str(result) if isinstance(result, Exception) else None, 'reports': result if not isinstance(result, Exception) else None}
                (artifacts / f'context-{index}.json').write_text(json.dumps(payload, indent=2) + '\n')
            return result

        with ThreadPoolExecutor(max_workers=parallelism().contexts) as workers:
            results = list(workers.map(record, enumerate(entries)))
        for index, (entry, result) in enumerate(zip(entries, results)):
            if result is None:
                continue
            if isinstance(result, Exception):
                findings.append(Finding('IWYU', entry['file'], 0, 'failure', str(result)))
                continue
            report, old = result
            if completed is not None:
                completed.add(index)
            for name, items in report.items():
                try:
                    relative_name = Path(name).relative_to(scope.root).as_posix()
                except ValueError:
                    continue
                if relative_name not in scope.lines or scope.lines[relative_name] == []:
                    continue
                previous = {(kind, text) for kind, _, text in old.get(str(baseline / relative_name), [])}
                for kind, line, text in items:
                    if kind == "remove" and not scope.contains(name, line):
                        continue
                    if kind == "add" and scope.lines[relative_name] is not None and (kind, text) in previous:
                        continue
                    if fix:
                        edits.setdefault(name, set()).add((kind, line, text))
                    else:
                        findings.append(Finding("IWYU", relative_name, line, kind, text))
        for name, items in edits.items():
            path = Path(name)
            lines = path.read_text().splitlines(keepends=True)
            for kind, line, text in sorted(items, key=lambda item: item[1], reverse=True):
                if kind == "remove":
                    if lines[line - 1].strip() != text:
                        raise Failure(f"IWYU removal mismatch: {name}:{line}")
                    del lines[line - 1]
            additions = sorted(text + "\n" for kind, _, text in items if kind == "add")
            if additions:
                spans = scope.lines[path.relative_to(scope.root).as_posix()]
                position = 0 if spans is None else next((index for index, line in enumerate(lines) if scope.contains(path, index + 1) and re.match(r"^\s*#\s*include\b", line)), -1)
                if position < 0:
                    findings.extend(Finding("IWYU", path.relative_to(scope.root).as_posix(), 0, "add", text.rstrip()) for text in additions)
                else:
                    lines[position:position] = additions
            path.write_text("".join(lines))
    return list(dict.fromkeys(findings))


def baseline_arg(arg: str, root: Path, baseline: Path) -> str:
    marker = str(root)
    if marker not in arg:
        return arg
    prefix, relative = arg.split(marker, 1)
    mapped = baseline / relative.lstrip("/")
    return prefix + str(mapped) if mapped.exists() else arg
