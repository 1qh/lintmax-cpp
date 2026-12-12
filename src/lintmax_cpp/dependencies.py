from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from .parallel import parallelism
from .process import Failure
from .process import compiler_require as require
from .scope import CPP, Scope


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


def affected(
    scope: Scope,
    entries: list[dict[str, Any]],
    tools: dict[str, str],
    folder: Path,
) -> tuple[list[dict[str, Any]], set[str]]:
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
    changed = {str(scope.root / name) for name in scope.files(CPP)}
    headers = {str(scope.root / name) for name in scope.files({".h", ".hh", ".hpp", ".hxx"})}
    selected = []
    covered: set[str] = set()
    inventory = []

    @cache
    def canonical(directory: str, path: str) -> str:
        return str((Path(directory) / path).resolve())

    for entry, unit in zip(entries, units, strict=True):
        commands = unit["commands"]
        if len(commands) != 1 or commands[0]["input-file"] != entry["file"]:
            msg = f"dependency report does not match compilation context: {entry['file']}"
            raise Failure(msg)
        dependencies = {canonical(entry["directory"], path) for path in commands[0]["file-deps"]}
        dependencies.add(entry["file"])
        matched = dependencies & changed
        if matched:
            selected.append(entry)
            covered.update(matched)
            inventory.append({
                "context": len(selected) - 1,
                "file": entry["file"],
                "judged": sorted(matched),
                "language": command_language(commands[0]),
            })
    (folder / "dependency-coverage.json").write_text(json.dumps(inventory, indent=2) + "\n")
    statistics = canonical.cache_info()
    (folder / "dependency-paths.json").write_text(
        json.dumps(
            {"hits": statistics.hits, "requests": statistics.hits + statistics.misses, "unique": statistics.misses},
            indent=2,
        )
        + "\n",
    )
    missing = headers - covered
    if missing:
        raise Failure("changed headers absent from every CMake compile context: " + ", ".join(sorted(missing)))
    missing = changed - covered
    if missing:
        raise Failure("changed sources absent from dependency coverage: " + ", ".join(sorted(missing)))
    return selected, covered


def scanner_entries(entries: list[dict[str, Any]], tools: dict[str, str]) -> list[dict[str, Any]]:
    scans = []
    for entry in entries:
        driver = "clang" if Path(entry["file"]).suffix in {".c", ".m"} else "clang++"
        scans.append({
            **entry,
            "arguments": [tools[driver], *[arg for arg in entry["arguments"][1:] if not arg.startswith("-W")]],
        })
    return scans
