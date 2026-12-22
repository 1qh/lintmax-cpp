from __future__ import annotations

import ast
import hashlib
import json
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Generator, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict, Unpack

import yaml
from yaml.cyaml import CSafeLoader

from .cache import (
    context_directory,
    context_identity,
    executable_digest,
    input_digest,
    read_result,
    validate_inputs,
    write_result,
)
from .dependencies import clang_arguments, compiler_dependencies, needs_native_command
from .parallel import ordered_map, parallelism
from .process import Failure, evidence_directory
from .process import compiler_require as require
from .read_mode import parser_identity, read_arguments
from .scope import CPP
from .trace_tool import preprocessing_trace

if TYPE_CHECKING:
    from .scope import Scope

SIGNATURE_FIELDS = 2


def expanded_arguments(original: list[str], directory: Path) -> list[str]:
    arguments = read_arguments(original, directory, relaxed=True)
    return [arguments[0], "-E", "-dD", *arguments[1:]]


MARKER_PATH_LIMIT = 65536


@lru_cache(maxsize=MARKER_PATH_LIMIT)
def canonical(directory: Path, filename: str) -> str:
    return str((directory / filename).resolve())


def configurations(output: str, directory: Path, files: set[str]) -> dict[str, tuple[str, set[int]]]:
    records: dict[str, list[object]] = {name: [] for name in files}
    active: dict[str, set[int]] = {name: set() for name in files}
    path = ""
    number = 0
    for line in output.splitlines():
        marker = re.fullmatch(r'#\s+(\d+)\s+("(?:[^"\\]|\\.)*")(.*)', line)
        if marker:
            filename = ast.literal_eval(marker[2])
            path = canonical(directory, filename) if not filename.startswith("<") else ""
            number = int(marker[1])
            continue
        if path in files and line.strip():
            records[path].append((number, line))
            active[path].add(number)
        number += 1
    return {
        name: (hashlib.sha256(json.dumps(records[name], sort_keys=True).encode()).hexdigest(), active[name])
        for name in sorted(files)
    }


def trace_location(value: object, directory: Path) -> tuple[str, int] | None:
    if not isinstance(value, str):
        msg = "invalid preprocessing trace location"
        raise Failure(msg)
    if value == "(nonfile)":
        return None
    match = re.fullmatch(r"(.*):(\d+):(\d+)", value)
    if match is None:
        msg = f"unattributable preprocessing trace location: {value}"
        raise Failure(msg)
    if match[1].startswith("<"):
        return None
    if int(match[2]) < 1:
        msg = f"invalid preprocessing trace source line: {value}"
        raise Failure(msg)
    return canonical(directory, match[1]), int(match[2])


def trace_range(value: object, directory: Path, label: str) -> tuple[tuple[str, int], tuple[str, int]] | None:
    if not isinstance(value, list) or len(value) != SIGNATURE_FIELDS:
        msg = f"invalid preprocessing {label} range"
        raise Failure(msg)
    begin = trace_location(value[0], directory)
    if begin is None:
        return None
    finish = trace_location(value[1], directory)
    if finish is None or finish[0] != begin[0] or finish[1] < begin[1]:
        msg = f"invalid preprocessing {label} endpoints"
        raise Failure(msg)
    return begin, finish


@dataclass
class TraceScope:
    directory: Path
    files: set[str]
    mainfile: str
    records: dict[str, list[dict[str, Any]]] = field(init=False)
    entered: set[str] = field(default_factory=set, init=False)
    skipped: dict[str, set[int]] = field(init=False)
    kinds: dict[str, set[str]] = field(init=False)

    def __post_init__(self) -> None:
        self.records = {name: [] for name in self.files}
        self.skipped = {name: set() for name in self.files}
        self.kinds = {name: set() for name in self.files}

    def skip(self, event: dict[str, Any], name: str) -> None:
        pair = trace_range(event.get("Range"), self.directory, "trace skipped")
        if pair is None or pair[0][0] != name:
            msg = "invalid preprocessing trace skipped endpoints"
            raise Failure(msg)
        begin, finish = pair
        self.skipped[name].update(range(begin[1] + 1, finish[1]))

    def signature(self, name: str) -> tuple[str, set[int]]:
        active: set[int] = (
            set(range(1, len(Path(name).read_bytes().splitlines()) + 1)) - self.skipped[name]
            if name in self.entered
            else set()
        )
        state = {
            "events": self.records[name],
            "entered": name in self.entered,
            "active": sorted(active),
            "kinds": sorted(self.kinds[name]),
        }
        return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest(), active

    def signatures(self) -> dict[str, tuple[str, set[int]]]:
        return {name: self.signature(name) for name in sorted(self.files)}


@dataclass
class TraceCursor:
    macro_anchor: tuple[str, int] | None = None
    macro_end: int | None = None
    current_source: str | None = None
    seen_main: bool = False
    finished: bool = False

    def contains(self, begin: tuple[str, int], finish: tuple[str, int]) -> bool:
        return (
            self.macro_anchor is not None
            and self.macro_end is not None
            and self.macro_anchor[0] == begin[0]
            and self.macro_anchor[1] <= begin[1] <= finish[1] <= self.macro_end
        )


class TraceState:
    def __init__(self, directory: Path, files: set[str], mainfile: str) -> None:
        self.scope = TraceScope(directory, files, mainfile)
        self.cursor = TraceCursor()

    def expand(self, event: dict[str, Any]) -> None:
        pair = trace_range(event.get("Range"), self.scope.directory, "macro expansion")
        if pair is None:
            return
        begin, finish = pair
        contained = self.cursor.contains(begin, finish)
        if not contained:
            self.cursor.macro_anchor = begin
            self.cursor.macro_end = finish[1]

    def location(self, event: dict[str, Any]) -> object:
        callback = event["Callback"]
        location = event.get("Loc", event.get("HashLoc", event.get("ImportLoc")))
        if callback == "FileChanged" and event.get("Reason") in {"EnterFile", "ExitFile"}:
            self.cursor.macro_anchor = None
            self.cursor.macro_end = None
        source_range = event.get("Range")
        if location is None and isinstance(source_range, list) and len(source_range) == SIGNATURE_FIELDS:
            location = source_range[0]
        return location

    def attribute(self, event: dict[str, Any], location: object) -> tuple[str, int] | None:
        resolved = trace_location(location, self.scope.directory)
        if event["Callback"] == "FileChanged" and event.get("Reason") in {"EnterFile", "ExitFile"}:
            self.cursor.current_source = None if resolved is None else resolved[0]
        if location == "(nonfile)" and self.cursor.macro_anchor is not None:
            resolved = self.cursor.macro_anchor
        if (
            event["Callback"] == "PragmaDirective"
            and location == "(nonfile)"
            and resolved is None
            and self.cursor.current_source is not None
        ):
            msg = "unattributable preprocessing pragma expansion"
            raise Failure(msg)
        return resolved

    def collect(self, event: dict[str, Any]) -> None:
        location = self.location(event)
        resolved = self.attribute(event, location)
        entering = event["Callback"] == "FileChanged" and event.get("Reason") == "EnterFile"
        if resolved is not None and entering and resolved[0] == self.scope.mainfile:
            self.cursor.seen_main = True
        if resolved is None or resolved[0] not in self.scope.files:
            return
        name, _ = resolved
        if event["Callback"] == "FileChanged":
            kind = event.get("FileType")
            if not isinstance(kind, str):
                msg = "invalid preprocessing source kind"
                raise Failure(msg)
            self.scope.kinds[name].add(kind)
            if entering:
                self.scope.entered.add(name)
            if event.get("Reason") != "SystemHeaderPragma":
                return
        record = {key: value for key, value in event.items() if key != "PrevFID"}
        if location == "(nonfile)":
            record["ExpansionLoc"] = resolved
        self.scope.records[name].append(record)
        if event["Callback"] == "SourceRangeSkipped":
            self.scope.skip(event, name)

    def consume(self, event: object) -> None:
        if not isinstance(event, dict) or not isinstance(event.get("Callback"), str):
            msg = "invalid preprocessing trace callback"
            raise Failure(msg)
        if event["Callback"] == "EndOfMainFile":
            self.cursor.finished = True
        elif event["Callback"] == "FileSkipped":
            return
        elif event["Callback"] == "MacroExpands":
            self.expand(event)
        else:
            self.collect(event)

    def signatures(self) -> dict[str, tuple[str, set[int]]]:
        if not self.cursor.seen_main or not self.cursor.finished:
            msg = "incomplete preprocessing trace: main source or end callback missing"
            raise Failure(msg)
        return self.scope.signatures()


def trace_configurations(data: object, directory: Path, files: set[str], mainfile: str) -> dict[str, tuple[str, set[int]]]:
    if not isinstance(data, Iterable) or isinstance(data, (str, bytes, dict)):
        msg = "invalid preprocessing trace: expected callback sequence"
        raise Failure(msg)
    state = TraceState(directory, files, mainfile)
    for event in data:
        state.consume(event)
    return state.signatures()


def parser_signatures(
    trace: Path,
    entry: dict[str, Any],
    files: set[str],
    workspace: Path,
) -> dict[str, tuple[str, set[int]]]:
    request = workspace / "parser-request.json"
    output = workspace / "signatures.json"
    request.write_text(
        json.dumps({
            "trace": str(trace),
            "directory": entry["directory"],
            "mainfile": entry["file"],
            "files": sorted(files),
            "output": str(output),
        }),
        encoding="utf-8",
    )
    require(
        [sys.executable, "-m", "lintmax_cpp.trace_worker", str(request)],
        Path(__file__).resolve().parents[1],
    )
    try:
        result = json.loads(output.read_text(encoding="utf-8"))
    except ValueError as error:
        msg = f"invalid preprocessing parser result: {error}"
        raise Failure(msg) from error
    if not isinstance(result, dict):
        msg = "invalid preprocessing parser result structure"
        raise Failure(msg)
    return restored_signatures(result, files)


def scan_configurations(
    command: list[str],
    entry: dict[str, Any],
    files: set[str],
    folder: Path,
    trace_tool: str,
) -> dict[str, tuple[str, set[int]]]:
    directory = Path(entry["directory"])
    with tempfile.NamedTemporaryFile(dir=folder, suffix=".ii") as expanded:
        require([command[0], "-o", expanded.name, *command[1:]], directory)
        output = Path(expanded.name).read_bytes().decode("utf-8", errors="surrogateescape")
    expanded_signatures = configurations(output, directory, files)
    with tempfile.TemporaryDirectory(dir=folder) as temporary:
        workspace = Path(temporary)
        database = workspace / "compile_commands.json"
        database.write_text(
            json.dumps([
                {
                    "directory": str(directory),
                    "file": entry["file"],
                    "arguments": [command[0], *command[3:]],
                },
            ]),
        )
        trace = workspace / "events.yaml"
        try:
            require(
                [
                    trace_tool,
                    "-p",
                    str(workspace),
                    "--callbacks=*,-Macro*",
                    f"--output={trace}",
                    entry["file"],
                ],
                directory,
            )
            traced = parser_signatures(trace, entry, files, workspace)
        except (Failure, OSError, yaml.YAMLError) as error:
            retained = Path(tempfile.mkdtemp(dir=evidence_directory(folder), prefix="pp-trace-failure-"))
            shutil.copyfile(database, retained / database.name)
            if trace.is_file():
                shutil.copyfile(trace, retained / trace.name)
            msg = f"preprocessing trace failed; reproduction {retained}: {error}"
            raise Failure(msg) from error
    return {
        name: (
            hashlib.sha256(json.dumps((expanded_signatures[name][0], traced[name][0])).encode()).hexdigest(),
            expanded_signatures[name][1] | traced[name][1],
        )
        for name in sorted(files)
    }


def trace_record(lines: list[str]) -> dict[str, Any]:
    try:
        data = yaml.load("".join(lines), Loader=CSafeLoader)
    except yaml.YAMLError as error:
        msg = f"invalid preprocessing trace record: {error}"
        raise Failure(msg) from error
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        msg = "invalid preprocessing trace record structure"
        raise Failure(msg)
    return data[0]


def trace_data(path: Path) -> Generator[dict[str, Any], None, None]:
    record: list[str] = []
    callback = ""
    with path.open(encoding="utf-8") as source:
        for line in source:
            if line.startswith("- Callback:"):
                if record:
                    yield trace_record(record)
                callback = line.split(":", 1)[1].strip()
                record = [line]
            elif not record:
                if line.strip() not in {"", "---", "..."}:
                    msg = "invalid preprocessing trace record framing"
                    raise Failure(msg)
            elif callback != "MacroExpands" or line.startswith("  Range:"):
                record.append(line)
    if record:
        yield trace_record(record)


def greedy_cover(
    entries: list[dict[str, Any]],
    obligations: list[set[tuple[str, str]]],
    sources: set[str],
    costs: list[int],
) -> set[int]:
    paths = [Path(entry["file"]).resolve() for entry in entries]
    source_paths = {Path(name).resolve() for name in sources}
    stems = {name: Path(name).resolve().with_suffix("") for name in {name for group in obligations for name, _ in group}}
    commands = [
        json.dumps({key: value for key, value in entry.items() if not key.startswith("lintmax-")}, sort_keys=True)
        for entry in entries
    ]
    selected = {index for index, path in enumerate(paths) if path in source_paths}
    remaining = set().union(*obligations) - set().union(*(obligations[index] for index in selected))
    while remaining:
        candidates = [index for index, covered in enumerate(obligations) if covered & remaining]

        def rank(index: int) -> tuple[int, int, int, str, str]:
            matching = obligations[index] & remaining
            associated = any(stems[name] == paths[index].with_suffix("") for name, _ in matching)
            return (
                -int(associated),
                costs[index],
                -len(matching),
                str(paths[index]),
                commands[index],
            )

        chosen = min(candidates, key=rank)
        selected.add(chosen)
        remaining.difference_update(obligations[chosen])
    return selected


def restored_signatures(saved: dict[str, Any], files: set[str]) -> dict[str, tuple[str, set[int]]]:
    valid = set(saved) == files and all(
        isinstance(value, (list, tuple))
        and len(value) == SIGNATURE_FIELDS
        and isinstance(value[0], str)
        and re.fullmatch(r"[0-9a-f]{64}", value[0]) is not None
        and isinstance(value[1], list)
        and all(type(line) is int and line > 0 for line in value[1])
        for value in saved.values()
    )
    if not valid:
        msg = "invalid context cover cache: missing or malformed file configuration"
        raise Failure(msg)
    return {name: (str(value[0]), {int(line) for line in value[1]}) for name, value in saved.items()}


class CoverOptions(TypedDict, total=False):
    applicable: set[int]
    report_name: str
    original_diagnostics: bool


def context_row(row: dict[str, Any], *, original: bool) -> dict[str, Any]:
    if original and "tool-judged" in row:
        return {**row, "judged": row["tool-judged"]["IWYU"], "dependencies": row["tool-dependencies"]["IWYU"]}
    return row


def context_costs(rows: list[dict[str, Any]], *, original: bool) -> list[int]:
    return [
        len(row["tool-dependencies"]["IWYU"]) if original and "tool-dependencies" in row else len(row["dependencies"])
        for row in rows
    ]


def covering_indices(
    scope: Scope,
    entries: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    tools: dict[str, str],
    folder: Path,
    **options: Unpack[CoverOptions],
) -> set[int]:
    canonical.cache_clear()
    eligible = options.get("applicable", set(range(len(entries))))
    if scope.base is None:
        return eligible
    tools = {**tools, "pp-trace": preprocessing_trace(tools, folder)}
    obligations: list[set[tuple[str, str]]] = []
    active: dict[str, set[int]] = {}
    sources = {str(scope.root / name) for name in scope.files({".c", ".cc", ".cpp", ".cxx", ".m", ".mm"})}

    @lru_cache(maxsize=MARKER_PATH_LIMIT)
    def fingerprint(path: str) -> tuple[str, bool]:
        return input_digest(Path(path))

    def scan(index: int) -> dict[str, tuple[str, set[int]]]:
        entry: dict[str, Any] = entries[index]
        row = context_row(rows[index], original=options.get("original_diagnostics") is True)
        driver = "clang" if Path(entry["file"]).suffix in {".c", ".m"} else "clang++"
        original = (
            entry.get("lintmax-iwyu-arguments", entry["arguments"])
            if options.get("original_diagnostics") is True
            else entry["arguments"]
        )
        command = expanded_arguments(clang_arguments(entry, tools[driver], original), Path(entry["directory"]))
        if options.get("original_diagnostics") is True and "lintmax-cache" in entry:
            resolved: dict[str, Any] | None = {} if needs_native_command(command) else None
            dependencies = compiler_dependencies(entry, command, resolved=resolved)
            inputs = {name: fingerprint(name) for name in dependencies}
            entries[index]["lintmax-iwyu-dependency-scan"] = {
                "command": [command[0], "-M", "-MT", "lintmax", "-MF", "-", *command[3:]],
                "directory": entry["directory"],
                "compiler": executable_digest(command[0], Path(entry["directory"])),
                "fingerprints": inputs,
            }
            digests = {name: value[0] for name, value in inputs.items()}
            metadata = entry["lintmax-cache"]
            volatile = any(value[1] for value in inputs.values()) or any(
                token in str((command, resolved)) for token in ("__DATE__", "__TIME__", "__TIMESTAMP__")
            )
            own_identity = {
                "file": entry["file"],
                "directory": entry["directory"],
                "command": command,
                "volatile": time.time_ns() if volatile else None,
            }
            if resolved is not None:
                own_identity["resolved-command"] = resolved
            entry = {
                **entry,
                "lintmax-cache": {
                    **metadata,
                    "identity": context_identity(
                        own_identity,
                        digests,
                    ),
                    "digests": digests,
                },
            }
        cached = context_directory(
            entry,
            "cover",
            tools[driver],
            {
                "command": command,
                "trace": tools["pp-trace"],
                "trace_binary": executable_digest(tools["pp-trace"], Path(entry["directory"])),
                "read_mode_binary": parser_identity(),
                "files": sorted(row["judged"]),
            },
        )
        restored = read_result(cached)
        if restored is not None:
            signatures = restored_signatures(restored, set(row["judged"]))
        else:
            signatures = scan_configurations(command, entry, set(row["judged"]), folder, tools["pp-trace"])
            validate_inputs(entry)
            write_result(cached, {name: (value[0], sorted(value[1])) for name, value in signatures.items()})
        (folder / f"context-signatures-{index}.json").write_text(
            json.dumps({name: (value[0], sorted(value[1])) for name, value in signatures.items()}),
        )
        return signatures

    scanned = dict(
        zip(
            sorted(eligible),
            ordered_map(
                scan,
                sorted(eligible),
                lambda width: ThreadPoolExecutor(max_workers=width),
                lambda: parallelism().contexts,
            ),
            strict=True,
        ),
    )
    for index in range(len(entries)):
        signatures = scanned.get(index, {})
        obligations.append({(name, signature) for name, (signature, _) in signatures.items()})
        for name, (_, lines) in signatures.items():
            active.setdefault(name, set()).update(lines)
    costs = context_costs(rows, original=options.get("original_diagnostics") is True)
    selected = greedy_cover(entries, obligations, sources, costs) & eligible
    coverage = []
    for name in sorted(str(scope.root / file) for file in scope.files(CPP)):
        relative = Path(name).relative_to(scope.root).as_posix()
        spans = scope.lines[relative]
        changed = (
            set(range(1, len(Path(name).read_bytes().splitlines()) + 1))
            if spans is None
            else {line for start, end in spans for line in range(start, end + 1)}
        )
        coverage.append({
            "file": relative,
            "changed_lines": len(changed),
            "active_lines": sorted(changed & active.get(name, set())),
            "configurations": len({
                signature for obligation in obligations for file, signature in obligation if file == name
            }),
            "covered_lines": sorted(
                changed & set().union(*(scanned[index].get(name, ("", set()))[1] for index in selected)),
            ),
            "uncompiled_lines": sorted(changed - active.get(name, set())),
        })
    (folder / options.get("report_name", "context-cover.json")).write_text(
        json.dumps(
            {
                "before": len(eligible),
                "after": len(selected),
                "selected": sorted(selected),
                "coverage": coverage,
            },
            indent=2,
        )
        + "\n",
    )
    return selected
