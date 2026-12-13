from __future__ import annotations

import fcntl
import hashlib
import json
import shutil
import tempfile
import time
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .process import Failure, compiler_environment, require

if TYPE_CHECKING:
    from collections.abc import Generator


@contextmanager
def locked(directory: Path) -> Generator[None]:
    deadline = time.monotonic() + 1200
    with (directory / ".lock").open("w") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    msg = f"native cache lock timeout after 1200s: {directory}"
                    raise Failure(msg) from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def file_digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def input_digest(path: Path) -> tuple[str, bool]:
    content = path.read_bytes()
    return hashlib.sha256(content).hexdigest(), any(
        token in content for token in (b"__DATE__", b"__TIME__", b"__TIMESTAMP__")
    )


@cache
def binary_digest(identity: tuple[Path, int, int]) -> str:
    return file_digest(identity[0])


def executable_path(executable: str, directory: Path) -> Path:
    if "/" in executable:
        return (directory / executable).resolve()
    located = shutil.which(executable)
    if located is None:
        msg = f"missing compiler or native tool: {executable}"
        raise Failure(msg)
    return Path(located).resolve()


def executable_digest(executable: str, directory: Path | None = None) -> str:
    path = executable_path(executable, directory if directory is not None else Path.cwd())
    status = path.stat()
    return binary_digest((path, status.st_size, status.st_mtime_ns))


@cache
def implementation() -> str:
    return digest({path.name: file_digest(path) for path in sorted(Path(__file__).parent.glob("*.py"))})


def context_identity(entry: dict[str, Any], dependencies: dict[str, str]) -> str:
    return digest({
        "command": entry,
        "dependencies": dependencies,
        "environment": compiler_environment(),
        "implementation": implementation(),
    })


def cache_entries(entries: list[dict[str, Any]], *, fix: bool) -> list[dict[str, Any]]:
    return (
        [{key: value for key, value in entry.items() if key != "lintmax-cache"} for entry in entries] if fix else entries
    )


def validate_inputs(entry: dict[str, Any]) -> None:
    for name, expected in entry.get("lintmax-cache", {}).get("digests", {}).items():
        if file_digest(Path(name)) != expected:
            msg = f"input changed during native analysis; cache publication refused: {name}"
            raise Failure(msg)


def cache_root(root: Path) -> Path:
    directory = root / ".work/lintmax-cpp/cache"
    if not directory.resolve().is_relative_to(root.resolve()):
        msg = f"native cache escapes project work folder: {directory}"
        raise Failure(msg)
    if (root / ".git").exists():
        tracked = require(["git", "--literal-pathspecs", "ls-files", "--cached", "-z", "--", str(directory)], root).split(
            "\0",
        )
        if any(tracked):
            msg = f"native cache overlaps tracked inputs: {directory}"
            raise Failure(msg)
    directory.mkdir(parents=True, exist_ok=True)
    ignore = directory / ".gitignore"
    if ignore.exists():
        if ignore.read_text() != "*\n":
            msg = f"invalid native cache ignore file: {ignore}"
            raise Failure(msg)
    else:
        ignore.write_text("*\n")
    return directory


def context_directory(entry: dict[str, Any], tool: str, executable: str, config: object) -> Path | None:
    metadata = entry.get("lintmax-cache")
    if metadata is None:
        return None
    identity = digest({
        "context": metadata["identity"],
        "executable": str(executable_path(executable, Path(entry["directory"]))),
        "binary": executable_digest(executable, Path(entry["directory"])),
        "config": config,
    })
    directory = Path(metadata["root"]) / tool / identity
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def read_result(directory: Path | None) -> dict[str, Any] | None:
    if directory is None or not (directory / "result.json").exists():
        return None
    try:
        result = json.loads((directory / "result.json").read_text())
    except (OSError, ValueError) as error:
        msg = f"invalid native cache: {directory}: {error}"
        raise Failure(msg) from error
    if not isinstance(result, dict):
        msg = f"invalid native cache schema: {directory}"
        raise Failure(msg)
    return result


def write_result(directory: Path | None, result: dict[str, Any]) -> None:
    if directory is None:
        return
    with tempfile.NamedTemporaryFile(encoding="utf-8", mode="w", dir=directory, delete=False) as output:
        json.dump(result, output)
        temporary = Path(output.name)
    Path(temporary).replace(directory / "result.json")
