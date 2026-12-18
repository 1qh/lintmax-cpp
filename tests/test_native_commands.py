from __future__ import annotations

import inspect
import json
import shlex
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import test_cache
from test_engines import installed

from lintmax_cpp import dependencies, gate
from lintmax_cpp.dependencies import compiler_dependencies
from lintmax_cpp.gate import Analysis
from lintmax_cpp.preprocess import preprocess_arguments
from lintmax_cpp.process import WORK
from lintmax_cpp.read_mode import read_arguments
from lintmax_cpp.scope import Scope


class NativeCommandTests(unittest.TestCase):
    @staticmethod
    def test_native_adapters_require_compile_directory() -> None:
        for function in (read_arguments, preprocess_arguments):
            with pytest.raises(TypeError, match="directory"):
                inspect.signature(function).bind(["c++"])

    def test_product_prepare_resolves_relative_nested_response(self) -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            (root / "nested").mkdir()
            (root / "inc").mkdir()
            (root / "poison").mkdir()
            header = root / "inc/selected.h"
            header.write_text("#define VALUE 17\n")
            source = root / "unit.cpp"
            source.write_text('#include "selected.h"\nint value = VALUE;\n')
            response_name = f"{root.name}-outer.rsp"
            (root / response_name).write_text("@nested/inner.rsp\n")
            (root / "nested/inner.rsp").write_text("-I inc -c unit.cpp\n")
            (root / "poison/selected.h").write_text("#define VALUE 99\n")
            shadow = WORK / response_name
            shadow.write_text(shlex.join(["-I", str(root / "poison"), "-c", str(source)]))
            self.addCleanup(shadow.unlink)
            entry = {"file": str(source), "directory": str(root), "arguments": [tools["clang++"], "@" + response_name]}
            artifacts = root / "analysis"
            artifacts.mkdir()
            observed = []

            def affected(
                scope: Scope,
                entries: list[dict[str, Any]],
                supplied: dict[str, str],
                folder: Path,
                commands: dict[str, list[list[str]]],
            ) -> tuple[list[dict[str, Any]], set[str]]:
                assert scope.root == root
                assert supplied == tools
                for tool, rows in commands.items():
                    dependencies = compiler_dependencies(entries[0], rows[0])
                    assert str(header) in dependencies
                    assert str(source) in dependencies
                    observed.append(tool)
                (folder / "dependency-coverage.json").write_text(
                    json.dumps([
                        {"context": 0, "judged": [str(source), str(header)], "language": "c++"},
                    ]),
                )
                return entries, {str(source), str(header)}

            analysis = Analysis(
                Scope(root, {"unit.cpp": None}, "base"),
                tools,
                root,
                fix=False,
                coverage=None,
                artifacts=artifacts,
            )
            with (
                patch.object(gate, "database", return_value=[entry]),
                patch.object(gate, "newest_standard", return_value="c++2c"),
                patch.object(gate, "affected", side_effect=affected),
                patch.object(gate, "covering_indices", return_value={0}),
                patch.object(Analysis, "prepare_cache"),
                patch.object(Analysis, "resolve_capabilities"),
                patch.object(Analysis, "native_coverage"),
            ):
                analysis.prepare_native()
            assert observed == ["IWYU", "cppcheck"]

    @staticmethod
    def test_native_normalization_uses_idle_pool_and_preserves_order() -> None:
        tools = installed()
        width = 3
        barrier = threading.Barrier(width, timeout=3)
        lock = threading.Lock()
        activity = {"active": 0, "maximum": 0}
        original = gate.iwyu_arguments
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            entries = []
            for index in range(2 * width + 1):
                source = root / f"unit{index}.cpp"
                source.write_text("int value;\n")
                entries.append({
                    "file": str(source),
                    "directory": str(root),
                    "arguments": [tools["clang++"], "--no-default-config", f"-DINDEX={index}", "-c", str(source)],
                })

            def observe(entry: dict[str, Any], executable: str) -> list[str]:
                if Path(entry["file"]).name == "unit0.cpp":
                    return original(entry, executable)
                with lock:
                    activity["active"] += 1
                    activity["maximum"] = max(activity["maximum"], activity["active"])
                try:
                    barrier.wait()
                    return original(entry, executable)
                except threading.BrokenBarrierError as error:
                    msg = "native normalization ran serially"
                    raise AssertionError(msg) from error
                finally:
                    with lock:
                        activity["active"] -= 1

            with (
                patch.object(dependencies, "parallelism", return_value=SimpleNamespace(scanner=width)),
                patch.object(dependencies, "ThreadPoolExecutor", wraps=dependencies.ThreadPoolExecutor) as executor,
                patch.object(gate, "iwyu_arguments", side_effect=observe),
            ):
                commands = gate.native_commands(entries, tools)
            executor.assert_called_once_with(max_workers=width)
            assert activity["maximum"] == width
            for rows in commands.values():
                assert [next(arg for arg in row if arg.startswith("-DINDEX=")) for row in rows] == [
                    f"-DINDEX={index}" for index in range(2 * width + 1)
                ]
            sys.stdout.write(
                json.dumps({"contexts": len(entries), "budget": width, "observed_concurrency": activity["maximum"]})
                + "\n",
            )
            sys.stdout.flush()


class NativeCommandMutationTests(unittest.TestCase):
    @staticmethod
    def test_native_command_controls() -> None:
        cases = (
            (
                "gate.py",
                'preprocess_arguments(entry["arguments"], Path(entry["directory"]))',
                'preprocess_arguments(entry["arguments"], WORK)',
                "test_product_prepare_resolves_relative_nested_response",
                "AssertionError",
            ),
            (
                "dependencies.py",
                "ThreadPoolExecutor(max_workers=width)",
                "ThreadPoolExecutor(max_workers=1)",
                "test_native_normalization_uses_idle_pool_and_preserves_order",
                "native normalization ran serially",
            ),
            (
                "dependencies.py",
                "ThreadPoolExecutor(max_workers=width)",
                "ThreadPoolExecutor(max_workers=width + 1)",
                "test_native_normalization_uses_idle_pool_and_preserves_order",
                "AssertionError",
            ),
            (
                "read_mode.py",
                "directory: Path, *, relaxed: bool = False",
                "directory: Path = WORK, *, relaxed: bool = False",
                "test_native_adapters_require_compile_directory",
                "DID NOT RAISE",
            ),
            (
                "preprocess.py",
                "def preprocess_arguments(original: list[str], directory: Path)",
                "def preprocess_arguments(original: list[str], directory: Path = WORK)",
                "test_native_adapters_require_compile_directory",
                "DID NOT RAISE",
            ),
        )
        for case in cases:
            test_cache.CacheMutationTests.assert_cache_mutation(case, pattern="test_native_commands.py")
