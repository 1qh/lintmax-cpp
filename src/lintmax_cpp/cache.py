from __future__ import annotations

import ast
import fcntl
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .process import Failure, compiler_environment, require

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

SOURCE_CONTRACT = {
    path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(Path(__file__).parent.glob("*.py"))
}


def validate_source_contract() -> None:
    try:
        current = {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(Path(__file__).parent.glob("*.py"))
        }
    except OSError as error:
        msg = f"gate source changed during analysis; restart required: {error}"
        raise Failure(msg) from error
    changed = sorted(
        name for name in SOURCE_CONTRACT.keys() | current.keys() if SOURCE_CONTRACT.get(name) != current.get(name)
    )
    if changed:
        msg = "gate source changed during analysis; restart required: " + ", ".join(changed)
        raise Failure(msg)


@contextmanager
def locked(directory: Path) -> Generator[None]:
    deadline = time.monotonic() + 1200
    with (directory / ".lock").open("a") as lock:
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


def compiler_search_path(directory: Path) -> str:
    return os.pathsep.join(str(directory.absolute() / part) for part in os.get_exec_path(compiler_environment()))


def executable_path(executable: str, directory: Path) -> Path:
    if "/" in executable:
        return (directory / executable).resolve()
    located = shutil.which(executable, path=compiler_search_path(directory))
    if located is None:
        msg = f"missing compiler or native tool: {executable}"
        raise Failure(msg)
    return Path(located).resolve()


def executable_digest(executable: str, directory: Path | None = None) -> str:
    path = executable_path(executable, directory if directory is not None else Path.cwd())
    status = path.stat()
    return binary_digest((path, status.st_size, status.st_mtime_ns))


def adapter_bindings(tree: ast.Module) -> dict[str, ast.AST]:
    bindings: dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            bindings[node.name] = node
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for name in ast.walk(target):
                    if isinstance(name, ast.Name):
                        bindings[name.id] = node
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                imported = alias.asname or (alias.name.split(".")[0] if isinstance(node, ast.Import) else alias.name)
                bindings[imported] = (
                    ast.Import(names=[alias])
                    if isinstance(node, ast.Import)
                    else ast.ImportFrom(module=node.module, names=[alias], level=node.level)
                )
    return bindings


def adapter_fragments(tree: ast.Module, selected: set[str] | None) -> list[str]:
    if selected is None:
        return [ast.dump(node, include_attributes=False) for node in tree.body]
    bindings = adapter_bindings(tree)
    names = set(selected)
    pending = list(names)
    while pending:
        name = pending.pop()
        referenced = {
            child.id
            for child in ast.walk(bindings[name])
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load)
        } & bindings.keys()
        pending.extend(referenced - names)
        names.update(referenced)
    return sorted({ast.dump(bindings[name], include_attributes=False) for name in names})


def tool_implementation(tool: str) -> str:
    adapters = {
        "clang-tidy": {
            "engine": {"tidy_config", "tidy_execute", "textual_arguments", "diagnostic_entry", "newest_standard"},
            "read_mode": {"read_arguments", "parser_identity"},
            "native_kind": None,
        },
        "IWYU": {
            "native_kind": None,
            "read_mode": None,
            "includes": {"context_mappings", "suggestions", "compiler_args", "include_entry"},
            "qt": None,
            "standard": None,
        },
        "IWYU-verdict": {"includes": None, "headercheck": None},
        "preprocess": {"preprocess": None, "read_mode": None, "native_kind": None},
        "cppcheck": {
            "engine": {"cppcheck_entry", "cppcheck_execute"},
            "preprocess": None,
            "read_mode": None,
            "native_kind": None,
        },
        "cover": {
            "native_kind": None,
            "read_mode": None,
            "context_cover": {
                "expanded_arguments",
                "configurations",
                "canonical",
                "scan_configurations",
                "trace_configurations",
                "trace_data",
            },
            "dependencies": {"clang_arguments"},
            "trace_worker": None,
        },
    }
    modules = adapters[tool]
    fragments = {}
    for module, selected_names in modules.items():
        tree = ast.parse((Path(__file__).parent / f"{module}.py").read_text())
        fragments[module] = adapter_fragments(tree, selected_names)
    return digest(fragments)


def context_identity(entry: dict[str, Any], dependencies: dict[str, str]) -> str:
    return digest({
        "command": entry,
        "dependencies": dependencies,
        "environment": compiler_environment(),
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
    if directory.resolve() != root.resolve() / ".work/lintmax-cpp/cache":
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
    validate_source_contract()
    metadata = entry.get("lintmax-cache")
    if metadata is None:
        return None
    identity = digest({
        "context": metadata["identity"],
        "executable": str(executable_path(executable, Path(entry["directory"]))),
        "binary": executable_digest(executable, Path(entry["directory"])),
        "config": config,
        "adapter": tool_implementation(tool),
    })
    validate_source_contract()
    directory = Path(metadata["root"]) / tool / identity
    directory.mkdir(parents=True, exist_ok=True)
    return directory


_ACTIVE: dict[Path, set[Path]] = {}


def _record(directory: Path) -> None:
    parent = directory.parent.parent
    root = parent.parent if parent.name == "cppcheck-program" else parent
    active = _ACTIVE.get(root)
    if active is not None:
        active.add(directory)


def _keys(folder: Path) -> Generator[Path]:
    if folder.is_dir(follow_symlinks=False):
        for path in folder.iterdir():
            if re.fullmatch(r"[0-9a-f]{64}", path.name) and path.is_dir(follow_symlinks=False):
                yield path


def _discard(directory: Path) -> int:
    size = sum(path.lstat().st_size for path in directory.rglob("*") if not path.is_dir(follow_symlinks=False))
    shutil.rmtree(directory)
    return size


def _evict(root: Path, active: set[Path]) -> None:
    stale = {
        path
        for tool in ("clang-tidy", "IWYU", "IWYU-verdict", "cover", "preprocess")
        for path in _keys(root / tool)
        if path not in active
    }
    programs = {path.parent for path in active}
    for program in _keys(root / "cppcheck-program"):
        stale.update(path for path in _keys(program) if path not in active)
    freed = sum(_discard(path) for path in stale)
    for program in _keys(root / "cppcheck-program"):
        if program not in programs:
            freed += _discard(program)
    sys.stderr.write(f"cache: {len(active)} entries kept, {len(stale)} entries evicted, {freed} bytes freed\n")


@contextmanager
def cache_run(project: Path) -> Generator[Callable[[], None]]:
    root = cache_root(project)
    with locked(root):
        active: set[Path] = set()
        _ACTIVE[root] = active
        try:
            yield lambda: _evict(root, active)
        finally:
            del _ACTIVE[root]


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
    _record(directory)
    return result


def write_result(directory: Path | None, result: dict[str, Any]) -> None:
    validate_source_contract()
    if directory is None:
        return
    with tempfile.NamedTemporaryFile(encoding="utf-8", mode="w", dir=directory, delete=False) as output:
        json.dump(result, output)
        temporary = Path(output.name)
    try:
        validate_source_contract()
        temporary.replace(directory / "result.json")
        _record(directory)
    finally:
        temporary.unlink(missing_ok=True)
