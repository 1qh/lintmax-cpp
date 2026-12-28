from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from subprocess import CompletedProcess
from threading import Lock
from typing import Any, Required, TypedDict, Unpack

import yaml
from pygments.lexers import get_lexer_by_name
from pygments.token import Comment, String

from .cache import (
    cache_entries,
    context_directory,
    digest,
    executable_digest,
    file_digest,
    input_digest,
    locked,
    read_result,
    tool_implementation,
    validate_inputs,
    write_result,
)
from .compilation import normalize_entry
from .headercheck import removal_required
from .parallel import ordered_map, parallelism, rolling_map
from .preprocess import PreprocessPolicy, cached_source, canonical_path, cppcheck_models
from .process import EVIDENCE, WORK, Failure, checked_output, command_log, require
from .process import compiler_run as run
from .process import run as format_run
from .read_mode import parser_identity, read_arguments
from .scope import CPP, QML, Scope, run_exists
from .toolchain import qml_categories, tool_version

STYLE = json.dumps({
    "BasedOnStyle": "LLVM",
    "ColumnLimit": 123,
    "IndentWidth": 4,
    "DisableFormat": False,
    "BreakBeforeBraces": "Linux",
    "PointerAlignment": "Left",
    "AllowShortFunctionsOnASingleLine": "Empty",
})
POLICY_FAMILIES = (
    "abseil",
    "altera",
    "android",
    "boost",
    "darwin",
    "fuchsia",
    "google",
    "linuxkernel",
    "llvm",
    "llvmlibc",
    "zircon",
)
TIDY_CHECKS = ",".join(["*", *(f"-{family}-*" for family in POLICY_FAMILIES)])
TIDY_CONFIG = json.dumps({
    "Checks": TIDY_CHECKS,
    "WarningsAsErrors": "*",
    "HeaderFilterRegex": ".*",
    "SystemHeaders": True,
    "InheritParentConfig": False,
})
TIDY_LANGUAGE_EXCEPTIONS = {
    "23.1.7": {
        "objective-c++": frozenset({"misc-no-recursion"}),
        "objective-c++-header": frozenset({"misc-no-recursion"}),
    },
}
C_LANGUAGES = frozenset({"c", "c++", "c-header", "c++-header"})
TOOL_LANGUAGE_LIMITS = {
    "IWYU": {"0.27": C_LANGUAGES},
    "cppcheck": {"2.22.0": C_LANGUAGES, "2.23.0": C_LANGUAGES},
}
TOOL_LANGUAGE_DOCS = {
    "IWYU": "docs/native-support.md#language-applicability",
    "cppcheck": "docs/native-support.md#language-applicability",
}
QML_COMPILER_EXCEPTIONS = {
    "6.12.1": frozenset({
        "generate_SetUnwindHandler",
        "generate_UnwindDispatch",
        "generate_UnwindToLabel",
        "generate_GetException",
        "generate_SetException",
    }),
}


def tidy_config(executable: str, language: str) -> str:
    if language not in {"objective-c++", "objective-c++-header"}:
        return TIDY_CONFIG
    excluded = TIDY_LANGUAGE_EXCEPTIONS.get(tool_version("clang-tidy", executable), {}).get(language, frozenset())
    if not excluded:
        return TIDY_CONFIG
    config = json.loads(TIDY_CONFIG)
    config["Checks"] += "".join(f",-{name}" for name in sorted(excluded))
    return json.dumps(config)


def applicable_contexts(tool: str, executable: str, languages: list[str]) -> set[int]:
    if all(language in C_LANGUAGES for language in languages):
        return set(range(len(languages)))
    binary = "include-what-you-use" if tool == "IWYU" else tool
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


def qml_layout_key(line: str) -> str:
    lexer = get_lexer_by_name("qml")
    return "".join(
        value if token in String else re.sub(r"\s+", "", value) for _, token, value in lexer.get_tokens_unprocessed(line)
    )


def format_token_inventory(lines: list[str], tool: str) -> Counter[str]:
    lexer = get_lexer_by_name("qml" if tool == "qmlformat" else "cpp")
    tokens = [
        value if token in String or token in Comment.PreprocFile else re.sub(r"\s+", "", value)
        for _, token, value in lexer.get_tokens_unprocessed("".join(lines))
    ]
    return Counter(value for value in tokens if value and (tool != "qmlformat" or value != ";"))


def qml_partial_layout(
    old: list[str],
    new: list[str],
    old_keys: list[str],
    new_keys: list[str],
    owned: set[int],
) -> tuple[list[str], list[int]]:
    aligned = list(old)
    layouts: dict[str, deque[str]] = defaultdict(deque)
    unmatched = []
    independent = set()
    for kind, start, end, left, right in difflib.SequenceMatcher(a=old_keys, b=new_keys, autojunk=False).get_opcodes():
        if kind == "equal":
            aligned[start:end] = new[left:right]
        elif (
            kind == "replace"
            and owned.issuperset(range(start, end))
            and format_token_inventory(old[start:end], "qmlformat") == format_token_inventory(new[left:right], "qmlformat")
        ):
            aligned[start:end] = ["".join(new[left:right]), *([""] * (end - start - 1))]
        else:
            unmatched.extend(range(start, end))
            if owned.issuperset(range(start, end)):
                independent.update(range(start, end))
            for index in range(left, right):
                if new_keys[index]:
                    layouts[new_keys[index]].append(new[index])
    blocked = []
    for index in unmatched:
        if layouts[old_keys[index]]:
            aligned[index] = layouts[old_keys[index]].popleft()
        elif index in independent and old_keys[index]:
            blocked.append(index + 1)
    return [aligned[index] if index in owned else line for index, line in enumerate(old)], blocked


def qml_range_layout(scope: Scope, name: str, old: list[str], new: list[str]) -> tuple[list[str], list[int]]:
    old_keys = [qml_layout_key(line) for line in old]
    new_keys = [qml_layout_key(line) for line in new]
    if [key for key in old_keys if key] == [key for key in new_keys if key] or all(
        scope.contains(name, line) for line in range(1, len(old) + 1)
    ):
        return new, []
    if Counter(key for key in old_keys if key) != Counter(key for key in new_keys if key):
        owned = {index for index in range(len(old)) if scope.contains(name, index + 1)}
        return qml_partial_layout(old, new, old_keys, new_keys, owned)
    layouts: dict[str, deque[tuple[int, str]]] = defaultdict(deque)
    for index, (key, line) in enumerate(zip(new_keys, new, strict=True)):
        if key:
            layouts[key].append((index, line))
    aligned = [
        layouts[key].popleft() if key else (index, line)
        for index, (key, line) in enumerate(zip(old_keys, old, strict=True))
    ]
    spans = scope.lines[name]
    for start, end in spans if spans is not None else []:
        aligned[start - 1 : end] = sorted(aligned[start - 1 : end])
    return [line for _, line in aligned], []


def format_opcodes(old: list[str], new: list[str], *, aligned: bool = False) -> list[tuple[str, int, int, int, int]]:
    if aligned and len(old) == len(new):
        return [("replace", i, i + 1, i, i + 1) for i, line in enumerate(old) if line != new[i]]
    opcodes = []
    for kind, start, end, new_start, new_end in difflib.SequenceMatcher(a=old, b=new, autojunk=False).get_opcodes():
        if kind == "replace" and end - start == new_end - new_start:
            opcodes.extend(
                (kind, index, index + 1, new_start + index - start, new_start + index - start + 1)
                for index in range(start, end)
            )
        else:
            opcodes.append((kind, start, end, new_start, new_end))
    return opcodes


def scoped_format(scope: Scope, name: str, formatted: str, tool: str, *, fix: bool) -> list[Finding]:
    path = scope.root / name
    old = path.read_text().splitlines(keepends=True)
    new = formatted.splitlines(keepends=True)
    aligned = False
    blocked = []
    if tool == "qmlformat" and scope.lines[name] is not None:
        layout, blocked = qml_range_layout(scope, name, old, new)
        aligned = layout is not new
        new = layout
    changes = []
    findings = [Finding(tool, name, line, "format", "format differs") for line in blocked]
    for kind, start, end, new_start, new_end in format_opcodes(old, new, aligned=aligned):
        if kind == "equal":
            continue
        touched = list(range(start + 1, max(start + 2, end + 1)))
        if not any(scope.contains(name, line) for line in touched):
            continue
        if tool == "qmlformat" and not all(scope.contains(name, line) for line in touched):
            continue
        if fix and all(scope.contains(name, line) for line in touched):
            changes.append((start, end, new[new_start:new_end]))
        else:
            number = next(line for line in touched if scope.contains(name, line))
            findings.append(Finding(tool, name, number, "format", "format differs"))
    if changes:
        candidate = list(old)
        for start, end, replacement in reversed(changes):
            candidate[start:end] = replacement
        if (
            scope.lines[name] is not None
            and candidate != new
            and format_token_inventory(old, tool) != format_token_inventory(candidate, tool)
        ):
            findings.extend(
                Finding(tool, name, start + 1, "format", "format crosses changed-line boundary") for start, _, _ in changes
            )
        else:
            path.write_text("".join(candidate))
    return findings


def qml_parse_failure(result: CompletedProcess[str], path: Path) -> bool:
    return result.returncode == 1 and not result.stdout and result.stderr.strip() == f"Failed to parse {path}"


def qml_base_limitation(scope: Scope, name: str, args: list[str]) -> str | None:
    if scope.base is None or scope.lines[name] is None:
        return None
    source = require(["git", "show", f"{scope.base}:{name}"], scope.root)
    with tempfile.TemporaryDirectory(dir=WORK) as directory:
        base = Path(directory) / Path(name).name
        base.write_text(source, encoding="utf-8")
        result = format_run([*args, str(base)], scope.root)
        if not qml_parse_failure(result, base):
            checked_output(result, scope.root)
            return None
    version = require([args[0], "--version"], scope.root).strip()
    declaration = r"(?m)(?:^|[;{])\s*property\s+string\s+id\b"
    current = (scope.root / name).read_text(encoding="utf-8")
    detail = " (property string id)" if re.search(declaration, source) and re.search(declaration, current) else ""
    return f"{name}: {version} tool limitation: failed to parse both fork and upstream {scope.base}{detail}"


class FormatOptions(TypedDict, total=False):
    upstream_files: set[str] | None
    limitations: dict[str, str] | None


def format_file(
    scope: Scope,
    name: str,
    tools: dict[str, str],
    *,
    fix: bool,
    **options: Unpack[FormatOptions],
) -> list[Finding]:
    upstream_files = options.get("upstream_files")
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
        args = [
            tools[tool],
            "--ignore-settings",
            "--normalize",
            "--newline",
            "unix",
            "--indent-width",
            "4",
            "--column-width",
            "123",
        ]
    result = format_run([*args, str(path)], scope.root)
    if tool == "qmlformat" and qml_parse_failure(result, path):
        limitation = qml_base_limitation(scope, name, args)
        if limitation is not None:
            limitations = options.get("limitations")
            if limitations is None or name not in limitations:
                sys.stderr.write(limitation + "\n")
            if limitations is not None:
                limitations[name] = limitation
            return []
    formatted = checked_output(result, scope.root)
    return scoped_format(scope, name, formatted, tool, fix=fix)


def directive_lines(path: Path) -> list[str]:
    language = "qml" if path.suffix == ".qml" else "javascript" if path.suffix in {".js", ".mjs"} else "cpp"
    lexer = get_lexer_by_name(language)
    parts = []
    for _, token, value in lexer.get_tokens_unprocessed(path.read_text(encoding="utf-8")):
        parts.append(value if token in Comment and token not in Comment.PreprocFile else re.sub(r"[^\n]", " ", value))
    return "".join(parts).splitlines()


@dataclass
class SuppressionState:
    blocks: set[str] = field(default_factory=set)
    diagnostic_stack: list[bool] = field(default_factory=lambda: [False])
    previous: bool = False

    def start(self, text: str) -> bool:
        directive = bool(
            re.search(
                r"NOLINT|(?:clang-format|qmlformat)\s+(?:off|on)|cppcheck-suppress|qmllint\s+disable|IWYU\s+pragma"
                r"|#\s*pragma.*diagnostic.*(?:ignored|disable)",
                text,
            ),
        )
        for family, pattern in (
            ("NOLINT", r"NOLINTBEGIN"),
            ("clang-format", r"clang-format\s+off"),
            ("qmlformat", r"qmlformat\s+off"),
            ("qmllint", r"qmllint\s+disable"),
            ("IWYU", r"IWYU\s+pragma:\s*begin_keep"),
        ):
            if re.search(pattern, text):
                self.blocks.add(family)
        if re.search(r"#\s*pragma.*diagnostic\s+push", text):
            self.diagnostic_stack.append(self.diagnostic_stack[-1])
        if re.search(r"#\s*pragma.*diagnostic.*(?:ignored|disable)", text):
            self.diagnostic_stack[-1] = True
        return bool(directive or self.blocks or self.diagnostic_stack[-1] or self.previous)

    def finish(self, text: str) -> None:
        for family, pattern in (
            ("NOLINT", r"NOLINTEND"),
            ("clang-format", r"clang-format\s+on"),
            ("qmlformat", r"qmlformat\s+on"),
            ("qmllint", r"qmllint\s+enable\s*$"),
            ("IWYU", r"IWYU\s+pragma:\s*end_keep"),
        ):
            if re.search(pattern, text):
                self.blocks.discard(family)
        if re.search(r"#\s*pragma.*diagnostic\s+pop", text):
            if len(self.diagnostic_stack) > 1:
                self.diagnostic_stack.pop()
            else:
                self.diagnostic_stack[-1] = False
        self.previous = "NOLINTNEXTLINE" in text


def suppressions(scope: Scope) -> list[Finding]:
    findings = []
    for name in scope.files(CPP | QML):
        state = SuppressionState()
        for number, text in enumerate(directive_lines(scope.root / name), 1):
            suppressed = state.start(text)
            if scope.contains(name, number) and suppressed:
                findings.append(
                    Finding(
                        "policy",
                        name,
                        number,
                        "suppression",
                        "source suppression requires gate-owned evidence and exception",
                    ),
                )
            state.finish(text)
    return findings


def style_assets(scope: Scope, clone: Path, revision: str) -> None:
    names = require(
        ["git", "ls-tree", "-r", "--name-only", revision, "--", "buildscripts/ci/checkcodestyle"],
        scope.root,
    ).splitlines()
    for name in names:
        path = clone / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(require(["git", "show", f"{revision}:{name}"], scope.root))
    require(["git", "add", "--", "buildscripts/ci/checkcodestyle"], clone)


def style_targets(scope: Scope, scan: Path, names: list[str]) -> dict[str, Path]:
    targets = {}
    for name in names:
        suffix = Path(name).suffix
        extension = (
            ".mm"
            if suffix.lower() in {".m", ".mm"}
            else ".h"
            if suffix.lower() in {".h", ".hh", ".hpp", ".hxx"}
            else ".cpp"
        )
        dest = scan / (name if suffix in {".cpp", ".c", ".cc", ".hpp", ".h", ".mm"} else name + extension)
        targets[name] = dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(scope.root / name, dest)
    return targets


def style_run(tools: dict[str, str], clone: Path, script: str, scan: Path) -> CompletedProcess[str]:
    environment = dict(os.environ)
    program_paths = [str(Path(tools["uncrustify"]).parent)]
    configured = environment.get("CMAKE_PROGRAM_PATH")
    if configured is not None and bool(configured):
        program_paths.append(configured)
    environment["CMAKE_PROGRAM_PATH"] = os.pathsep.join(program_paths)
    result = run([tools["cmake"], "-P", str(clone / script), str(scan)], clone, env=environment)
    selected = re.search(r"^UNCRUSTIFY_BIN:\s*(.+)$", result.stdout + result.stderr, re.MULTILINE)
    if not selected:
        raise Failure("upstream style did not identify its Uncrustify executable\n" + result.stdout + result.stderr)
    versions = []
    for executable in (selected[1].strip(), tools["uncrustify"]):
        version = re.search(r"\d+\.\d+\.\d+", require([executable, "--version"], clone))
        if not version:
            msg = f"Uncrustify version absent: {executable}"
            raise Failure(msg)
        versions.append(version[0])
    if versions[0] != versions[1]:
        msg = (
            f"upstream style must use current Uncrustify: {selected[1].strip()} ({versions[0]}); "
            f"expected {tools['uncrustify']} ({versions[1]})"
        )
        raise Failure(msg)
    return result


def style_findings(scope: Scope, clone: Path, targets: dict[str, Path], *, fix: bool) -> tuple[list[Finding], bool]:
    findings = []
    had_diff = False
    scan = clone / "_lintmax_scope"
    changed = set(
        require(["git", "--literal-pathspecs", "diff", "--name-only", "-z", "--", str(scan)], clone).split("\0"),
    )
    for name, target in targets.items():
        if str(target.relative_to(clone)) in changed:
            had_diff = True
            if fix:
                findings.extend(scoped_format(scope, name, target.read_text(), "upstream-style", fix=True))
            else:
                findings.extend(scoped_format(scope, name, target.read_text(), "upstream-style", fix=False))
    return findings, had_diff


def upstream_style(
    scope: Scope,
    tools: dict[str, str],
    *,
    fix: bool = False,
    files: set[str] | None = None,
) -> list[Finding]:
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
        require(
            ["git", "clone", "--quiet", "--shared", "--no-checkout", "--no-hardlinks", str(scope.root), str(clone)],
            scope.root,
        )
        revision = str(scope.base) if baseline_script else "HEAD"
        style_assets(scope, clone, revision)
        scan = clone / "_lintmax_scope"
        targets = style_targets(scope, scan, names)
        require(["git", "add", "--", "_lintmax_scope"], clone)
        result = style_run(tools, clone, script, scan)
        findings, had_diff = style_findings(scope, clone, targets, fix=fix)
        if result.returncode and (not had_diff or "Code style is incorrect" not in result.stdout + result.stderr):
            if EVIDENCE.get() is not None:
                command_log(result, clone)
            findings.append(failure("upstream-style", result.stdout + result.stderr))
        return findings


def compilation_entries(root: Path, build: Path) -> list[dict[str, Any]]:
    path = build / "compile_commands.json"
    if not path.is_file():
        msg = f"missing CMake compilation database: {path}; configure with CMAKE_EXPORT_COMPILE_COMMANDS=ON and unity OFF"
        raise Failure(
            msg,
        )
    if not (build / "CMakeCache.txt").is_file():
        msg = f"missing CMake configure evidence: {build / 'CMakeCache.txt'}"
        raise Failure(msg)
    cache = (build / "CMakeCache.txt").read_text()
    home = re.search(r"^CMAKE_HOME_DIRECTORY:INTERNAL=(.+)$", cache, re.MULTILINE)
    if not home or Path(home[1]).resolve() != root:
        msg = f"CMake database does not belong to {root}: {build}"
        raise Failure(msg)
    entries = json.loads(path.read_text())
    if not isinstance(entries, list) or not entries:
        msg = f"empty or invalid compilation database: {path}"
        raise Failure(msg)
    return [normalize_entry(entry, build) for entry in entries]


def database(scope: Scope, build: Path) -> list[dict[str, Any]]:
    entries = compilation_entries(scope.root, build)
    normalized = []
    present = set()
    for entry in entries:
        normalized.append(entry)
        present.add(str(Path(entry["file"]).resolve()))
    sources = scope.files({".c", ".cc", ".cpp", ".cxx", ".m", ".mm"})
    wanted = {str(scope.root / name) for name in sources}
    missing = wanted - present
    for variant in sorted((build / "lintmax-variants").glob("*/compile_commands.json")):
        for entry in compilation_entries(scope.root, variant.parent):
            file = Path(entry["file"]).resolve()
            if str(file) in missing:
                normalized.append(entry)
                present.add(str(file))
    for name in sources:
        if str(scope.root / name) not in present:
            msg = f"changed source absent from compilation database: {name}"
            raise Failure(msg)
    headers = scope.files({".h", ".hh", ".hpp", ".hxx"})
    if headers:
        return normalized
    return [entry for entry in normalized if str(Path(entry["file"]).resolve()) in wanted]


def newest_standard(compiler: str, cwd: Path) -> str:
    supported = []
    for standard in ("c++2d", "c++2c", "c++26", "c++23", "c++20", "c++17"):
        result = run([compiler, "-x", "c++", f"-std={standard}", "-dM", "-E", "-"], cwd, "")
        match = re.search(r"^#define __cplusplus (\d+)L", result.stdout, re.MULTILINE)
        if result.returncode == 0 and match:
            supported.append((int(match[1]), standard))
    if not supported:
        msg = f"no accepted C++ standard from {compiler}"
        raise Failure(msg)
    return max(supported)[1]


def textual_arguments(original: list[str]) -> list[str]:
    textual = []
    index = 0
    while index < len(original):
        if original[index] == "--":
            textual.extend(original[index:])
            break
        if original[index : index + 2] == ["-Xclang", "-include-pch"]:
            index += 4 if original[index + 2 : index + 3] == ["-Xclang"] else 3
        elif original[index] == "-include-pch":
            index += 2
        else:
            textual.append(original[index])
            index += 1
    return textual


def diagnostic_entry(entry: dict[str, Any], standard: str) -> dict[str, Any]:
    cxx = Path(entry["file"]).suffix not in {".c", ".m"}
    textual = textual_arguments(entry["arguments"])
    args = [textual[0], "--no-default-config"]
    skip = False
    for index, arg in enumerate(textual[1:], 1):
        if arg == "--":
            args.extend(textual[index:])
            break
        if skip:
            skip = False
            continue
        if arg in {"-o", "-include-pch"}:
            skip = True
        elif arg == "-w" or arg.startswith(("-Wno", "-fdiagnostics")) or (cxx and arg.startswith("-std=")):
            continue
        else:
            args.append(arg)
    diagnostics = [
        "-Weverything",
        "-Werror",
        "-ferror-limit=0",
        "-Wno-missing-include-dirs",
        "-Wno-missing-sysroot",
        "-Wno-unused-command-line-argument",
    ]
    if cxx:
        diagnostics = [f"-std={standard}", *diagnostics, "-Wno-c++98-compat", "-Wno-c++98-compat-pedantic"]
    position = args.index("--") if "--" in args else len(args)
    args[position:position] = diagnostics
    return {
        **entry,
        "file": str(Path(entry["file"]).resolve()),
        "arguments": args,
        "lintmax-iwyu-arguments": [textual[0], "--no-default-config", *textual[1:]],
    }


def cache_tidy(entry: dict[str, Any], exported: Path, result: CompletedProcess[str]) -> None:
    metadata = json.loads((exported.parent / "cache.json").read_text())
    if metadata["hit"] or metadata["directory"] is None:
        return
    validate_inputs(entry)
    write_result(
        Path(metadata["directory"]),
        {
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "fixes": (exported.parent / "native-fixes.yaml").read_text(encoding="utf-8") if exported.exists() else None,
        },
    )


def recursion_crash(result: CompletedProcess[str] | Failure) -> bool:
    if isinstance(result, Failure) or result.returncode in {0, 1}:
        return False
    output = result.stdout + result.stderr
    return "ASTMatcher: Processing 'misc-no-recursion'" in output and "NoRecursionCheck::handleSCC" in output


def tidy_execute(
    job: tuple[int, dict[str, Any]],
    tools: dict[str, str],
    folder: Path,
    _line_filter: list[dict[str, Any]],
    language: str = "c++",
    *,
    replay_crash: bool = False,
) -> tuple[dict[str, Any], Path, CompletedProcess[str] | Failure]:
    index, entry = job
    compilation = {**entry, "arguments": read_arguments(entry["arguments"], Path(entry["directory"]))}
    unit = folder / f"tidy-unit-{index}"
    exported = unit / "fixes.yaml"
    unit.mkdir(exist_ok=True)
    (unit / "compile_commands.json").write_text(
        json.dumps([{key: value for key, value in compilation.items() if not key.startswith("lintmax-")}]),
    )
    exported.unlink(missing_ok=True)
    config = tidy_config(tools["clang-tidy"], language)
    if replay_crash:
        policy = json.loads(config)
        policy["Checks"] += ",-misc-no-recursion"
        config = json.dumps(policy)
    if entry.get("lintmax-iwyu-owner"):
        policy = json.loads(config)
        policy["Checks"] += ",-misc-include-cleaner"
        config = json.dumps(policy)
    cached = context_directory(
        entry,
        "clang-tidy",
        tools["clang-tidy"],
        {
            "arguments": compilation["arguments"],
            "config": config,
            "reader": parser_identity(),
        },
    )
    saved = read_result(cached)
    if saved is not None:
        if saved["fixes"] is not None:
            exported.write_text(saved["fixes"])
        result = CompletedProcess[str](entry["arguments"], saved["returncode"], saved["stdout"], saved["stderr"])
        (unit / "cache.json").write_text(json.dumps({"hit": True}))
        (unit / "output.log").write_text(result.stdout + result.stderr)
        return entry, exported, result
    result = run(
        [
            tools["clang-tidy"],
            entry["file"],
            f"-p={unit}",
            f"--config={config}",
            "--warnings-as-errors=*",
            f"--export-fixes={exported}",
            "--quiet",
        ],
        Path(entry["directory"]),
    )
    (unit / "output.log").write_text(result.stdout + result.stderr)
    (unit / "cache.json").write_text(json.dumps({"hit": False, "directory": str(cached) if cached is not None else None}))
    return entry, exported, result


class TidyUnitOptions(TypedDict, total=False):
    replay_crash: bool
    language: str
    scope: Scope | None


def tidy_unit(
    job: tuple[int, dict[str, Any]],
    tools: dict[str, str],
    folder: Path,
    line_filter: list[dict[str, Any]],
    **options: Unpack[TidyUnitOptions],
) -> tuple[dict[str, Any], Path, CompletedProcess[str] | Failure]:
    language = options.get("language", "c++")
    scope = options.get("scope")
    try:
        result = tidy_execute(job, tools, folder, line_filter, language, replay_crash=options.get("replay_crash", False))
        if recursion_crash(result[2]):
            return result
        if result[1].is_file():
            shutil.copyfile(result[1], result[1].parent / "native-fixes.yaml")
        validate_tidy_removals(result[0], result[1], scope)
    except (Failure, OSError, ValueError, KeyError, TypeError) as error:
        return job[1], folder / f"tidy-unit-{job[0]}" / "fixes.yaml", Failure(str(error))
    else:
        return result


def tidy_report(exported: Path) -> list[dict[str, Any]]:
    try:
        report = yaml.safe_load(exported.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        msg = f"invalid YAML: {error}"
        raise Failure(msg) from error
    if not isinstance(report, dict) or not isinstance(report.get("Diagnostics"), list):
        msg = f"invalid YAML report schema\n{exported.read_text(encoding='utf-8')}"
        raise Failure(msg)
    diagnostics = report["Diagnostics"]
    if any(
        not isinstance(diagnostic, dict)
        or not isinstance(diagnostic.get("DiagnosticName"), str)
        or not isinstance(diagnostic.get("DiagnosticMessage"), dict)
        or not isinstance(diagnostic["DiagnosticMessage"].get("Message"), str)
        for diagnostic in diagnostics
    ):
        msg = f"invalid diagnostic schema\n{exported.read_text(encoding='utf-8')}"
        raise Failure(msg)
    return diagnostics


def required_cleaner_header(
    diagnostic: dict[str, Any],
    entry: dict[str, Any],
    path: Path,
    line: int,
    *,
    accepted: dict[Path, tuple[set[int], list[str]]] | None = None,
) -> bool:
    return bool(
        diagnostic["DiagnosticName"] == "misc-include-cleaner"
        and "not used directly" in diagnostic["DiagnosticMessage"]["Message"]
        and removal_required(entry, path, line, accepted=accepted),
    )


def validate_tidy_removals(entry: dict[str, Any], exported: Path, scope: Scope | None = None) -> None:
    if not exported.is_file():
        return
    diagnostics = tidy_report(exported)
    updated = False
    accepted: dict[Path, tuple[set[int], list[str]]] = {}
    for diagnostic in diagnostics:
        if diagnostic["DiagnosticName"] != "misc-include-cleaner" or "LintmaxRequiredHeader" in diagnostic:
            continue
        message = diagnostic["DiagnosticMessage"]
        path = (Path(entry["directory"]) / message.get("FilePath", "")).resolve()
        if path.is_file():
            line = line_at(path, int(message.get("FileOffset", 0)))
            if scope is not None and not scope.contains(path, line):
                continue
            diagnostic["LintmaxRequiredHeader"] = required_cleaner_header(
                diagnostic,
                entry,
                path,
                line,
                accepted=accepted,
            )
            updated = True
    if not updated:
        return
    payload = yaml.safe_load(exported.read_text(encoding="utf-8"))
    payload["Diagnostics"] = diagnostics
    exported.write_text(yaml.safe_dump(payload), encoding="utf-8")


def tidy_note_location(
    notes: list[dict[str, Any]],
    entry: dict[str, Any],
    scope: Scope | None,
) -> tuple[Path, int] | None:
    locations = []
    for note in notes:
        name = note.get("FilePath")
        offset = note.get("FileOffset")
        if not name or not isinstance(offset, int) or offset < 0:
            continue
        path = (Path(entry["directory"]) / name).resolve()
        if path.is_file() and offset <= path.stat().st_size:
            locations.append((path, line_at(path, offset)))
    if locations:
        return next(
            (location for location in locations if scope is not None and scope.contains(*location)),
            locations[0],
        )
    return None


def tidy_location(diagnostic: dict[str, Any], entry: dict[str, Any], scope: Scope | None = None) -> tuple[Path, int]:
    message = diagnostic["DiagnosticMessage"]
    notes = diagnostic.get("Notes", [])
    if not message.get("FilePath"):
        sources = [note for note in notes if not str(note.get("Message", "")).startswith("expanded from")]
        location = tidy_note_location(sources, entry, scope)
        if location is not None:
            return location
    for index, note in enumerate(notes):
        if str(note.get("Message", "")).startswith("expanded from macro"):
            definitions = {
                (item.get("FilePath"), item.get("FileOffset"))
                for item in notes
                if str(item.get("Message", "")).startswith("expanded from")
            }
            candidates = [
                candidate
                for candidate in [message, *notes[:index]]
                if (candidate.get("FilePath"), candidate.get("FileOffset")) not in definitions
            ]
            message = next(
                (candidate for candidate in candidates if candidate.get("FilePath")),
                {},
            )
            break
    name = message.get("FilePath")
    offset = message.get("FileOffset")
    if not name or not isinstance(offset, int) or offset < 0:
        msg = f"unattributable diagnostic location: {diagnostic['DiagnosticName']}"
        raise Failure(msg)
    path = Path(name)
    if not path.is_absolute():
        path = Path(entry["directory"]) / path
    path = path.resolve()
    if not path.is_file() or offset > path.stat().st_size:
        msg = f"unattributable diagnostic location: {path}:{offset}"
        raise Failure(msg)
    return path, line_at(path, offset)


def tidy_abort_message(entry: dict[str, Any], result: CompletedProcess[str]) -> str:
    errors = [
        line
        for line in (result.stdout + "\n" + result.stderr).splitlines()
        if re.search(r"(?:^|: )(?:fatal )?error: ", line) and "-warnings-as-errors]" not in line
    ]
    detail = "\n".join(errors) or result.stderr
    return f"{entry['file']}: compiler stopped before completing analysis\n{detail}"


def tidy_compiler_error(entry: dict[str, Any], result: CompletedProcess[str]) -> bool:
    output = result.stderr
    marker = re.search(r"(?m)^" + re.escape(f"Error while processing {entry['file']}.") + r"$", output)
    if marker is None:
        return False
    diagnostic = re.search(r"(?m)^\S.*?:\d+:\d+: (?:fatal )?(?:error|warning|note):", output)
    return diagnostic is None or marker.start() <= diagnostic.start()


@dataclass
class TidyAnalysis:
    scope: Scope
    fix: bool
    findings: list[Finding] = field(default_factory=list)
    replacements: dict[str, list[tuple[int, int, bytes]]] = field(default_factory=dict)

    def collect(self, diagnostic: dict[str, Any], entry: dict[str, Any]) -> None:
        message = diagnostic["DiagnosticMessage"]
        path, number = tidy_location(diagnostic, entry, self.scope)
        if not self.scope.contains(path, number):
            if diagnostic["DiagnosticName"] == "clang-diagnostic-error":
                self.findings.append(failure("clang-tidy", f"analysis blocked at {path}:{number}: {message['Message']}"))
            return
        if diagnostic.get("LintmaxRequiredHeader"):
            return
        fixes = message.get("Replacements", [])
        if self.fix and fixes and all(replacement_in_scope(self.scope, replacement) for replacement in fixes):
            for replacement in fixes:
                self.replacements.setdefault(replacement["FilePath"], []).append((
                    int(replacement["Offset"]),
                    int(replacement["Length"]),
                    replacement["ReplacementText"].encode(),
                ))
        else:
            self.findings.append(
                Finding(
                    "clang-tidy",
                    str(path.relative_to(self.scope.root)),
                    number,
                    diagnostic["DiagnosticName"],
                    message["Message"],
                ),
            )

    def consume(
        self,
        entry: dict[str, Any],
        exported: Path,
        result: CompletedProcess[str] | Failure,
    ) -> bool:
        if isinstance(result, Failure):
            self.findings.append(failure("clang-tidy", f"{entry['file']}: {result}"))
            return False
        if not exported.is_file():
            if result.returncode:
                self.findings.append(failure("clang-tidy", result.stdout + result.stderr))
            return result.returncode == 0
        try:
            diagnostics = tidy_report(exported)
        except Failure as error:
            self.findings.append(failure("clang-tidy", f"{entry['file']}: {error}"))
            return False
        complete = self.completeness(entry, result, diagnostics)
        for diagnostic in diagnostics:
            try:
                self.collect(diagnostic, entry)
            except (Failure, OSError, ValueError, KeyError, TypeError) as error:
                self.findings.append(failure("clang-tidy", f"{entry['file']}: {error}"))
                complete = False
        return complete

    def completeness(
        self,
        entry: dict[str, Any],
        result: CompletedProcess[str],
        diagnostics: list[dict[str, Any]],
    ) -> bool:
        compiler_failed = tidy_compiler_error(entry, result)
        blocked = (
            result.returncode not in {0, 1}
            or compiler_failed
            or any(diagnostic["DiagnosticName"] == "clang-diagnostic-error" for diagnostic in diagnostics)
        )
        if compiler_failed or "too many errors emitted" in result.stdout + result.stderr:
            blocked = True
            self.findings.append(failure("clang-tidy", tidy_abort_message(entry, result)))
        if result.returncode not in {0, 1}:
            self.findings.append(failure("clang-tidy", f"exit {result.returncode}: {result.stdout}{result.stderr}"))
        if result.returncode and not diagnostics:
            self.findings.append(failure("clang-tidy", result.stdout + result.stderr))
        return not blocked

    def apply(self) -> list[Finding]:
        for name, edits in self.replacements.items():
            path = Path(name)
            data = path.read_bytes()
            boundary = len(data) + 1
            for offset, length, content in sorted(set(edits), reverse=True):
                if offset + length > boundary:
                    msg = f"overlapping clang-tidy replacements in {name}"
                    raise Failure(msg)
                data = data[:offset] + content + data[offset + length :]
                boundary = offset
            path.write_bytes(data)
        return list(dict.fromkeys(self.findings))


def enum_replay(
    entry: dict[str, Any],
    result: CompletedProcess[str] | Failure,
    scope: Scope,
) -> dict[str, Any] | None:
    if isinstance(result, Failure) or result.returncode != 1 or not tidy_compiler_error(entry, result):
        return None
    errors = tidy_abort_message(entry, result).splitlines()[1:]
    for error in errors:
        match = re.fullmatch(
            r"(.+):(\d+):\d+: error: invalid bitwise operation between different enumeration types .*"
            r"\[clang-diagnostic-enum-enum-conversion\]",
            error,
        )
        if not match or scope.contains(Path(match[1]), int(match[2])):
            return None
    original = entry.get("lintmax-iwyu-arguments", [])
    end = original.index("--") if "--" in original else len(original)
    standards = [arg for arg in original[:end] if arg.startswith("-std=")]
    if not errors or not standards:
        return None
    arguments = list(entry["arguments"])
    position = next((index for index, arg in enumerate(arguments) if arg.startswith("-std=")), None)
    if position is None:
        return None
    arguments[position] = standards[-1]
    return {**entry, "arguments": arguments}


type TidyResult = tuple[dict[str, Any], Path, CompletedProcess[str] | Failure]


def complete_unit(
    analysis: TidyAnalysis,
    index: int,
    unit: TidyResult,
    tools: dict[str, str],
    language: str,
) -> TidyResult:
    entry, exported, result = unit
    replay = enum_replay(entry, result, analysis.scope)
    if replay is None or not exported.is_file():
        return unit
    for diagnostic in tidy_report(exported):
        analysis.collect(diagnostic, entry)
    return tidy_unit((index, replay), tools, exported.parent, [], language=language, scope=analysis.scope)


def judge_unit(
    analysis: TidyAnalysis,
    index: int,
    unit: TidyResult,
    tools: dict[str, str],
    language: str,
) -> bool:
    entry, exported, result = complete_unit(analysis, index, unit, tools, language)
    if isinstance(result, CompletedProcess) and recursion_crash(result):
        if EVIDENCE.get() is not None:
            log = command_log(result, Path(entry["directory"]))
            shutil.copyfile(exported.parent / "compile_commands.json", log.with_suffix(".json"))
        analysis.findings.append(
            failure(
                "clang-tidy",
                f"misc-no-recursion crashed (exit {result.returncode}) https://github.com/llvm/llvm-project/issues/254758\n"
                f"{entry['file']}\n{result.stdout}{result.stderr}",
            ),
        )
        retry = tidy_unit(
            (index, entry),
            tools,
            exported.parent,
            [],
            language=language,
            scope=analysis.scope,
            replay_crash=True,
        )
        analysis.consume(*retry)
        return False
    judged = analysis.consume(entry, exported, result)
    if judged and isinstance(result, CompletedProcess):
        cache_tidy(entry, exported, result)
    elif isinstance(result, CompletedProcess) and EVIDENCE.get() is not None:
        log = command_log(result, Path(entry["directory"]))
        shutil.copyfile(exported.parent / "compile_commands.json", log.with_suffix(".json"))
    return judged


class TidyOptions(TypedDict, total=False):
    fix: Required[bool]
    iwyu: set[int]
    completed: set[int] | None
    languages: list[str] | None
    applicable: set[int] | None


def tidy(
    scope: Scope,
    entries: list[dict[str, Any]],
    tools: dict[str, str],
    folder: Path,
    **options: Unpack[TidyOptions],
) -> list[Finding]:
    fix = options["fix"]
    completed = options.get("completed")
    languages = options.get("languages")
    if languages is not None and len(languages) != len(entries):
        msg = "clang-tidy language inventory does not match compilation contexts"
        raise Failure(msg)
    analysis = TidyAnalysis(scope, fix)
    entries = cache_entries(entries, fix=fix)
    owners = options.get("iwyu", set())
    entries = [{**entry, "lintmax-iwyu-owner": index in owners} for index, entry in enumerate(entries)]
    applicable = options.get("applicable")
    jobs = [(index, entry) for index, entry in enumerate(entries) if applicable is None or index in applicable]

    def analyze_unit(job: tuple[int, dict[str, Any]]) -> tuple[int, TidyAnalysis, bool]:
        index, original = job
        language = languages[index] if languages is not None else "c++"
        unit = tidy_unit(job, tools, folder, [], language=language, scope=scope)
        local = TidyAnalysis(scope, fix)
        try:
            judged = judge_unit(local, index, unit, tools, language)
        except (Failure, OSError, ValueError, KeyError, TypeError) as error:
            local.findings.append(failure("clang-tidy", f"{original['file']}: {error}"))
            judged = False
        return index, local, judged

    results = {}
    for index, local, judged in rolling_map(analyze_unit, jobs, lambda width: ThreadPoolExecutor(max_workers=width)):
        results[index] = local
        if judged and completed is not None:
            completed.add(index)
    for index, _ in jobs:
        local = results[index]
        analysis.findings.extend(local.findings)
        for name, edits in local.replacements.items():
            analysis.replacements.setdefault(name, []).extend(edits)
    return analysis.apply()


def replacement_in_scope(scope: Scope, replacement: dict[str, Any]) -> bool:
    path = Path(replacement["FilePath"])
    start = int(replacement["Offset"])
    end = start + int(replacement["Length"])
    return all(
        scope.contains(path, number) for number in range(line_at(path, start), line_at(path, max(start, end - 1)) + 1)
    )


def cppcheck_entry(entry: dict[str, Any]) -> dict[str, Any]:
    original = entry["arguments"]
    arguments = []
    index = 0
    while index < len(original):
        if original[index] == "--":
            arguments.extend(original[index:])
            break
        if original[index : index + 2] == ["-Xclang", "-include"]:
            index += 2
            if original[index : index + 1] == ["-Xclang"]:
                index += 1
            if index >= len(original):
                msg = f"missing textual PCH argument: {entry['file']}"
                raise Failure(msg)
            arguments.extend(["-include", original[index]])
        else:
            arguments.append(original[index])
        index += 1
    return {**entry, "arguments": arguments}


def cache_cppcheck(folder: Path, result: CompletedProcess[str]) -> None:
    path = folder / "cppcheck-cache.json"
    if not path.exists():
        return
    metadata = json.loads(path.read_text())
    if not metadata["hit"]:
        write_result(
            Path(metadata["directory"]),
            {
                "returncode": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
            },
        )


def cppcheck_run(
    entries: list[dict[str, Any]],
    tools: dict[str, str],
    folder: Path,
) -> CompletedProcess[str]:
    note = folder / "cppcheck-cache.json"
    note.unlink(missing_ok=True)
    if entries and all("lintmax-cache" in entry for entry in entries):
        root = Path(entries[0]["lintmax-cache"]["root"])
        models = Path(tools["cppcheck"]).resolve().parents[1] / "share/cppcheck/cfg"
        identity = digest({
            "binary": executable_digest(tools["cppcheck"]),
            "implementation": tool_implementation("cppcheck"),
            "models": {str(path): file_digest(path) for path in sorted(models.glob("*.cfg"))},
        })
        program = root / "cppcheck-program" / identity
        program.mkdir(parents=True, exist_ok=True)
        report = program / digest(entries)
        report.mkdir(exist_ok=True)
        with locked(program):
            saved = read_result(report)
            if saved is None:
                result = cppcheck_execute(entries, tools, program)
            else:
                result = CompletedProcess[str]([tools["cppcheck"]], saved["returncode"], saved["stdout"], saved["stderr"])
            (folder / "cppcheck.stdout.log").write_text(result.stdout)
            (folder / "cppcheck.stderr.xml").write_text(result.stderr)
            note.write_text(json.dumps({"hit": saved is not None, "directory": str(report)}))
            return result
    return cppcheck_execute(entries, tools, folder)


def cppcheck_execute(
    entries: list[dict[str, Any]],
    tools: dict[str, str],
    folder: Path,
) -> CompletedProcess[str]:
    path = folder / "cppcheck-db.json"
    records = []
    for entry in entries:
        record = cppcheck_entry(entry)
        source = Path(entry["file"])
        argument = (
            "./" + str(source.relative_to(Path(entry["directory"]).resolve(), walk_up=True))
            if source.is_absolute()
            else str(source)
        )
        record["arguments"] = [argument if value == entry["file"] else value for value in record["arguments"]]
        records.append(record)
    path.write_text(json.dumps(records))
    build = folder / "cppcheck-build"
    build.mkdir(exist_ok=True)
    workers = min(parallelism().contexts, len(entries))
    _, models = cppcheck_models(tools["cppcheck"])
    libraries = [f"--library={model}" for model in models]
    result = run(
        [
            tools["cppcheck"],
            f"--project={path}",
            f"--cppcheck-build-dir={build}",
            f"-j{workers}",
            *libraries,
            "--enable=all",
            "--inconclusive",
            "--check-level=exhaustive",
            "--force",
            "--error-exitcode=1",
            "--xml",
            "--xml-version=2",
        ],
        folder,
        timeout=600 * ((len(entries) + workers - 1) // workers),
    )
    (folder / "cppcheck.stdout.log").write_text(result.stdout)
    (folder / "cppcheck.stderr.xml").write_text(result.stderr)
    return result


def cppcheck_report(result: CompletedProcess[str]) -> list[ET.Element]:
    try:
        report = ET.fromstring(result.stderr)
    except ET.ParseError as error:
        msg = f"cppcheck invalid report: {result.stdout}{result.stderr}"
        raise Failure(msg) from error
    metadata = report.find("cppcheck")
    container = report.find("errors")
    if (
        report.tag != "results"
        or report.get("version") != "2"
        or metadata is None
        or metadata.get("version") in {None, ""}
        or container is None
    ):
        msg = f"cppcheck invalid XML report schema\n{result.stdout}{result.stderr}"
        raise Failure(msg)
    errors = list(container)
    if any(
        error.tag != "error" or any(error.get(name) in {None, ""} for name in ("id", "severity", "msg"))
        for error in errors
    ):
        msg = f"cppcheck invalid diagnostic schema\n{result.stdout}{result.stderr}"
        raise Failure(msg)
    if any(
        location.get("file") in {None, ""} or re.fullmatch(r"\d+", location.get("line", "")) is None
        for error in errors
        for location in error.findall("location")
    ):
        msg = f"cppcheck invalid location schema\n{result.stdout}{result.stderr}"
        raise Failure(msg)
    if result.returncode not in {0, 1} or (result.returncode and not errors):
        msg = f"cppcheck exit {result.returncode}: {result.stdout}{result.stderr}"
        raise Failure(msg)
    return errors


CPPCHECK_BLOCKERS = frozenset({
    "syntaxError",
    "internalError",
    "internalAstError",
    "preprocessorErrorDirective",
    "noValidConfiguration",
    "unknownMacro",
    "missingFile",
})


def cppcheck_coverage(
    result: CompletedProcess[str],
    entries: list[dict[str, Any]],
    errors: list[ET.Element],
) -> tuple[set[int], set[int], bool]:
    critical = any(
        error.get("id") == "checkersReport" and "critical errors" in error.get("msg", "").lower() for error in errors
    )
    blockers = [error for error in errors if error.get("id") in CPPCHECK_BLOCKERS]
    by_file = {str(Path(entry["file"]).resolve()): index for index, entry in enumerate(entries)}
    attributed = set()
    for error in blockers:
        filename = error.get("file0")
        if filename is not None and filename in by_file:
            attributed.add(by_file[filename])
    attributable = all(error.get("file0") in by_file for error in blockers) and (not critical or bool(blockers))
    attempted = {
        index
        for index, entry in enumerate(entries)
        if re.search(rf"(?m)^Checking {re.escape(entry['file'])}(?:\s|:|\.\.\.)", result.stdout)
    }
    return attempted, attributed, attributable


def cppcheck_findings(scope: Scope, errors: list[ET.Element]) -> list[Finding]:
    findings = []
    for error in errors:
        if (
            error.get("id") == "checkersReport"
            and error.get("severity") == "information"
            and not error.findall("location")
        ):
            if "critical errors" in error.get("msg", "").lower():
                findings.append(failure("cppcheck", error.get("msg", "critical checker failure")))
            continue
        locations = error.findall("location")
        selected = [
            location for location in locations if scope.contains(location.get("file", ""), int(location.get("line", "0")))
        ]
        if not locations:
            findings.append(failure("cppcheck", f"{error.get('id')}: {error.get('msg')}"))
        elif selected:
            location = selected[0]
            findings.append(
                Finding(
                    "cppcheck",
                    location.get("file", ""),
                    int(location.get("line", "0")),
                    error.get("id", "unknown"),
                    error.get("verbose", error.get("msg", "")),
                ),
            )
        elif error.get("id") in CPPCHECK_BLOCKERS:
            findings.append(failure("cppcheck", f"analysis blocked: {error.get('msg')}"))
    return findings


class CppcheckBatchOptions(TypedDict, total=False):
    completed: set[int] | None
    blocked_contexts: set[int] | None


def cppcheck_batch(
    scope: Scope,
    entries: list[dict[str, Any]],
    tools: dict[str, str],
    folder: Path,
    **options: Unpack[CppcheckBatchOptions],
) -> list[Finding]:
    completed = options.get("completed")
    blocked_contexts = options.get("blocked_contexts")
    result = cppcheck_run(entries, tools, folder)
    try:
        errors = cppcheck_report(result)
        findings = cppcheck_findings(scope, errors)
        attempted, attributed, attributable = cppcheck_coverage(result, entries, errors)
    except Failure:
        if EVIDENCE.get() is not None:
            command_log(result, folder)
        raise
    if EVIDENCE.get() is not None and any(item.rule == "failure" for item in findings):
        command_log(result, folder)
    if attributable:
        if completed is not None:
            completed.update(attempted - attributed)
        if blocked_contexts is not None:
            blocked_contexts.update(attributed)
    if attempted != set(range(len(entries))):
        findings.append(
            failure(
                "cppcheck",
                "analysis omitted submitted contexts: "
                + ", ".join(entry["file"] for index, entry in enumerate(entries) if index not in attempted),
            ),
        )
    elif not attributed and attributable:
        cache_cppcheck(folder, result)
    return list(dict.fromkeys(findings))


def cppcheck_prepare(
    scope: Scope,
    entries: list[dict[str, Any]],
    tools: dict[str, str],
    folder: Path,
    *,
    applicable: set[int] | None = None,
) -> tuple[list[dict[str, Any]], list[int], dict[str, int], list[Finding]]:
    modeled_macros, _ = cppcheck_models(tools["cppcheck"])
    changed = frozenset(str((scope.root / name).resolve()) for name in scope.files(CPP))
    paths = lru_cache(maxsize=None)(canonical_path)
    path_lock = Lock()
    fingerprints: dict[str, tuple[str, bool]] = {
        path: (value, False)
        for entry in entries
        for path, value in entry.get("lintmax-cache", {}).get("digests", {}).items()
    }

    def fingerprint(path: Path) -> tuple[str, bool]:
        with path_lock:
            name = str(path)
            if name not in fingerprints:
                fingerprints[name] = input_digest(path)
            return fingerprints[name]

    def canonical(directory: str, filename: str) -> Path:
        with path_lock:
            return paths(directory, filename)

    def prepare(job: tuple[int, dict[str, Any]]) -> tuple[int, dict[str, Any] | Failure]:
        index, entry = job
        try:
            source = cached_source(
                scope.root,
                entry,
                folder / f"cppcheck-source-{index}",
                canonical,
                PreprocessPolicy(modeled_macros, changed, fingerprint),
            )
        except (Failure, OSError, ValueError, KeyError, TypeError) as error:
            return index, Failure(str(error))
        else:
            return index, source

    findings = []
    prepared = []
    original_indices = []
    for index, result in ordered_map(
        prepare,
        ((index, entry) for index, entry in enumerate(entries) if applicable is None or index in applicable),
        lambda width: ThreadPoolExecutor(max_workers=width),
        lambda: parallelism().contexts,
    ):
        if isinstance(result, Failure):
            findings.append(failure("cppcheck", result))
        else:
            original_indices.append(index)
            prepared.append(result)
    cache = paths.cache_info()
    statistics = {"hits": cache.hits, "requests": cache.hits + cache.misses, "unique": cache.currsize}
    return prepared, original_indices, statistics, findings


@dataclass
class CppcheckProgress:
    entries: list[dict[str, Any]]
    folder: Path
    applicable: set[int] | None
    completed: set[int] | None
    judged: set[int] = field(default_factory=set)
    findings: list[Finding] = field(default_factory=list)

    def finish(self, statistics: dict[str, int]) -> list[Finding]:
        (self.folder / "cppcheck-paths.json").write_text(json.dumps(statistics, indent=2) + "\n")
        for index, entry in enumerate(self.entries):
            directory = self.folder / f"cppcheck-unit-{index}"
            directory.mkdir(exist_ok=True)
            (directory / "coverage.json").write_text(
                json.dumps(
                    {
                        "applicable": self.applicable is None or index in self.applicable,
                        "file": entry["file"],
                        "completed": index in self.judged,
                    },
                    indent=2,
                )
                + "\n",
            )
        if self.completed is not None:
            self.completed.update(self.judged)
        return list(dict.fromkeys(self.findings))

    def unit(
        self,
        job: tuple[int, dict[str, Any]],
        scope: Scope,
        tools: dict[str, str],
    ) -> tuple[int, bool, list[Finding]]:
        index, entry = job
        directory = self.folder / f"cppcheck-unit-{index}"
        directory.mkdir(exist_ok=True)
        judged: set[int] = set()
        try:
            result = cppcheck_batch(scope, [entry], tools, directory, completed=judged)
        except (Failure, OSError, ValueError, KeyError, TypeError) as error:
            result = [failure("cppcheck", f"{entry['file']}: {error}")]
        (directory / "findings.json").write_text(json.dumps([finding.__dict__ for finding in result], indent=2) + "\n")
        return index, 0 in judged, result


class CppcheckOptions(TypedDict, total=False):
    completed: set[int] | None
    applicable: set[int] | None


def cppcheck(
    scope: Scope,
    entries: list[dict[str, Any]],
    tools: dict[str, str],
    folder: Path,
    **options: Unpack[CppcheckOptions],
) -> list[Finding]:
    completed = options.get("completed")
    applicable = options.get("applicable")
    progress = CppcheckProgress(entries, folder, applicable, completed)
    prepared, original_indices, statistics, progress.findings = cppcheck_prepare(
        scope,
        entries,
        tools,
        folder,
        applicable=applicable,
    )
    if not prepared:
        return progress.finish(statistics)
    batch_completed: set[int] = set()
    batch_blocked: set[int] = set()
    progress.findings.extend(
        cppcheck_batch(
            scope,
            prepared,
            tools,
            folder,
            completed=batch_completed,
            blocked_contexts=batch_blocked,
        ),
    )
    progress.judged.update(original_indices[index] for index in batch_completed)
    if batch_completed | batch_blocked == set(range(len(prepared))) or len(prepared) <= 1:
        return progress.finish(statistics)
    for index, judged, result in ordered_map(
        lambda job: progress.unit(job, scope, tools),
        (
            (original_indices[index], entry)
            for index, entry in enumerate(prepared)
            if index not in batch_completed | batch_blocked
        ),
        lambda width: ThreadPoolExecutor(max_workers=width),
        lambda: parallelism().contexts,
    ):
        if judged:
            progress.judged.add(index)
        progress.findings.extend(result)
    return progress.finish(statistics)


def qml_edits(scope: Scope, suggestion: dict[str, Any]) -> list[tuple[Path, int, int, str]]:
    edits = []
    for edit in suggestion.get("documentEdits", []):
        path = Path(edit["filename"]).resolve()
        location = edit["location"]
        offset, length = int(location["charOffset"]), int(location["length"])
        content = path.read_text().encode("utf-16-le")
        first = content[: offset * 2].decode("utf-16-le").count("\n") + 1
        last = content[: (offset + length) * 2].decode("utf-16-le").count("\n") + 1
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
    match = re.fullmatch(
        r'(?:Could not compile function [\w.$]+: )?Instruction "(generate_\w+)" not implemented',
        message.get("message", ""),
    )
    return match is not None and match[1] in QML_COMPILER_EXCEPTIONS.get(version, frozenset())


def qml_report(scope: Scope, name: str, result: CompletedProcess[str]) -> list[dict[str, Any]]:
    try:
        report = json.loads(result.stdout)
    except ValueError as error:
        msg = f"qmllint invalid report: {result.stdout}{result.stderr}"
        raise Failure(msg) from error
    files = report if isinstance(report, list) else report.get("files") if isinstance(report, dict) else None
    if (
        not isinstance(files, list)
        or not files
        or any(
            not isinstance(file, dict)
            or not isinstance(file.get("filename"), str)
            or not isinstance(file.get("success"), bool)
            or not isinstance(file.get("warnings"), list)
            for file in files
        )
    ):
        msg = f"qmllint invalid JSON report schema\n{result.stdout}{result.stderr}"
        raise Failure(msg)
    if not any(Path(file["filename"]).resolve() == (scope.root / name).resolve() for file in files):
        msg = f"qmllint did not report the requested file: {name}\n{result.stdout}{result.stderr}"
        raise Failure(msg)
    if any(not file["success"] and not file["warnings"] for file in files):
        msg = f"qmllint did not complete analysis: {name}\n{result.stdout}{result.stderr}"
        raise Failure(msg)
    messages = [message for file in files for message in file["warnings"]]
    if any(
        not isinstance(message, dict)
        or not isinstance(message.get("id"), str)
        or not isinstance(message.get("message"), str)
        for message in messages
    ):
        msg = f"qmllint invalid diagnostic schema\n{result.stdout}{result.stderr}"
        raise Failure(msg)
    return messages


def apply_qml_replacements(replacements: list[tuple[Path, int, int, str]]) -> None:
    grouped: dict[Path, list[tuple[int, int, str]]] = {}
    for path, offset, length, replacement in set(replacements):
        grouped.setdefault(path, []).append((offset, length, replacement))
    for path, edits in grouped.items():
        content = path.read_text().encode("utf-16-le")
        boundary = len(content) + 1
        for offset, length, replacement in sorted(edits, reverse=True):
            if offset + length > boundary:
                msg = f"overlapping qmllint replacements: {path}"
                raise Failure(msg)
            content = content[:offset] + replacement.encode("utf-16-le") + content[offset + length :]
            boundary = offset
        path.write_text(content.decode("utf-16-le"))


@dataclass
class QmlAnalysis:
    scope: Scope
    version: str
    fix: bool
    findings: list[Finding] = field(default_factory=list)
    replacements: list[tuple[Path, int, int, str]] = field(default_factory=list)

    def collect(self, name: str, message: dict[str, Any]) -> None:
        if message["id"] == "syntax":
            self.findings.append(
                failure("qmllint", f"analysis blocked at {name}:{message.get('line', 0)}: {message['message']}"),
            )
            return
        if qml_compiler_exception(message, self.version):
            return
        number = int(message.get("line", 0))
        if number <= 0:
            self.findings.append(failure("qmllint", message.get("message", str(message))))
            return
        if not self.scope.contains(name, number):
            return
        applicable = [
            qml_edits(self.scope, suggestion)
            for suggestion in message.get("suggestions", [])
            if suggestion.get("isAutoApplicable", False)
        ]
        if self.fix and applicable and all(applicable):
            self.replacements.extend(edit for group in applicable for edit in group)
        else:
            self.findings.append(
                Finding("qmllint", name, number, message.get("id", "diagnostic"), message.get("message", str(message))),
            )

    def consume(self, name: str, result: CompletedProcess[str]) -> None:
        messages = qml_report(self.scope, name, result)
        if result.returncode not in {0, 255}:
            self.findings.append(failure("qmllint", f"exit {result.returncode}: {result.stdout}{result.stderr}"))
        if result.returncode and not messages:
            self.findings.append(failure("qmllint", result.stdout + result.stderr))
        self.replacements.clear()
        for message in messages:
            self.collect(name, message)
        if self.replacements:
            apply_qml_replacements(self.replacements)


def qmllint(scope: Scope, tools: dict[str, str], *, fix: bool, build: Path | None = None) -> list[Finding]:
    categories = qml_categories(tools["qmllint"], scope.root)
    version = require([tools["qmllint"], "--version"], scope.root).strip()
    match = re.search(r"(?:^|\s)(\d+\.\d+\.\d+)$", version)
    if not match:
        msg = f"invalid qmllint version: {version}"
        raise Failure(msg)
    version = match[1]
    args = [tools["qmllint"], "--ignore-settings", "--max-warnings", "0", "--json", "-"]
    for folder in qml_imports(build or scope.root / "build.release"):
        args.extend(["-I", folder])
    for category in categories:
        args.extend([f"--{category}", "error"])
    analysis = QmlAnalysis(scope, version, fix)
    for name in scope.files(QML):
        result = run([*args, str(scope.root / name)], scope.root)
        start = len(analysis.findings)
        try:
            analysis.consume(name, result)
        except Failure:
            if EVIDENCE.get() is not None:
                command_log(result, scope.root)
            raise
        if EVIDENCE.get() is not None and any(item.rule == "failure" for item in analysis.findings[start:]):
            command_log(result, scope.root)
    return analysis.findings
