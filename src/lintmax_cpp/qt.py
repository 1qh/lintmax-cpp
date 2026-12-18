from __future__ import annotations

import json
import re
import sys
import tempfile
from functools import cache
from pathlib import Path
from threading import RLock

from .cache import digest, file_digest
from .process import WORK, Failure, compiler_run, require
from .toolchain import fetch, tool_version

MAPPING_LOCK = RLock()
INCLUDES = re.compile(r'^\s*#\s*include\s*[<"]([^">]+)[">]', re.MULTILINE)


def qt_modules(core: Path) -> dict[str, Path]:
    framework = next((parent for parent in core.parents if parent.suffix == ".framework"), None)
    if framework is not None:
        return {
            path.stem: path / "Headers" for path in framework.parent.glob("Qt*.framework") if (path / "Headers").is_dir()
        }
    return {path.name: path for path in core.parent.glob("Qt*") if path.is_dir()}


def local_includes(path: Path, modules: dict[str, Path]) -> set[Path]:
    headers: set[Path] = set()
    for include in INCLUDES.findall(path.read_text(encoding="utf-8")):
        parts = include.split("/")
        if "private" in parts:
            continue
        candidate = modules[parts[0]] / "/".join(parts[1:]) if parts[0] in modules else path.parent / include
        if candidate.suffix == ".h" and candidate.is_file():
            headers.add(candidate.resolve())
    return headers


def generator_input(modules: dict[str, Path], destination: Path) -> None:
    wrappers = {
        path: local_includes(path, modules)
        for directory in modules.values()
        for path in directory.iterdir()
        if path.is_file() and not path.suffix and path.name.startswith("Q")
    }
    owned = set().union(*wrappers.values())
    graph: dict[Path, set[Path]] = {}
    for wrapper, direct in wrappers.items():
        pending = list(direct)
        visited: set[Path] = set()
        while pending:
            header = pending.pop()
            if header in visited:
                continue
            visited.add(header)
            if header not in graph:
                graph[header] = local_includes(header, modules)
            pending.extend(graph[header] - visited)
        includes = direct | (visited - owned)
        target = destination / wrapper.parent.name / wrapper.name
        if wrapper.parent.name == "Headers":
            module = next(name for name, directory in modules.items() if directory == wrapper.parent)
            target = destination / module / wrapper.name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("".join(f'#include "{header.stem}.h"\n' for header in sorted(includes)), encoding="utf-8")


def write_cached(path: Path, content: str) -> None:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temporary:
        temporary.write(content)
    Path(temporary.name).replace(path)


def qt_generator(executable: str) -> Path:
    version = tool_version("include-what-you-use", executable)
    installed = Path(executable).resolve().parents[1] / "share/include-what-you-use/iwyu-mapgen-qt.py"
    if installed.is_file():
        return installed
    directory = WORK / "cache" / "iwyu" / version
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "iwyu-mapgen-qt.py"
    if not script.exists():
        url = f"https://raw.githubusercontent.com/include-what-you-use/include-what-you-use/{version}/mapgen/iwyu-mapgen-qt.py"
        content = fetch(url, as_text=True)
        if not isinstance(content, str) or "def main(qtroot):" not in content:
            msg = f"invalid IWYU Qt generator: {url}"
            raise Failure(msg)
        write_cached(script, content)
    return script


@cache
def generated_mapping(core: Path, executable: str, version: str) -> Path:
    with MAPPING_LOCK:
        script = qt_generator(executable)
        with tempfile.TemporaryDirectory(prefix="qt-mapgen-") as temporary:
            headers = Path(temporary)
            generator_input(qt_modules(core), headers)
            inputs = {
                str(path.relative_to(headers)): file_digest(path) for path in sorted(headers.rglob("*")) if path.is_file()
            }
            identity = digest([str(core), file_digest(script), file_digest(Path(__file__)), inputs])
            directory = WORK / "cache" / "qt" / version / identity
            mapping = directory / "qt.imp"
            if not mapping.exists():
                directory.mkdir(parents=True, exist_ok=True)
                output = require([sys.executable, "-I", str(script), str(headers)], directory)
                payload = json.loads("\n".join(line for line in output.splitlines() if not line.startswith("#")))
                if not isinstance(payload, list) or not payload:
                    msg = f"empty IWYU Qt mapping: {core}"
                    raise Failure(msg)
                write_cached(mapping, output)
        return mapping


def qt_mapping(arguments: list[str], directory: Path, executable: str, dependencies: list[str] | None = None) -> list[str]:
    if dependencies is not None:
        cores = {
            Path(match[1])
            for path in dependencies
            if (match := re.match(r"(.+?/(?:QtCore/|QtCore\.framework/(?:Versions/[^/]+/)?Headers/))", path))
        }
    else:
        cores = discover_cores(arguments, directory)
    if not cores:
        return []
    if len(cores) != 1:
        msg = f"multiple Qt installations in compilation context: {sorted(cores)}"
        raise Failure(msg)
    core = cores.pop()
    metadata = (core / "qtcoreversion.h").read_text(encoding="utf-8")
    version = re.search(r'#define QTCORE_VERSION_STR "(\d+(?:\.\d+)+)"', metadata)
    if version is None:
        msg = f"Qt version missing: {core}"
        raise Failure(msg)
    mapping = generated_mapping(core, executable, version[1])
    return ["-Xiwyu", f"--mapping_file={mapping}"]


def discover_cores(arguments: list[str], directory: Path) -> set[Path]:
    with tempfile.TemporaryDirectory(prefix="qt-discovery-") as temporary:
        output = Path(temporary) / "preprocessed.cpp"
        result = compiler_run([*arguments, "-E", "-o", str(output)], directory)
        if result.returncode:
            msg = f"Qt include discovery failed: {result.stderr}"
            raise Failure(msg)
        with output.open(encoding="utf-8") as lines:
            return {
                (directory / match[1]).resolve()
                for line in lines
                if (match := re.match(r'^# \d+ "(.+?/(?:QtCore/|QtCore\.framework/(?:Versions/[^/]+/)?Headers/))', line))
            }
