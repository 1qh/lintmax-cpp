from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from .process import WORK, Failure, require, run

CPP = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".m", ".mm"}
QML = {".qml", ".js", ".mjs"}


def source_state(root: Path) -> tuple[str, str]:
    status = require(["git", "status", "--porcelain=v2", "--branch", "--untracked-files=no"], root)
    revision = "\n".join(line for line in status.splitlines() if line.startswith(("# branch.oid ", "# branch.head ")))
    digest = hashlib.sha256(revision.encode())
    for arguments in (["git", "diff", "--binary"], ["git", "diff", "--cached", "--binary"]):
        digest.update(require(arguments, root).encode())
    names = require(["git", "ls-files", "--others", "--exclude-standard", "-z"], root).split("\0")
    for name in sorted(name for name in names if name):
        path = root / name
        if WORK.is_relative_to(root) and path.resolve().is_relative_to(WORK):
            continue
        digest.update(name.encode())
        with path.open("rb") as source:
            digest.update(hashlib.file_digest(source, "sha256").digest())
    return revision, digest.hexdigest()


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
        return sorted(
            name
            for name, spans in self.lines.items()
            if Path(name).suffix.lower() in suffixes and (include_deletions or spans is None or spans)
        )


def validate_checkout(root: Path, head: str | None) -> None:
    actual = Path(require(["git", "rev-parse", "--show-toplevel"], root).strip()).resolve()
    if actual != root:
        msg = f"path must name repository root: {actual}"
        raise Failure(msg)
    if root == WORK:
        msg = "artifact root cannot equal the source repository"
        raise Failure(msg)
    if WORK.is_relative_to(root):
        tracked = require(["git", "ls-files", "--cached", "-z"], root).split("\0")
        overlapping = [name for name in tracked if name and (root / name).resolve().is_relative_to(WORK)]
        if overlapping:
            raise Failure("artifact root overlaps tracked source: " + ", ".join(overlapping))
    unmerged = require(["git", "diff", "--name-only", "--diff-filter=U", "-z"], root).split("\0")
    conflicts = [name for name in unmerged if name]
    if conflicts:
        msg = f"unmerged paths prevent analysis: {', '.join(conflicts)}"
        raise Failure(msg)
    if head is not None:
        branch = require(["git", "branch", "--show-current"], root).strip()
        if branch != head:
            msg = f"expected branch {head}; found {branch}"
            raise Failure(msg)


def discover(root: Path, base: str | None, head: str | None) -> Scope:
    validate_checkout(root, head)
    if base is None:
        names = require(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], root).split("\0")
        return Scope(
            root,
            {
                name: None
                for name in names
                if name
                and (root / name).is_file()
                and not (WORK.is_relative_to(root) and (root / name).resolve().is_relative_to(WORK))
            },
            None,
        )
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
    result = run(["git", "cat-file", "-e", f"{revision}:{name}"], root)
    if result.returncode not in {0, 128}:
        msg = f"cannot inspect {revision}:{name}: {result.stderr}"
        raise Failure(msg)
    return result.returncode == 0
