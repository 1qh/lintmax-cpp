from __future__ import annotations

import difflib
import json
import os
import re
import shlex
import shutil
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from subprocess import CompletedProcess
from threading import Lock
from typing import Any

import yaml
from pygments.lexers import get_lexer_by_name
from pygments.token import Comment

from .process import Failure, require, run
from .parallel import parallelism
from .preprocess import canonical_path, cppcheck_models, cppcheck_source
from .scope import CPP, QML, Scope, run_exists
from .toolchain import qml_categories, tool_version

STYLE = json.dumps({"BasedOnStyle": "LLVM", "ColumnLimit": 123, "IndentWidth": 4, "DisableFormat": False, "BreakBeforeBraces": "Linux", "PointerAlignment": "Left", "AllowShortFunctionsOnASingleLine": "Empty"})
POLICY_FAMILIES = ("abseil", "altera", "android", "boost", "darwin", "fuchsia", "google", "linuxkernel", "llvm", "llvmlibc", "zircon")
TIDY_CHECKS = ",".join(["*", *(f"-{family}-*" for family in POLICY_FAMILIES)])
TIDY_CONFIG = json.dumps({"Checks": TIDY_CHECKS, "WarningsAsErrors": "*", "HeaderFilterRegex": ".*", "SystemHeaders": True, "InheritParentConfig": False})
TIDY_LANGUAGE_EXCEPTIONS = {'23.1.7': {'objective-c++': frozenset({'misc-no-recursion'}), 'objective-c++-header': frozenset({'misc-no-recursion'})}}
C_LANGUAGES = frozenset({'c', 'c++', 'c-header', 'c++-header'})
TOOL_LANGUAGE_LIMITS = {'IWYU': {'0.27': C_LANGUAGES}, 'cppcheck': {'2.22.0': C_LANGUAGES}}
TOOL_LANGUAGE_DOCS = {'IWYU': 'docs/native-support.md#language-applicability', 'cppcheck': 'docs/native-support.md#language-applicability'}
QML_COMPILER_EXCEPTIONS = {"6.12.1": frozenset({"generate_SetUnwindHandler", "generate_UnwindDispatch", "generate_UnwindToLabel", "generate_GetException", "generate_SetException"})}


def tidy_config(executable: str, language: str) -> str:
    if language not in {'objective-c++', 'objective-c++-header'}:
        return TIDY_CONFIG
    excluded = TIDY_LANGUAGE_EXCEPTIONS.get(tool_version('clang-tidy', executable), {}).get(language, frozenset())
    if not excluded:
        return TIDY_CONFIG
    config = json.loads(TIDY_CONFIG)
    config['Checks'] += ''.join(f',-{name}' for name in sorted(excluded))
    return json.dumps(config)


def applicable_contexts(tool: str, executable: str, languages: list[str]) -> set[int]:
    if all(language in C_LANGUAGES for language in languages):
        return set(range(len(languages)))
    binary = 'include-what-you-use' if tool == 'IWYU' else tool
    allowed = TOOL_LANGUAGE_LIMITS[tool].get(tool_version(binary, executable))
    return {index for index, language in enumerate(languages) if allowed is None or language in allowed}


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
    return Finding(tool, "<tool>", 0, "failure", str(Failure(str(error))))


def line_at(path: Path, offset: int) -> int:
    return path.read_bytes()[:offset].count(b"\n") + 1


def scoped_format(scope: Scope, name: str, formatted: str, tool: str, fix: bool) -> list[Finding]:
    path = scope.root / name
    old = path.read_text().splitlines(keepends=True)
    new = formatted.splitlines(keepends=True)
    changes = []
    findings = []
    opcodes = difflib.SequenceMatcher(a=old, b=new, autojunk=False).get_opcodes()
    atomic = all(scope.contains(name, line) for kind, start, end, _, _ in opcodes if kind != "equal" for line in range(start + 1, max(start + 2, end + 1)))
    for kind, start, end, new_start, new_end in opcodes:
        if kind == "equal":
            continue
        touched = list(range(start + 1, max(start + 2, end + 1)))
        if not any(scope.contains(name, line) for line in touched):
            continue
        if fix and atomic:
            changes.append((start, end, new[new_start:new_end]))
        else:
            findings.append(Finding(tool, name, start + 1, "format", "format differs"))
    if changes:
        for start, end, replacement in reversed(changes):
            old[start:end] = replacement
        path.write_text("".join(old))
    return findings


def format_file(scope: Scope, name: str, tools: dict[str, str], fix: bool, upstream_files: set[str] | None = None) -> list[Finding]:
    if upstream_files is not None and name in upstream_files:
        return []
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


def directive_lines(path: Path) -> list[str]:
    language = "qml" if path.suffix == ".qml" else "javascript" if path.suffix in {".js", ".mjs"} else "cpp"
    lexer = get_lexer_by_name(language)
    parts = []
    for _, token, value in lexer.get_tokens_unprocessed(path.read_text()):
        parts.append(value if token in Comment and token not in Comment.PreprocFile else re.sub(r"[^\n]", " ", value))
    return "".join(parts).splitlines()


def suppressions(scope: Scope) -> list[Finding]:
    findings = []
    for name in scope.files(CPP | QML):
        blocks: set[str] = set()
        diagnostic_stack = [False]
        previous = False
        for number, text in enumerate(directive_lines(scope.root / name), 1):
            directive = bool(re.search(r"NOLINT|(?:clang-format|qmlformat)\s+(?:off|on)|cppcheck-suppress|qmllint\s+disable|IWYU\s+pragma|#\s*pragma.*diagnostic.*(?:ignored|disable)", text))
            for family, pattern in (("NOLINT", r"NOLINTBEGIN"), ("clang-format", r"clang-format\s+off"), ("qmlformat", r"qmlformat\s+off"), ("qmllint", r"qmllint\s+disable"), ("IWYU", r"IWYU\s+pragma:\s*begin_keep")):
                if re.search(pattern, text):
                    blocks.add(family)
            if re.search(r"#\s*pragma.*diagnostic\s+push", text):
                diagnostic_stack.append(diagnostic_stack[-1])
            if re.search(r"#\s*pragma.*diagnostic.*(?:ignored|disable)", text):
                diagnostic_stack[-1] = True
            if scope.contains(name, number) and (directive or blocks or diagnostic_stack[-1] or previous):
                findings.append(Finding("policy", name, number, "suppression", "source suppression requires gate-owned evidence and exception"))
            for family, pattern in (("NOLINT", r"NOLINTEND"), ("clang-format", r"clang-format\s+on"), ("qmlformat", r"qmlformat\s+on"), ("qmllint", r"qmllint\s+enable\s*$"), ("IWYU", r"IWYU\s+pragma:\s*end_keep")):
                if re.search(pattern, text):
                    blocks.discard(family)
            if re.search(r"#\s*pragma.*diagnostic\s+pop", text):
                if len(diagnostic_stack) > 1:
                    diagnostic_stack.pop()
                else:
                    diagnostic_stack[-1] = False
            previous = "NOLINTNEXTLINE" in text
    return findings


def upstream_style(scope: Scope, tools: dict[str, str], fix: bool = False, files: set[str] | None = None) -> list[Finding]:
    script = "buildscripts/ci/checkcodestyle/checkcodestyle.cmake"
    baseline_script = scope.base is not None and run_exists(scope.root, scope.base, script)
    if not baseline_script and not (scope.root / script).is_file():
        return []
    names = scope.files(CPP, include_deletions=True)
    if files is not None:
        files.update(names)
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
        targets = {}
        for name in names:
            suffix = Path(name).suffix
            extension = '.mm' if suffix.lower() in {'.m', '.mm'} else '.h' if suffix.lower() in {'.h', '.hh', '.hpp', '.hxx'} else '.cpp'
            dest = scan / (name if suffix in {'.cpp', '.c', '.cc', '.hpp', '.h', '.mm'} else name + extension)
            targets[name] = dest
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(scope.root / name, dest)
        require(["git", "add", "--", "_lintmax_scope"], clone)
        environment = dict(os.environ)
        program_paths = [str(Path(tools['uncrustify']).parent)]
        if environment.get('CMAKE_PROGRAM_PATH'):
            program_paths.append(environment['CMAKE_PROGRAM_PATH'])
        environment['CMAKE_PROGRAM_PATH'] = os.pathsep.join(program_paths)
        result = run([tools["cmake"], "-P", str(clone / script), str(scan)], clone, env=environment)
        selected = re.search(r'^UNCRUSTIFY_BIN:\s*(.+)$', result.stdout + result.stderr, re.MULTILINE)
        if not selected:
            raise Failure('upstream style did not identify its Uncrustify executable\n' + result.stdout + result.stderr)
        versions = []
        for executable in (selected[1].strip(), tools['uncrustify']):
            version = re.search(r'\d+\.\d+\.\d+', require([executable, '--version'], clone))
            if not version:
                raise Failure(f'Uncrustify version absent: {executable}')
            versions.append(version[0])
        if versions[0] != versions[1]:
            raise Failure(f'upstream style must use current Uncrustify: {selected[1].strip()} ({versions[0]}); expected {tools["uncrustify"]} ({versions[1]})')
        findings = []
        had_diff = False
        for name in names:
            diff = require(["git", "diff", "--", str(targets[name])], clone)
            if diff:
                had_diff = True
                if fix:
                    findings.extend(scoped_format(scope, name, targets[name].read_text(), "upstream-style", True))
                else:
                    findings.append(Finding("upstream-style", name, 1, "uncrustify", diff))
        if result.returncode and (not had_diff or "Code style is incorrect" not in result.stdout + result.stderr):
            findings.append(failure("upstream-style", result.stdout + result.stderr))
        return findings


def compilation_entries(root: Path, build: Path) -> list[dict[str, Any]]:
    path = build / "compile_commands.json"
    if not path.is_file():
        raise Failure(f"missing CMake compilation database: {path}; configure with CMAKE_EXPORT_COMPILE_COMMANDS=ON and unity OFF")
    if not (build / "CMakeCache.txt").is_file():
        raise Failure(f"missing CMake configure evidence: {build / 'CMakeCache.txt'}")
    cache = (build / "CMakeCache.txt").read_text()
    home = re.search(r"^CMAKE_HOME_DIRECTORY:INTERNAL=(.+)$", cache, re.MULTILINE)
    if not home or Path(home[1]).resolve() != root:
        raise Failure(f"CMake database does not belong to {root}: {build}")
    entries = json.loads(path.read_text())
    if not isinstance(entries, list) or not entries:
        raise Failure(f"empty or invalid compilation database: {path}")
    return entries


def database(scope: Scope, build: Path) -> list[dict[str, Any]]:
    entries = compilation_entries(scope.root, build)
    normalized = []
    present = set()
    for entry in entries:
        directory = Path(entry["directory"]).resolve()
        file = (directory / entry["file"]).resolve()
        args = entry.get("arguments") or shlex.split(entry["command"])
        if not args or not file.is_file():
            raise Failure(f"invalid compilation entry: {entry}")
        normalized.append({"directory": str(directory), "file": str(file), "arguments": args})
        present.add(str(file))
    sources = scope.files({".c", ".cc", ".cpp", ".cxx", ".m", ".mm"})
    wanted = {str(scope.root / name) for name in sources}
    missing = wanted - present
    for variant in sorted((build / "lintmax-variants").glob("*/compile_commands.json")):
        for entry in compilation_entries(scope.root, variant.parent):
            directory = Path(entry["directory"]).resolve()
            file = (directory / entry["file"]).resolve()
            if str(file) in missing:
                args = entry.get("arguments") or shlex.split(entry["command"])
                if not args or not file.is_file():
                    raise Failure(f"invalid supplemental compilation entry: {file}")
                normalized.append({"directory": str(directory), "file": str(file), "arguments": args})
                present.add(str(file))
    for name in sources:
        if str(scope.root / name) not in present:
            raise Failure(f"changed source absent from compilation database: {name}")
    headers = scope.files({".h", ".hh", ".hpp", ".hxx"})
    if headers:
        return normalized
    return [entry for entry in normalized if entry["file"] in wanted]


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
    cxx = Path(entry["file"]).suffix not in {".c", ".m"}
    original = entry["arguments"]
    textual = []
    index = 0
    while index < len(original):
        if original[index:index + 2] == ["-Xclang", "-include-pch"]:
            index += 4 if original[index + 2:index + 3] == ["-Xclang"] else 3
        elif original[index] == "-include-pch":
            index += 2
        else:
            textual.append(original[index])
            index += 1
    args = []
    skip = False
    for arg in textual:
        if skip:
            skip = False
            continue
        if arg in ("-o", "-include-pch"):
            skip = True
        elif arg == "-w" or arg.startswith(("-Wno", "-fdiagnostics")) or (cxx and arg.startswith("-std=")):
            continue
        else:
            args.append(arg)
    if cxx:
        args.append(f"-std={standard}")
    args.extend(["-Weverything", "-Werror", '-ferror-limit=0'])
    if cxx:
        args.extend(["-Wno-c++98-compat", "-Wno-c++98-compat-pedantic"])
    return {**entry, "file": str(Path(entry["file"]).resolve()), "arguments": args}


def tidy_unit(job: tuple[int, dict[str, Any]], tools: dict[str, str], folder: Path, line_filter: list[dict[str, Any]], language: str = 'c++') -> tuple[dict[str, Any], Path, CompletedProcess[str] | Failure]:
    index, entry = job
    unit = folder / f"tidy-unit-{index}"
    exported = unit / "fixes.yaml"
    try:
        unit.mkdir(exist_ok=True)
        (unit / "compile_commands.json").write_text(json.dumps([entry]))
        exported.unlink(missing_ok=True)
        config = tidy_config(tools['clang-tidy'], language)
        result = run([tools["clang-tidy"], entry["file"], f"-p={unit}", f"--config={config}", "--warnings-as-errors=*", f"--line-filter={json.dumps(line_filter)}", f"--export-fixes={exported}", "--quiet"], Path(entry["directory"]))
        (unit / 'output.log').write_text(result.stdout + result.stderr)
        return entry, exported, result
    except (Failure, OSError) as error:
        return entry, exported, Failure(str(error))


def tidy(scope: Scope, entries: list[dict[str, Any]], tools: dict[str, str], folder: Path, fix: bool, completed: set[int] | None = None, languages: list[str] | None = None) -> list[Finding]:
    if languages is not None and len(languages) != len(entries):
        raise Failure('clang-tidy language inventory does not match compilation contexts')
    line_filter = []
    for name in scope.files(CPP):
        spans = scope.lines[name]
        line_filter.append({"name": name, "lines": spans if spans is not None else [[1, 2147483647]]})
    findings = []
    replacements: dict[str, list[tuple[int, int, bytes]]] = {}
    with ThreadPoolExecutor(max_workers=parallelism().contexts) as workers:
        results = workers.map(lambda job: tidy_unit(job, tools, folder, line_filter, languages[job[0]] if languages is not None else 'c++'), enumerate(entries))
        for index, (entry, exported, result) in enumerate(results):
            if isinstance(result, Failure):
                findings.append(failure("clang-tidy", f"{entry['file']}: {result}"))
                continue
            if not exported.is_file():
                if result.returncode:
                    findings.append(failure("clang-tidy", result.stdout + result.stderr))
                elif completed is not None:
                    completed.add(index)
                continue
            try:
                report = yaml.safe_load(exported.read_text())
            except yaml.YAMLError as error:
                findings.append(failure("clang-tidy", f"{entry['file']}: invalid YAML: {error}"))
                continue
            if not isinstance(report, dict) or not isinstance(report.get('Diagnostics'), list):
                findings.append(failure('clang-tidy', f'{entry["file"]}: invalid YAML report schema\n{exported.read_text()}'))
                continue
            diagnostics = report['Diagnostics']
            if any(not isinstance(diagnostic, dict) or not isinstance(diagnostic.get('DiagnosticName'), str) or not isinstance(diagnostic.get('DiagnosticMessage'), dict) or not isinstance(diagnostic['DiagnosticMessage'].get('Message'), str) for diagnostic in diagnostics):
                findings.append(failure('clang-tidy', f'{entry["file"]}: invalid diagnostic schema\n{exported.read_text()}'))
                continue
            blocked = result.returncode not in (0, 1) or any(diagnostic['DiagnosticName'] == 'clang-diagnostic-error' for diagnostic in diagnostics)
            if 'too many errors emitted' in result.stdout + result.stderr:
                blocked = True
                findings.append(failure('clang-tidy', f'{entry["file"]}: compiler stopped before completing analysis\n{result.stdout}{result.stderr}'))
            if not blocked and completed is not None:
                completed.add(index)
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
                    if diagnostic["DiagnosticName"] == "clang-diagnostic-error":
                        findings.append(failure("clang-tidy", message["Message"]))
                    elif scope.base is None:
                        findings.append(Finding("clang-tidy", entry["file"], 0, diagnostic["DiagnosticName"], message["Message"]))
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


def cppcheck_entry(entry: dict[str, Any]) -> dict[str, Any]:
    original = entry['arguments']
    arguments = []
    index = 0
    while index < len(original):
        if original[index:index + 2] == ['-Xclang', '-include']:
            index += 2
            if original[index:index + 1] == ['-Xclang']:
                index += 1
            if index >= len(original):
                raise Failure(f'missing textual PCH argument: {entry["file"]}')
            arguments.extend(['-include', original[index]])
        else:
            arguments.append(original[index])
        index += 1
    return {**entry, 'arguments': arguments}


def cppcheck_batch(scope: Scope, entries: list[dict[str, Any]], tools: dict[str, str], folder: Path, completed: set[int] | None = None, blocked_contexts: set[int] | None = None) -> list[Finding]:
    path = folder / "cppcheck-db.json"
    path.write_text(json.dumps([cppcheck_entry(entry) for entry in entries]))
    build = folder / 'cppcheck-build'
    build.mkdir(exist_ok=True)
    workers = min(parallelism().contexts, len(entries))
    _, models = cppcheck_models(tools['cppcheck'])
    libraries = [f'--library={model}' for model in models]
    result = run([tools["cppcheck"], f"--project={path}", f'--cppcheck-build-dir={build}', f'-j{workers}', *libraries, "--enable=all", "--inconclusive", "--check-level=exhaustive", "--force", "--error-exitcode=1", "--xml", "--xml-version=2"], folder, timeout=600 * ((len(entries) + workers - 1) // workers))
    (folder / 'cppcheck.stdout.log').write_text(result.stdout)
    (folder / 'cppcheck.stderr.xml').write_text(result.stderr)
    try:
        report = ET.fromstring(result.stderr)
    except ET.ParseError as error:
        raise Failure(f"cppcheck invalid report: {result.stdout}{result.stderr}") from error
    metadata = report.find('cppcheck')
    container = report.find('errors')
    if report.tag != 'results' or report.get('version') != '2' or metadata is None or not metadata.get('version') or container is None:
        raise Failure(f'cppcheck invalid XML report schema\n{result.stdout}{result.stderr}')
    findings = []
    errors = list(container)
    if any(error.tag != 'error' or not all(error.get(field) for field in ('id', 'severity', 'msg')) for error in errors):
        raise Failure(f'cppcheck invalid diagnostic schema\n{result.stdout}{result.stderr}')
    if any(not location.get('file') or re.fullmatch(r'\d+', location.get('line', '')) is None for error in errors for location in error.findall('location')):
        raise Failure(f'cppcheck invalid location schema\n{result.stdout}{result.stderr}')
    if result.returncode not in (0, 1) or (result.returncode and not errors):
        raise Failure(f"cppcheck exit {result.returncode}: {result.stdout}{result.stderr}")
    blocked = {'syntaxError', 'internalError', 'internalAstError', 'preprocessorErrorDirective', 'noValidConfiguration', 'unknownMacro', 'missingFile'}
    critical = any(error.get('id') == 'checkersReport' and 'critical errors' in error.get('msg', '').lower() for error in errors)
    blockers = [error for error in errors if error.get('id') in blocked]
    by_file = {str(Path(entry['file']).resolve()): index for index, entry in enumerate(entries)}
    attributed = set()
    for error in blockers:
        filename = error.get('file0')
        if filename is not None and filename in by_file:
            attributed.add(by_file[filename])
    attributable = all(error.get('file0') in by_file for error in blockers) and (not critical or bool(blockers))
    attempted = {index for index, entry in enumerate(entries) if re.search(rf'(?m)^Checking {re.escape(entry["file"])}(?:\s|:|\.\.\.)', result.stdout)}
    if attributable:
        if completed is not None:
            completed.update(attempted - attributed)
        if blocked_contexts is not None:
            blocked_contexts.update(attributed)
    if attempted != set(range(len(entries))):
        findings.append(failure('cppcheck', 'analysis omitted submitted contexts: ' + ', '.join(entry['file'] for index, entry in enumerate(entries) if index not in attempted)))
    for error in errors:
        if error.get("id") == "checkersReport" and error.get("severity") == "information" and not error.findall("location"):
            if 'critical errors' in error.get('msg', '').lower():
                findings.append(failure('cppcheck', error.get('msg', 'critical checker failure')))
            continue
        locations = error.findall("location")
        selected = [location for location in locations if scope.contains(location.get("file", ""), int(location.get("line", "0")))]
        if not locations:
            findings.append(failure("cppcheck", f"{error.get('id')}: {error.get('msg')}"))
        elif selected:
            location = selected[0]
            findings.append(Finding("cppcheck", location.get("file", ""), int(location.get("line", "0")), error.get("id", "unknown"), error.get("verbose", error.get("msg", ""))))
        elif error.get("id") in blocked:
            findings.append(failure("cppcheck", f"analysis blocked: {error.get('msg')}"))
    return list(dict.fromkeys(findings))


def cppcheck(scope: Scope, entries: list[dict[str, Any]], tools: dict[str, str], folder: Path, completed: set[int] | None = None, applicable: set[int] | None = None) -> list[Finding]:
    judged_contexts: set[int] = set()
    modeled_macros, _ = cppcheck_models(tools['cppcheck'])
    changed = frozenset(str((scope.root / name).resolve()) for name in scope.files(CPP))
    paths = lru_cache(maxsize=None)(canonical_path)
    path_lock = Lock()

    def canonical(directory: str, filename: str) -> Path:
        with path_lock:
            return paths(directory, filename)

    def finish() -> list[Finding]:
        cache = paths.cache_info()
        (folder / 'cppcheck-paths.json').write_text(json.dumps({'hits': cache.hits, 'requests': cache.hits + cache.misses, 'unique': cache.currsize}, indent=2) + '\n')
        for index, entry in enumerate(entries):
            directory = folder / f'cppcheck-unit-{index}'
            directory.mkdir(exist_ok=True)
            (directory / 'coverage.json').write_text(json.dumps({'applicable': applicable is None or index in applicable, 'file': entry['file'], 'completed': index in judged_contexts}, indent=2) + '\n')
        if completed is not None:
            completed.update(judged_contexts)
        return list(dict.fromkeys(findings))

    def prepare(job: tuple[int, dict[str, Any]]) -> tuple[int, dict[str, Any] | Failure]:
        index, entry = job
        try:
            return index, cppcheck_source(scope.root, entry, folder / f'cppcheck-source-{index}', canonical, modeled_macros=modeled_macros, changed=changed)
        except (Failure, OSError, ValueError, KeyError, TypeError) as error:
            return index, Failure(str(error))

    findings = []
    prepared = []
    original_indices = []
    with ThreadPoolExecutor(max_workers=parallelism().contexts) as workers:
        for index, result in workers.map(prepare, ((index, entry) for index, entry in enumerate(entries) if applicable is None or index in applicable)):
            if isinstance(result, Failure):
                findings.append(failure('cppcheck', result))
            else:
                original_indices.append(index)
                prepared.append(result)
    if not prepared:
        return finish()
    batch_completed: set[int] = set()
    batch_blocked: set[int] = set()
    findings.extend(cppcheck_batch(scope, prepared, tools, folder, batch_completed, batch_blocked))
    judged_contexts.update(original_indices[index] for index in batch_completed)
    if batch_completed | batch_blocked == set(range(len(prepared))):
        return finish()
    if len(prepared) <= 1:
        return finish()

    def unit(job: tuple[int, dict[str, Any]]) -> tuple[int, bool, list[Finding]]:
        index, entry = job
        directory = folder / f'cppcheck-unit-{original_indices[index]}'
        directory.mkdir(exist_ok=True)
        judged: set[int] = set()
        try:
            result = cppcheck_batch(scope, [entry], tools, directory, judged)
        except (Failure, OSError, ValueError, KeyError, TypeError) as error:
            result = [failure('cppcheck', f'{entry["file"]}: {error}')]
        (directory / 'findings.json').write_text(json.dumps([finding.__dict__ for finding in result], indent=2) + '\n')
        return index, 0 in judged, result

    with ThreadPoolExecutor(max_workers=parallelism().contexts) as workers:
        for index, judged, result in workers.map(unit, ((index, entry) for index, entry in enumerate(prepared) if index not in batch_completed | batch_blocked)):
            if judged:
                judged_contexts.add(original_indices[index])
            findings.extend(result)
    return finish()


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


def qml_imports(build: Path) -> list[str]:
    roots = set()
    for folder, directories, names in os.walk(build):
        directories[:] = [name for name in directories if name != "lintmax-variants"]
        if "qmldir" not in names:
            continue
        path = Path(folder) / "qmldir"
        match = re.search(r"^module\s+([\w.]+)\s*$", path.read_text(), re.MULTILINE)
        if match:
            root = path.parent
            for _ in match[1].split("."):
                root = root.parent
            roots.add(str(root))
    return sorted(roots)


def qml_compiler_exception(message: dict[str, Any], version: str) -> bool:
    if message.get("id") != "compiler":
        return False
    match = re.fullmatch(r'(?:Could not compile function [\w.$]+: )?Instruction "(generate_\w+)" not implemented', message.get("message", ""))
    return match is not None and match[1] in QML_COMPILER_EXCEPTIONS.get(version, frozenset())


def qmllint(scope: Scope, tools: dict[str, str], fix: bool, build: Path | None = None) -> list[Finding]:
    categories = qml_categories(tools["qmllint"], scope.root)
    version = require([tools["qmllint"], "--version"], scope.root).strip()
    match = re.search(r"(?:^|\s)(\d+\.\d+\.\d+)$", version)
    if not match:
        raise Failure(f"invalid qmllint version: {version}")
    version = match[1]
    args = [tools["qmllint"], "--ignore-settings", "--max-warnings", "0", "--json", "-"]
    for folder in qml_imports(build or scope.root / "build.release"):
        args.extend(["-I", folder])
    for category in categories:
        args.extend([f"--{category}", "error"])
    findings = []
    for name in scope.files(QML):
        result = run([*args, str(scope.root / name)], scope.root)
        try:
            report = json.loads(result.stdout)
        except ValueError as error:
            raise Failure(f"qmllint invalid report: {result.stdout}{result.stderr}") from error
        files = report if isinstance(report, list) else report.get('files') if isinstance(report, dict) else None
        if not isinstance(files, list) or not files or any(not isinstance(file, dict) or not isinstance(file.get('filename'), str) or not isinstance(file.get('success'), bool) or not isinstance(file.get('warnings'), list) for file in files):
            raise Failure(f'qmllint invalid JSON report schema\n{result.stdout}{result.stderr}')
        if not any(Path(file['filename']).resolve() == (scope.root / name).resolve() for file in files):
            raise Failure(f'qmllint did not report the requested file: {name}\n{result.stdout}{result.stderr}')
        if any(not file['success'] and not file['warnings'] for file in files):
            raise Failure(f'qmllint did not complete analysis: {name}\n{result.stdout}{result.stderr}')
        messages = [message for file in files for message in file['warnings']]
        if any(not isinstance(message, dict) or not isinstance(message.get('id'), str) or not isinstance(message.get('message'), str) for message in messages):
            raise Failure(f'qmllint invalid diagnostic schema\n{result.stdout}{result.stderr}')
        if result.returncode not in (0, 255):
            findings.append(failure("qmllint", f"exit {result.returncode}: {result.stdout}{result.stderr}"))
        if result.returncode and not messages:
            findings.append(failure("qmllint", result.stdout + result.stderr))
        replacements = []
        for message in messages:
            if message['id'] == 'syntax':
                findings.append(failure('qmllint', f'analysis blocked at {name}:{message.get("line", 0)}: {message["message"]}'))
                continue
            if qml_compiler_exception(message, version):
                continue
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
