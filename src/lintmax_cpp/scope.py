from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .process import Failure, require

CPP = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".m", ".mm"}
QML = {".qml", ".js", ".mjs"}


@dataclass
class Scope:
    root: Path
    lines: dict[str, list[tuple[int, int]] | None]
    base: str | None

    def __post_init__(self) -> None:
        self.root = self.root.resolve()

    def contains(self, path: str | Path, line: int) -> bool:
        if isinstance(path, str) and path in self.lines:
            spans = self.lines[path]
            return spans is None or any(start <= line <= end for start, end in spans)
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        try:
            name = candidate.resolve().relative_to(self.root).as_posix()
        except ValueError:
            return False
        if name not in self.lines:
            return False
        spans = self.lines[name]
        return spans is None or any(start <= line <= end for start, end in spans)

    def files(self, suffixes: set[str], *, include_deletions: bool = False) -> list[str]:
        return sorted(name for name, spans in self.lines.items() if Path(name).suffix.lower() in suffixes and (include_deletions or spans is None or spans))


def discover(root: Path, base: str | None, head: str | None) -> Scope:
    actual = Path(require(["git", "rev-parse", "--show-toplevel"], root).strip()).resolve()
    if actual != root:
        raise Failure(f"path must name repository root: {actual}")
    unmerged = require(["git", "diff", "--name-only", "--diff-filter=U", "-z"], root).split("\0")
    conflicts = [name for name in unmerged if name]
    if conflicts:
        raise Failure(f"unmerged paths prevent analysis: {', '.join(conflicts)}")
    if head:
        branch = require(["git", "branch", "--show-current"], root).strip()
        if branch != head:
            raise Failure(f"expected branch {head}; found {branch}")
    if not base:
        names = require(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], root).split("\0")
        return Scope(root, {name: None for name in names if name and (root / name).is_file()}, None)
    ancestor = require(["git", "merge-base", base, head or "HEAD"], root).strip()
    names = require(["git", "diff", "--name-only", "--diff-filter=ACMRT", "-z", ancestor], root).split("\0")
    changes: dict[str, list[tuple[int, int]] | None] = {}
    for name in names:
        if not name or not (root / name).is_file():
            continue
        old = run_exists(root, ancestor, name)
        if not old:
            changes[name] = None
            continue
        patch = require(["git", "diff", "--no-ext-diff", "--no-textconv", "--unified=0", ancestor, "--", name], root)
        spans = []
        for match in re.finditer(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", patch, re.MULTILINE):
            start = int(match[1])
            size = int(match[2]) if match[2] is not None else 1
            if size:
                spans.append((start, start + size - 1))
        changes[name] = spans
    return Scope(root, changes, ancestor)


def run_exists(root: Path, revision: str, name: str) -> bool:
    from .process import run

    result = run(["git", "cat-file", "-e", f"{revision}:{name}"], root)
    if result.returncode not in (0, 128):
        raise Failure(f"cannot inspect {revision}:{name}: {result.stderr}")
    return result.returncode == 0
