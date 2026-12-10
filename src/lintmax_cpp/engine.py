from __future__ import annotations

import difflib
import json
import re
import shlex
import shutil
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .process import Failure, require, run
from .scope import CPP, QML, Scope, run_exists
from .toolchain import qml_categories

STYLE = json.dumps({"BasedOnStyle": "LLVM", "ColumnLimit": 123, "IndentWidth": 4, "DisableFormat": False, "BreakBeforeBraces": "Linux", "PointerAlignment": "Left", "AllowShortFunctionsOnASingleLine": "Empty"})
TIDY_CONFIG = json.dumps({"Checks": "*", "WarningsAsErrors": "*", "HeaderFilterRegex": ".*", "SystemHeaders": True, "InheritParentConfig": False})


@dataclass(frozen=True)
class Finding:
    tool: str
    path: str
    line: int
    rule: str
    message: str

    def text(self) -> str:
        return f"{self.tool}: {self.path}:{self.line}: {self.rule}: {self.message}"


def failure(tool: str, error: Exception | str) -> Finding:
    return Finding(tool, "<tool>", 0, "failure", str(error))


def line_at(path: Path, offset: int) -> int:
    return path.read_bytes()[:offset].count(b"\n") + 1


def scoped_format(scope: Scope, name: str, formatted: str, tool: str, fix: bool) -> list[Finding]:
    path = scope.root / name
    old = path.read_text().splitlines(keepends=True)
    new = formatted.splitlines(keepends=True)
    changes = []
    findings = []
    for kind, start, end, new_start, new_end in difflib.SequenceMatcher(a=old, b=new, autojunk=False).get_opcodes():
        if kind == "equal":
            continue
        touched = list(range(start + 1, max(start + 2, end + 1)))
        if not any(scope.contains(name, line) for line in touched):
            continue
        if fix and all(scope.contains(name, line) for line in touched):
            changes.append((start, end, new[new_start:new_end]))
        else:
            findings.append(Finding(tool, name, start + 1, "format", "format differs"))
    if changes:
        for start, end, replacement in reversed(changes):
            old[start:end] = replacement
        path.write_text("".join(old))
    return findings


def format_file(scope: Scope, name: str, tools: dict[str, str], fix: bool) -> list[Finding]:
    path = scope.root / name
    if path.suffix.lower() in CPP:
        tool = "clang-format"
        args = [tools[tool], f"--style={STYLE}", "--Werror", "--fail-on-incomplete-format"]
        spans = scope.lines[name]
        if spans is not None:
            if not spans:
                return []
            args.extend(f"--lines={start}:{end}" for start, end in spans)
    else:
        tool = "qmlformat"
        args = [tools[tool], "--ignore-settings", "--normalize", "--newline", "unix", "--indent-width", "4", "--column-width", "123"]
    formatted = require([*args, str(path)], scope.root)
    return scoped_format(scope, name, formatted, tool, fix)


def suppressions(scope: Scope) -> list[Finding]:
    findings = []
    for name in scope.files(CPP | QML):
        active = False
        previous = False
        for number, text in enumerate((scope.root / name).read_text().splitlines(), 1):
            directive = bool(re.search(r"NOLINT|(?:clang-format|qmlformat)\s+(?:off|on)|cppcheck-suppress|qmllint\s+disable|IWYU\s+pragma|#\s*pragma.*diagnostic.*(?:ignored|disable)", text))
            active = active or bool(re.search(r"NOLINTBEGIN|(?:clang-format|qmlformat)\s+off|qmllint\s+disable|IWYU\s+pragma:\s*begin_keep|#\s*pragma.*diagnostic.*(?:ignored|disable)", text))
            if scope.contains(name, number) and (directive or active or previous):
                findings.append(Finding("policy", name, number, "suppression", "source suppression requires gate-owned evidence and exception"))
            if re.search(r"NOLINTEND|(?:clang-format|qmlformat)\s+on|qmllint\s+enable|IWYU\s+pragma:\s*end_keep|#\s*pragma.*diagnostic\s+pop", text):
                active = False
            previous = "NOLINTNEXTLINE" in text
    return findings


def upstream_style(scope: Scope, tools: dict[str, str]) -> list[Finding]:
    script = "buildscripts/ci/checkcodestyle/checkcodestyle.cmake"
    baseline_script = scope.base is not None and run_exists(scope.root, scope.base, script)
    if not baseline_script and not (scope.root / script).is_file():
        return []
    names = scope.files(CPP)
    if not names:
        return []
    with tempfile.TemporaryDirectory(prefix="lintmax-upstream-") as folder:
        clone = Path(folder) / "source"
        require(["git", "clone", "--quiet", "--shared", "--no-hardlinks", str(scope.root), str(clone)], scope.root)
        if baseline_script:
            names_in_floor = require(["git", "ls-tree", "-r", "--name-only", str(scope.base), "--", "buildscripts/ci/checkcodestyle"], scope.root).splitlines()
            for name in names_in_floor:
                path = clone / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(require(["git", "show", f"{scope.base}:{name}"], scope.root))
            require(["git", "add", "--", "buildscripts/ci/checkcodestyle"], clone)
        scan = clone / "_lintmax_scope"
        for name in names:
            dest = scan / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(scope.root / name, dest)
        require(["git", "add", "--", "_lintmax_scope"], clone)
        result = run([tools["cmake"], "-P", str(clone / script), str(scan)], clone)
        findings = []
        for name in names:
            diff = require(["git", "diff", "--", str(scan / name)], clone)
            if diff:
                findings.append(Finding("upstream-style", name, 1, "uncrustify", diff))
        if result.returncode and (not findings or "Code style is incorrect" not in result.stdout + result.stderr):
            findings.append(failure("upstream-style", result.stdout + result.stderr))
        return findings


def database(scope: Scope, build: Path) -> list[dict[str, Any]]:
    path = build / "compile_commands.json"
    if not path.is_file():
        raise Failure(f"missing CMake compilation database: {path}; configure with CMAKE_EXPORT_COMPILE_COMMANDS=ON and unity OFF")
    if not (build / "CMakeCache.txt").is_file():
        raise Failure(f"missing CMake configure evidence: {build / 'CMakeCache.txt'}")
    entries = json.loads(path.read_text())
    if not isinstance(entries, list) or not entries:
        raise Failure(f"empty or invalid compilation database: {path}")
    by_name = {}
    for entry in entries:
        directory = Path(entry["directory"]).resolve()
        file = (directory / entry["file"]).resolve()
        args = entry.get("arguments") or shlex.split(entry["command"])
        if not args or not file.is_file():
            raise Failure(f"invalid compilation entry: {entry}")
        by_name[str(file)] = {"directory": str(directory), "file": str(file), "arguments": args}
    sources = scope.files({".c", ".cc", ".cpp", ".cxx", ".m", ".mm"})
    for name in sources:
        if str(scope.root / name) not in by_name:
            raise Failure(f"changed source absent from compilation database: {name}")
    headers = scope.files({".h", ".hh", ".hpp", ".hxx"})
    if headers:
        return list(by_name.values())
    return [by_name[str(scope.root / name)] for name in sources]


def newest_standard(compiler: str, cwd: Path) -> str:
    supported = []
    for standard in ("c++2d", "c++2c", "c++26", "c++23", "c++20", "c++17"):
        result = run([compiler, "-x", "c++", f"-std={standard}", "-dM", "-E", "-"], cwd, "")
        match = re.search(r"^#define __cplusplus (\d+)L", result.stdout, re.MULTILINE)
        if result.returncode == 0 and match:
            supported.append((int(match[1]), standard))
    if not supported:
        raise Failure(f"no accepted C++ standard from {compiler}")
    return max(supported)[1]


def diagnostic_entry(entry: dict[str, Any], standard: str) -> dict[str, Any]:
    args = []
    skip = False
    for arg in entry["arguments"]:
        if skip:
            skip = False
            continue
        if arg in ("-o", "-include-pch"):
            skip = True
        elif arg == "-w" or arg.startswith(("-Wno", "-std=", "-fdiagnostics")):
            continue
        else:
            args.append(arg)
    if Path(entry["file"]).suffix.lower() != ".c":
        args.append(f"-std={standard}")
    args.extend(["-Weverything", "-Werror"])
    return {**entry, "file": str(Path(entry["file"]).resolve()), "arguments": args}


def tidy(scope: Scope, entries: list[dict[str, Any]], tools: dict[str, str], folder: Path, fix: bool) -> list[Finding]:
    db = folder / "compile_commands.json"
    db.write_text(json.dumps(entries))
    line_filter = []
    for name in scope.files(CPP):
        spans = scope.lines[name]
        line_filter.append({"name": name, "lines": spans if spans is not None else [[1, 2147483647]]})
    findings = []
    replacements: dict[str, list[tuple[int, int, bytes]]] = {}
    for index, entry in enumerate(entries):
        exported = folder / f"tidy-{index}.yaml"
        exported.unlink(missing_ok=True)
        result = run([tools["clang-tidy"], entry["file"], f"-p={folder}", f"--config={TIDY_CONFIG}", "--checks=*", "--warnings-as-errors=*", f"--line-filter={json.dumps(line_filter)}", f"--export-fixes={exported}", "--quiet"], Path(entry["directory"]))
        if not exported.is_file():
            if result.returncode:
                findings.append(failure("clang-tidy", result.stdout + result.stderr))
            continue
        try:
            report = yaml.safe_load(exported.read_text())
        except yaml.YAMLError as error:
            raise Failure(f"clang-tidy invalid YAML: {error}") from error
        diagnostics = report.get("Diagnostics", []) if report else []
        if result.returncode not in (0, 1):
            findings.append(failure("clang-tidy", f"exit {result.returncode}: {result.stdout}{result.stderr}"))
        if result.returncode and not diagnostics:
            findings.append(failure("clang-tidy", result.stdout + result.stderr))
        for diagnostic in diagnostics:
            message = diagnostic["DiagnosticMessage"]
            path = Path(message.get("FilePath", ""))
            if not path.is_absolute():
                path = Path(entry["directory"]) / path
            path = path.resolve()
            if not path.is_file():
                findings.append(failure("clang-tidy", message["Message"]))
                continue
            number = line_at(path, int(message.get("FileOffset", 0)))
            if not scope.contains(path, number):
                if diagnostic["DiagnosticName"] == "clang-diagnostic-error":
                    findings.append(failure("clang-tidy", f"analysis blocked at {path}:{number}: {message['Message']}"))
                continue
            fixes = message.get("Replacements", [])
            if fix and fixes and all(replacement_in_scope(scope, replacement) for replacement in fixes):
                for replacement in fixes:
                    replacements.setdefault(replacement["FilePath"], []).append((int(replacement["Offset"]), int(replacement["Length"]), replacement["ReplacementText"].encode()))
            else:
                findings.append(Finding("clang-tidy", str(path.relative_to(scope.root)), number, diagnostic["DiagnosticName"], message["Message"]))
    for name, edits in replacements.items():
        path = Path(name)
        data = path.read_bytes()
        boundary = len(data) + 1
        for offset, length, content in sorted(set(edits), reverse=True):
            if offset + length > boundary:
                raise Failure(f"overlapping clang-tidy replacements in {name}")
            data = data[:offset] + content + data[offset + length:]
            boundary = offset
        path.write_bytes(data)
    return list(dict.fromkeys(findings))


def replacement_in_scope(scope: Scope, replacement: dict[str, Any]) -> bool:
    path = Path(replacement["FilePath"])
    start = int(replacement["Offset"])
    end = start + int(replacement["Length"])
    return all(scope.contains(path, number) for number in range(line_at(path, start), line_at(path, max(start, end - 1)) + 1))


def cppcheck(scope: Scope, entries: list[dict[str, Any]], tools: dict[str, str], folder: Path) -> list[Finding]:
    path = folder / "cppcheck-db.json"
    path.write_text(json.dumps(entries))
    result = run([tools["cppcheck"], f"--project={path}", "--enable=all", "--inconclusive", "--check-level=exhaustive", "--force", "--error-exitcode=1", "--xml", "--xml-version=2"], scope.root)
    try:
        report = ET.fromstring(result.stderr)
    except ET.ParseError as error:
        raise Failure(f"cppcheck invalid report: {result.stdout}{result.stderr}") from error
    findings = []
    errors = report.findall("./errors/error")
    if result.returncode not in (0, 1) or (result.returncode and not errors):
        raise Failure(f"cppcheck exit {result.returncode}: {result.stdout}{result.stderr}")
    for error in errors:
        if error.get("id") == "checkersReport" and error.get("severity") == "information" and not error.findall("location"):
            continue
        locations = error.findall("location")
        selected = [location for location in locations if scope.contains(location.get("file", ""), int(location.get("line", "0")))]
        if not locations:
            findings.append(failure("cppcheck", f"{error.get('id')}: {error.get('msg')}"))
        elif selected:
            location = selected[0]
            findings.append(Finding("cppcheck", location.get("file", ""), int(location.get("line", "0")), error.get("id", "unknown"), error.get("verbose", error.get("msg", ""))))
        elif error.get("id") in ("syntaxError", "internalError", "preprocessorErrorDirective"):
            findings.append(failure("cppcheck", f"analysis blocked: {error.get('msg')}"))
    return list(dict.fromkeys(findings))


def qml_edits(scope: Scope, suggestion: dict[str, Any]) -> list[tuple[Path, int, int, str]]:
    edits = []
    for edit in suggestion.get("documentEdits", []):
        path = Path(edit["filename"]).resolve()
        location = edit["location"]
        offset, length = int(location["charOffset"]), int(location["length"])
        content = path.read_text().encode("utf-16-le")
        first = content[:offset * 2].decode("utf-16-le").count("\n") + 1
        last = content[:(offset + length) * 2].decode("utf-16-le").count("\n") + 1
        if not all(scope.contains(path, line) for line in range(first, last + 1)):
            return []
        edits.append((path, offset * 2, length * 2, str(edit["replacement"])))
    return edits


def qmllint(scope: Scope, tools: dict[str, str], fix: bool) -> list[Finding]:
    categories = qml_categories(tools["qmllint"], scope.root)
    args = [tools["qmllint"], "--ignore-settings", "--max-warnings", "0", "--json", "-"]
    for category in categories:
        args.extend([f"--{category}", "error"])
    findings = []
    for name in scope.files(QML):
        result = run([*args, str(scope.root / name)], scope.root)
        try:
            report = json.loads(result.stdout)
        except ValueError as error:
            raise Failure(f"qmllint invalid report: {result.stdout}{result.stderr}") from error
        files = report if isinstance(report, list) else report.get("files", [])
        messages = [message for file in files for message in file.get("warnings", [])]
        if result.returncode not in (0, 255):
            findings.append(failure("qmllint", f"exit {result.returncode}: {result.stdout}{result.stderr}"))
        if result.returncode and not messages:
            findings.append(failure("qmllint", result.stdout + result.stderr))
        replacements = []
        for message in messages:
            number = int(message.get("line", 0))
            if number <= 0:
                findings.append(failure("qmllint", message.get("message", str(message))))
                continue
            if not scope.contains(name, number):
                continue
            suggestions = message.get("suggestions", [])
            applicable = [qml_edits(scope, suggestion) for suggestion in suggestions if suggestion.get("isAutoApplicable", False)]
            if fix and applicable and all(applicable):
                replacements.extend(edit for group in applicable for edit in group)
            else:
                findings.append(Finding("qmllint", name, number, message.get("id", "diagnostic"), message.get("message", str(message))))
        if replacements:
            grouped: dict[Path, list[tuple[int, int, str]]] = {}
            for path, offset, length, replacement in set(replacements):
                grouped.setdefault(path, []).append((offset, length, replacement))
            for path, edits in grouped.items():
                content = path.read_text().encode("utf-16-le")
                boundary = len(content) + 1
                for offset, length, replacement in sorted(edits, reverse=True):
                    if offset + length > boundary:
                        raise Failure(f"overlapping qmllint replacements: {path}")
                    content = content[:offset] + replacement.encode("utf-16-le") + content[offset + length:]
                    boundary = offset
                path.write_text(content.decode("utf-16-le"))
    return findings
