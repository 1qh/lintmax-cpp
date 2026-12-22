from __future__ import annotations

import gzip
import json
import re
import shlex
import tempfile
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .cache import executable_digest, executable_path
from .native_kind import native_command_kind
from .parallel import ordered_map, parallelism
from .process import WORK, Failure, evidence_directory
from .process import compiler_require as require
from .process import compiler_run as run
from .read_mode import option_parser, read_arguments
from .scope import CPP, Scope

if TYPE_CHECKING:
    from collections.abc import Callable


def prepare_contexts[Item, Result](items: list[Item], action: Callable[[Item], Result]) -> list[Result]:
    if not items:
        return []
    first = action(items[0])
    return [
        first,
        *ordered_map(
            action,
            items[1:],
            lambda width: ThreadPoolExecutor(max_workers=width),
            lambda: parallelism().scanner,
        ),
    ]


def needs_native_command(arguments: list[str]) -> bool:
    return "--no-default-config" not in arguments or any(argument.startswith(("@", "--config")) for argument in arguments)


def validated_native_command(records: list[Any], entry: dict[str, Any]) -> dict[str, Any]:
    if len(records) != 1:
        msg = "expected one native compilation command"
        raise ValueError(msg)
    record = records[0]
    if (
        not isinstance(record, dict)
        or not isinstance(record.get("arguments"), list)
        or not record["arguments"]
        or not all(isinstance(argument, str) for argument in record["arguments"])
    ):
        msg = "native command arguments absent or malformed"
        raise ValueError(msg)
    if (Path(record["directory"]) / record["file"]).resolve() != Path(entry["file"]).resolve():
        msg = "native command source differs from context"
        raise ValueError(msg)
    return record


def native_command_record(path: Path, entry: dict[str, Any]) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
        records = json.loads("[" + text.rstrip().removesuffix(",") + "]")
        record = validated_native_command(records, entry)
    except (OSError, ValueError, KeyError, TypeError) as error:
        msg = f"invalid native compilation command: {error}"
        raise Failure(msg) from error
    return record


def dependency_arguments(arguments: list[str], directory: Path) -> list[str]:
    original = read_arguments([arguments[0], *arguments[3:]], directory)
    return [original[0], "-M", "-MT", "lintmax", "-MF", "-", *original[1:]]


def native_dependency_output(
    entry: dict[str, Any],
    arguments: list[str],
    resolved: dict[str, Any] | None,
    details: dict[str, Any] | None = None,
) -> str:
    directory = Path(entry["directory"])
    command = dependency_arguments(arguments, directory)
    if details is not None:
        details["dependency-command"] = command
    if resolved is None:
        return require(command, directory)
    executable = str(executable_path(arguments[0], directory))
    kind = native_command_kind(executable, executable_digest(arguments[0], directory))
    if kind == "gcc":
        result = run([arguments[0], "-###", *arguments[1:]], directory)
        report = result.stdout + result.stderr
        if result.returncode or re.search(r"\bcc1(?:plus)?\b", report) is None:
            msg = f"GCC command resolution failed: {report}"
            raise Failure(msg)
        resolved.update({"kind": "gcc", "driver-report": report})
        return require(command, directory)
    with tempfile.TemporaryDirectory(prefix="compiler-command-", dir=WORK) as temporary:
        path = Path(temporary) / "command.json"
        command = [*command[:6], "-MJ", str(path), *command[6:]]
        if details is not None:
            details["dependency-command"] = command
        output = require(command, directory)
        record = native_command_record(path, entry)
        resolved.update({"kind": "clang", "command": record})
        return output


def compiler_dependencies(
    entry: dict[str, Any],
    arguments: list[str],
    *,
    resolved: dict[str, Any] | None = None,
    details: dict[str, Any] | None = None,
) -> list[str]:
    output = native_dependency_output(entry, arguments, resolved, details)
    if not output.startswith("lintmax:"):
        msg = f"invalid compiler dependency report: {entry['file']}"
        raise Failure(msg)
    text = output[len("lintmax:") :].replace("\\\n", "").replace("$$", "$")
    text = re.sub(r"\\(?=[^\s#$\\])", r"\\\\", text)
    lexer = shlex.shlex(text, posix=True)
    vars(lexer).update(whitespace_split=True, commenters="", quotes="")
    paths = {str((Path(entry["directory"]) / path).resolve()) for path in lexer}
    for argument in [entry["file"], *entry["arguments"]]:
        if "\\" not in argument:
            continue
        original = (Path(entry["directory"]) / argument).resolve()
        normalized = str(original).replace("\\", "/")
        if original.is_file() and normalized in paths:
            paths.add(str(original))
            if not Path(normalized).is_file():
                paths.discard(normalized)
    if str(Path(entry["file"]).resolve()) not in paths:
        msg = f"compiler dependency report omitted source: {entry['file']}"
        raise Failure(msg)
    return sorted(paths)


def command_language(command: dict[str, Any]) -> str:
    arguments = command["command-line"]
    if not isinstance(arguments, list) or any(not isinstance(argument, str) for argument in arguments):
        msg = "invalid compiler language report"
        raise Failure(msg)
    languages = [arguments[index + 1] for index, argument in enumerate(arguments[:-1]) if argument == "-x"]
    known = {
        "c",
        "c++",
        "c-header",
        "c++-header",
        "objective-c",
        "objective-c++",
        "objective-c-header",
        "objective-c++-header",
    }
    if len(languages) != 1 or languages[0] not in known:
        msg = f"unproven compiler language: {languages}"
        raise Failure(msg)
    return str(languages[0])


def native_dependency_record(
    entry: dict[str, Any],
    commands: dict[str, list[str]],
    path: Path,
) -> list[str]:
    records: dict[str, Any] = {}
    failures = []
    for tool, arguments in commands.items():
        record: dict[str, Any] = {
            "arguments": arguments,
        }
        try:
            record["dependencies"] = compiler_dependencies(entry, arguments, details=record)
        except Failure as error:
            path = evidence_directory(path.parent) / path.name
            record["error"] = str(error)
            failures.append(f"{tool}: {error}; compilation context {entry['file']}; reproduction {path}")
        records[tool] = record
    with gzip.open(path, "wt", encoding="utf-8") as output:
        json.dump({"file": entry["file"], "directory": entry["directory"], "tools": records}, output)
    return failures


def native_inventories(
    entries: list[dict[str, Any]],
    own_commands: dict[str, list[list[str]]],
    folder: Path,
) -> list[Path]:
    directory = folder / "native-dependencies"
    directory.mkdir(exist_ok=True)
    option_parser()

    def own_dependencies(index: int) -> tuple[Path, list[str]]:
        path = directory / f"{index}.json.gz"
        commands = {tool: arguments[index] for tool, arguments in own_commands.items()}
        return path, native_dependency_record(entries[index], commands, path)

    results = prepare_contexts(list(range(len(entries))), own_dependencies)
    failures = [failure for _, errors in results for failure in errors]
    if failures:
        msg = "native dependency scans failed:\n" + "\n".join(dict.fromkeys(failures))
        raise Failure(msg)
    return [path for path, _ in results]


def native_inventory(path: Path) -> dict[str, Any]:
    with gzip.open(path, "rt", encoding="utf-8") as source:
        record = json.load(source)
    if not isinstance(record, dict):
        msg = f"invalid native dependency evidence: {path}"
        raise Failure(msg)
    return record


def dependency_row(
    entry: dict[str, Any],
    command: dict[str, Any],
    dependencies: set[str],
    changed: set[str],
    path: Path,
) -> dict[str, Any]:
    records = native_inventory(path)["tools"]
    return {
        "file": entry["file"],
        "judged": sorted(dependencies & changed),
        "language": command_language(command),
        "dependencies": sorted(dependencies),
        "command": command["command-line"],
        "tool-dependencies": {tool: record["dependencies"] for tool, record in records.items()},
        "tool-judged": {tool: sorted(set(record["dependencies"]) & changed) for tool, record in records.items()},
        "tool-commands": {tool: record["arguments"] for tool, record in records.items()},
    }


def affected(
    scope: Scope,
    entries: list[dict[str, Any]],
    tools: dict[str, str],
    folder: Path,
    own_commands: dict[str, list[list[str]]],
) -> tuple[list[dict[str, Any]], set[str]]:
    if any(len(commands) != len(entries) for commands in own_commands.values()):
        msg = "native dependency commands do not match compilation contexts"
        raise Failure(msg)
    commands = folder / "dependency-commands.json"
    commands.write_text(json.dumps(scanner_entries(entries, tools)))
    output = require(
        [
            tools["clang-scan-deps"],
            f"-compilation-database={commands}",
            "-format=experimental-full",
            "-j",
            str(parallelism().scanner),
        ],
        scope.root,
        timeout=1200,
    )
    (folder / "dependency-report.json").write_text(output)
    report = json.loads(output)
    units = report["translation-units"]
    if len(units) != len(entries):
        msg = f"dependency coverage: {len(units)} reports for {len(entries)} compile contexts"
        raise Failure(msg)
    for entry, unit in zip(entries, units, strict=True):
        commands = unit["commands"]
        if len(commands) != 1 or commands[0]["input-file"] != entry["file"]:
            msg = f"dependency report does not match compilation context: {entry['file']}"
            raise Failure(msg)
    changed = {str(scope.root / name) for name in scope.files(CPP)}
    selected = []
    covered: set[str] = set()
    inventory = []

    own = native_inventories(entries, own_commands, folder)

    @cache
    def canonical(directory: str, path: str) -> str:
        return str((Path(directory) / path).resolve())

    for entry, unit, path in zip(entries, units, own, strict=True):
        commands = unit["commands"]
        dependencies = {canonical(entry["directory"], path) for path in commands[0]["file-deps"]}
        dependencies.add(entry["file"])
        row = dependency_row(entry, commands[0], dependencies, changed, path)
        if row["judged"] or any(row["tool-judged"].values()):
            selected.append(entry)
            covered.update(row["judged"])
            covered.update(name for paths in row["tool-judged"].values() for name in paths)
            inventory.append({**row, "context": len(selected) - 1})
    (folder / "dependency-coverage.json").write_text(json.dumps(inventory, indent=2) + "\n")
    statistics = canonical.cache_info()
    (folder / "dependency-paths.json").write_text(
        json.dumps(
            {"hits": statistics.hits, "requests": statistics.hits + statistics.misses, "unique": statistics.misses},
            indent=2,
        )
        + "\n",
    )
    missing = {str(scope.root / name) for name in scope.files({".h", ".hh", ".hpp", ".hxx"})} - covered
    if missing:
        raise Failure("changed headers absent from every CMake compile context: " + ", ".join(sorted(missing)))
    missing = changed - covered
    if missing:
        raise Failure("changed sources absent from dependency coverage: " + ", ".join(sorted(missing)))
    return selected, covered


def clang_arguments(entry: dict[str, Any], compiler: str, original: list[str]) -> list[str]:
    driver = executable_path(original[0], Path(entry["directory"]))
    return [compiler, "-ccc-install-dir", str(driver.parent), *original[1:]]


def scanner_entries(entries: list[dict[str, Any]], tools: dict[str, str]) -> list[dict[str, Any]]:
    def scan(entry: dict[str, Any]) -> dict[str, Any]:
        driver = "clang" if Path(entry["file"]).suffix in {".c", ".m"} else "clang++"
        original = read_arguments(entry["arguments"], Path(entry["directory"]))
        return {
            **{key: value for key, value in entry.items() if not key.startswith("lintmax-")},
            "arguments": clang_arguments(
                entry,
                tools[driver],
                [original[0], "-fsyntax-only", *original[1:]],
            ),
        }

    return prepare_contexts(entries, scan)
