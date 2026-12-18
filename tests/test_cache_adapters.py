from __future__ import annotations

import ast
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_engines import _EngineFixture

from lintmax_cpp import includes
from lintmax_cpp.cache import (
    context_directory,
    context_identity,
    executable_digest,
    input_digest,
    read_result,
    write_result,
)
from lintmax_cpp.gate import analyze
from lintmax_cpp.process import WORK
from lintmax_cpp.read_mode import llvm_prefix
from lintmax_cpp.scope import Scope


class AdapterIdentityTests(unittest.TestCase):
    @staticmethod
    def test_iwyu_identity_uses_only_original_compiler_inputs() -> None:
        compiler = str(llvm_prefix() / "bin/clang++")
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "main.cpp"
            header = root / "original.hpp"
            source.write_text('#include "original.hpp"\n')
            header.write_text("int original;\n")
            entry = {
                "file": str(source),
                "directory": temporary,
                "arguments": [compiler, "--no-default-config", "-std=c++26", str(source)],
                "lintmax-iwyu-arguments": [compiler, "--no-default-config", "-std=c++17", str(source)],
                "lintmax-cache": {"identity": "strict-context", "root": temporary},
            }
            with patch.object(includes, "compiler_dependencies", return_value=[str(source), str(header)]):
                first = includes.include_entry(entry, compiler)["lintmax-cache"]["identity"]
                entry["lintmax-cache"]["identity"] = "strict-only-header-changed"
                assert includes.include_entry(entry, compiler)["lintmax-cache"]["identity"] == first
                header.write_text("int changed;\n")
                assert includes.include_entry(entry, compiler)["lintmax-cache"]["identity"] != first

    @staticmethod
    def test_original_dependency_scan_reused_only_for_matching_fresh_inputs() -> None:
        compiler = str(llvm_prefix() / "bin/clang++")
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "main.cpp"
            source.write_text("int value;\n")
            arguments = [
                compiler,
                "-E",
                "-fdirectives-only",
                "-ccc-install-dir",
                str(Path(compiler).resolve().parent),
                "--no-default-config",
                str(source),
            ]
            entry = {
                "file": str(source),
                "directory": temporary,
                "arguments": [compiler, "--no-default-config", str(source)],
                "lintmax-cache": {"identity": "strict-context", "root": temporary},
                "lintmax-iwyu-dependency-scan": {
                    "command": [compiler, "-M", "-MT", "lintmax", "-MF", "-", *arguments[3:]],
                    "directory": temporary,
                    "compiler": executable_digest(compiler, root),
                    "fingerprints": {str(source): input_digest(source)},
                },
            }
            with patch.object(includes, "compiler_dependencies", return_value=[str(source)]) as probe:
                first = includes.include_entry(entry, compiler)["lintmax-cache"]["identity"]
                entry["lintmax-iwyu-dependency-scan"]["report"] = "new coverage metadata"
                assert includes.include_entry(entry, compiler)["lintmax-cache"]["identity"] == first
                assert includes.include_fingerprints(entry, arguments) == {str(source): input_digest(source)}
                probe.assert_not_called()
                includes.include_fingerprints(entry, [*arguments, "-DCHANGED=1"])
                assert probe.call_count == 1
                source.write_text("int changed;\n")
                assert includes.include_fingerprints(entry, arguments) == {str(source): input_digest(source)}
                assert probe.call_count == 2
                entry["lintmax-iwyu-dependency-scan"]["compiler"] = "different frontend"
                includes.include_fingerprints(entry, arguments)
                assert probe.call_count == 3

    def test_reporting_changes_restore_every_raw_result(self) -> None:
        self.exercise("engine.py", "tidy_location", set())
        self.exercise("scope.py", "discover", set())

    def test_iwyu_adapter_change_invalidates_only_iwyu(self) -> None:
        self.exercise("includes.py", "suggestions", {"IWYU"})

    def test_reporting_constant_keeps_raw_results(self) -> None:
        self.exercise("engine.py", "TOOL_LANGUAGE_DOCS", set())

    def test_native_configuration_constant_invalidates_own_tool(self) -> None:
        self.exercise("engine.py", "TIDY_CONFIG", {"clang-tidy"})

    @staticmethod
    def test_scope_filter_runs_on_restored_iwyu_output() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            name = str(root / "main.cpp")
            item = ("add", 4, "#include <vector>")
            entry = {
                "directory": temporary,
                "lintmax-cache": {"identity": "fixture", "root": temporary},
                "lintmax-iwyu-prepared": True,
            }
            scope = Scope(root, {"main.cpp": [(4, 4)]}, None)
            with (
                patch.object(includes, "suggestions", side_effect=lambda *_: {name: [item]}),
                patch.object(includes, "validate_report_uses") as validate,
                patch.object(includes, "report_edits", return_value={name: [item]}) as filtering,
                patch.object(includes, "verified_edits", return_value={name: []}) as verify,
            ):
                first = includes.cached_reports(scope, entry, sys.executable, [], root)
                second = includes.cached_reports(scope, entry, sys.executable, [], root)
                assert first == second == ({name: []}, {})
                assert validate.call_count == filtering.call_count == 2
                assert verify.call_count == 1

    @staticmethod
    def exercise(module: str, symbol: str, invalidated: set[str]) -> None:
        original = Path.read_text

        def changed(path: Path) -> str:
            text = original(path)
            if path.name == module:
                tree = ast.parse(text)
                for node in tree.body:
                    if isinstance(node, ast.FunctionDef) and node.name == symbol:
                        node.body.append(ast.Expr(value=ast.Constant(value="planted adapter change")))
                    elif isinstance(node, ast.Assign) and any(
                        isinstance(target, ast.Name) and target.id == symbol for target in node.targets
                    ):
                        node.value = ast.Tuple(elts=[node.value, ast.Constant(value="planted constant change")])
                return ast.unparse(tree)
            return text

        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            entry = {
                "directory": temporary,
                "lintmax-cache": {
                    "identity": context_identity({"arguments": [sys.executable]}, {}),
                    "root": temporary,
                },
            }
            tools = ("clang-tidy", "IWYU", "preprocess", "cppcheck")
            before = {tool: context_directory(entry, tool, sys.executable, {}) for tool in tools}
            for directory in before.values():
                write_result(directory, {"raw": "retained finding"})
            with patch.object(Path, "read_text", changed):
                after = {tool: context_directory(entry, tool, sys.executable, {}) for tool in tools}
            for tool in tools:
                if tool in invalidated:
                    assert before[tool] != after[tool], f"stale adapter cache: {tool}"
                    assert read_result(after[tool]) is None
                else:
                    assert before[tool] == after[tool], f"reporting change discarded raw cache: {tool}"
                    assert read_result(after[tool]) == {"raw": "retained finding"}


class NativeAdapterIdentityTests(_EngineFixture):
    def test_real_adapters_reuse_only_unchanged_native_inputs(self) -> None:
        tools = ("clang-tidy", "cppcheck", "IWYU")
        cold = {}
        first = analyze(self.scope, self.tools, self.build, fix=False, coverage=cold)
        assert all(cold[tool]["executed_context_count"] == 1 for tool in tools), str(cold)
        original = Path.read_text
        edits = {"engine.py": "tidy_location", "scope.py": "discover"}

        def changed(path: Path, encoding: str | None = None, errors: str | None = None) -> str:
            text = original(path, encoding=encoding, errors=errors)
            if path.name in edits or path.name == "engine.py":
                tree = ast.parse(text)
                for node in tree.body:
                    if isinstance(node, ast.FunctionDef) and node.name == edits.get(path.name):
                        node.body.append(ast.Expr(value=ast.Constant(value="planted native adapter change")))
                    elif isinstance(node, ast.Assign) and any(
                        isinstance(target, ast.Name) and target.id == "TOOL_LANGUAGE_DOCS" for target in node.targets
                    ):
                        node.value = ast.Tuple(elts=[node.value, ast.Constant(value="planted reporting change")])
                return ast.unparse(tree)
            return text

        with patch.object(Path, "read_text", changed):
            warm = {}
            second = analyze(self.scope, self.tools, self.build, fix=False, coverage=warm)
        assert first == second
        assert all(warm[tool]["executed_context_count"] == 0 for tool in tools), str(warm)
        edits = {"includes.py": "suggestions"}
        with patch.object(Path, "read_text", changed):
            changed_adapter = {}
            third = analyze(self.scope, self.tools, self.build, fix=False, coverage=changed_adapter)
        assert first == third
        assert changed_adapter["IWYU"]["executed_context_count"] == 1, str(changed_adapter)
        assert all(changed_adapter[tool]["executed_context_count"] == 0 for tool in ("clang-tidy", "cppcheck")), str(
            changed_adapter,
        )
