from __future__ import annotations

import json
import sys
import tempfile
from functools import cache
from pathlib import Path
from threading import RLock

import yaml

from .cache import digest, file_digest
from .process import WORK, Failure, require
from .qt import write_cached
from .toolchain import fetch, tool_version

STANDARD_LOCK = RLock()


@cache
def apple_mapping(root: Path, executable: str, *, cxx: bool) -> Path:
    version = tool_version("include-what-you-use", executable)
    with STANDARD_LOCK:
        directory = WORK / "cache" / "iwyu" / version
        directory.mkdir(parents=True, exist_ok=True)
        script = directory / "iwyu-mapgen-apple-libc.py"
        if not script.exists():
            url = f"https://raw.githubusercontent.com/include-what-you-use/include-what-you-use/{version}/mapgen/{script.name}"
            content = fetch(url, as_text=True)
            if not isinstance(content, str) or "def main(" not in content:
                msg = f"invalid IWYU Apple libc generator: {url}"
                raise Failure(msg)
            write_cached(script, content)
        inputs = {str(path.relative_to(root)): file_digest(path) for path in sorted(root.rglob("*.h"))}
        targets: dict[str, str] = {}
        if cxx:
            exported = directory / "internal"
            if not exported.exists():
                require([executable, "-Xiwyu", f"--export_mappings={exported}"], directory)
            payload = yaml.safe_load((exported / "stdlib_c_include_map.imp").read_text(encoding="utf-8"))
            targets = {row["include"][0]: row["include"][2] for row in payload}
        identity = digest([str(root), file_digest(script), inputs, targets])
        directory /= identity
        directory.mkdir(exist_ok=True)
        mapping = directory / "apple-libc.imp"
        if not mapping.exists():
            with tempfile.TemporaryDirectory(prefix="apple-mapgen-") as temporary:
                output = require([sys.executable, "-I", str(script), str(root)], Path(temporary))
            if '"include"' not in output:
                msg = f"empty IWYU Apple libc mapping: {root}"
                raise Failure(msg)
            rows = yaml.safe_load(output)
            for row in rows:
                include = row["include"]
                include[2] = targets.get(include[2], include[2])
            write_cached(mapping, json.dumps(rows))
        return mapping


def apple_include_root(path: Path) -> Path | None:
    for parent in path.parents:
        if (
            parent.name == "include"
            and parent.parent.name == "usr"
            and all((parent / name).is_file() for name in ("Availability.h", "TargetConditionals.h"))
        ):
            return parent
    return None


def standard_mapping(dependencies: list[str], executable: str) -> list[str]:
    mappings: set[Path] = set()
    apple_roots: set[Path] = set()
    cxx = False
    for name in dependencies:
        path = Path(name)
        root = apple_include_root(path)
        if root is not None:
            apple_roots.add(root)
        cxx = cxx or any(parent.name == "c++" for parent in path.parents)
        for parent in path.parents:
            if parent.name == "v1" and parent.parent.name == "c++":
                mapping = parent / "libcxx.imp"
                if not mapping.is_file():
                    msg = f"libc++ IWYU mapping missing: {mapping}"
                    raise Failure(msg)
                mappings.add(mapping)
                break
    mappings.update(apple_mapping(root, executable, cxx=cxx) for root in sorted(apple_roots))
    return [argument for mapping in sorted(mappings) for argument in ("-Xiwyu", f"--mapping_file={mapping}")]
