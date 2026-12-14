from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any

from .process import Failure, compiler_run


def syntax_arguments(entry: dict[str, Any]) -> list[str]:
    arguments = entry.get("lintmax-iwyu-arguments", entry["arguments"])
    result = [arguments[0]]
    skip = False
    for index, argument in enumerate(arguments[1:], 1):
        if argument == "--":
            result.extend(arguments[index:])
            break
        if skip:
            skip = False
        elif argument in {"-o", "-MF", "-MT", "-MQ"}:
            skip = True
        elif argument not in {"-c", "-MD", "-MMD"}:
            result.append(argument)
    return [result[0], "-fsyntax-only", *result[1:]]


def removal_overlay(root: Path, plan: dict[Path, tuple[set[int], list[str]]]) -> Path:
    roots = []
    for index, (path, (numbers, additions)) in enumerate(plan.items()):
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        for number in numbers:
            lines[number - 1] = "\n"
        replacement = root / f"{index}-{path.name}"
        replacement.write_text("".join(text + "\n" for text in additions) + "".join(lines), encoding="utf-8")
        roots.append({"type": "file", "name": str(path), "external-contents": str(replacement)})
    overlay = root / "overlay.json"
    overlay.write_text(json.dumps({"version": 0, "roots": roots, "use-external-names": False}))
    return overlay


def removal_required(
    entry: dict[str, Any],
    path: Path,
    line: int,
    additions: list[str] | None = None,
    *,
    accepted: dict[Path, tuple[set[int], list[str]]] | None = None,
) -> bool:
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    if not 0 < line <= len(lines):
        msg = f"include removal outside source: {path}:{line}"
        raise Failure(msg)
    if not re.match(r"^\s*#\s*include\b", lines[line - 1]):
        return False
    plan = dict(accepted or {})
    prior = plan.get(path, (set(), []))
    plan[path] = (prior[0] | {line}, additions or prior[1])
    arguments = syntax_arguments(entry)
    directory = Path(entry["directory"])
    with tempfile.TemporaryDirectory(prefix="include-proof-") as temporary:
        overlay = removal_overlay(Path(temporary), plan)
        result = compiler_run([arguments[0], "-ivfsoverlay", str(overlay), *arguments[1:]], directory)
        if result.returncode == 0:
            if accepted is not None:
                accepted.update(plan)
            return False
        if result.returncode < 0 or not re.search(r"(?:fatal )?error:", result.stderr):
            msg = f"include removal proof failed: {path}:{line}: {result.stdout}{result.stderr}"
            raise Failure(msg)
        original = compiler_run(arguments, directory)
        if original.returncode:
            msg = f"include removal baseline failed: {path}:{line}: {original.stdout}{original.stderr}"
            raise Failure(msg)
    return True
