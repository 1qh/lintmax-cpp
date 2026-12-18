from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import pytest
import yaml
from test_engines import installed

from lintmax_cpp.engine import TidyAnalysis, cache_tidy, tidy, tidy_unit
from lintmax_cpp.process import WORK, Failure, compiler_run
from lintmax_cpp.scope import Scope


class MacroLocationTests(unittest.TestCase):
    @staticmethod
    def test_cache_keeps_native_yaml() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            exported = root / "fixes.yaml"
            native = "Diagnostics: []\n"
            exported.write_text(native)
            (root / "cache.json").write_text('{"hit": false, "directory": "' + str(root) + '"}')
            entry = {"directory": str(root), "file": str(root / "probe.cpp"), "arguments": ["clang++"]}
            result = CompletedProcess([], 0, "", "")
            with (
                patch("lintmax_cpp.engine.tidy_execute", return_value=(entry, exported, result)),
                patch("lintmax_cpp.engine.validate_tidy_removals", side_effect=lambda *_: exported.write_text("scoped")),
            ):
                tidy_unit((0, entry), {}, root, [])
            assert exported.read_text() == "scoped"
            with patch("lintmax_cpp.engine.write_result") as write:
                cache_tidy(entry, exported, result)
            assert write.call_args.args[1]["fixes"] == native

    @staticmethod
    def test_cover_retains_completion_indices() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "probe.cpp"
            source.write_text("int value;\n")
            entries = [{"directory": str(root), "file": str(source), "arguments": ["clang++"]}] * 3
            exported = root / "fixes.yaml"
            exported.write_text("Diagnostics: []\n")
            completed: set[int] = set()
            visited: list[int] = []

            def unit(
                job: tuple[int, dict[str, object]],
                *_args: object,
                **_kwargs: object,
            ) -> tuple[dict[str, str | list[str]], Path, CompletedProcess[str]]:
                visited.append(job[0])
                return entries[job[0]], exported, CompletedProcess([], 0, "", "")

            with patch("lintmax_cpp.engine.tidy_unit", side_effect=unit), patch("lintmax_cpp.engine.cache_tidy"):
                findings = tidy(
                    Scope(root, {source.name: None}, None),
                    entries,
                    {},
                    root,
                    fix=False,
                    completed=completed,
                    applicable={2},
                )
            assert findings == []
            assert visited == [2]
            assert completed == {2}

    @staticmethod
    def test_generated_diagnostic_notes() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "probe.hpp"
            generated = root / "moc_probe.cpp"
            source.write_text("int first;\nint second;\n")
            generated.write_text("int generated;\n")
            scope = Scope(root, {source.name: [(2, 2)]}, "base")
            entry = {"directory": str(root), "file": str(generated)}
            diagnostic = {
                "DiagnosticName": "clang-diagnostic-lifetime-safety-cross-tu-suggestions",
                "DiagnosticMessage": {"Message": "lifetime", "FilePath": "", "FileOffset": 0},
                "Notes": [{"Message": "param returned here", "FilePath": str(generated), "FileOffset": 0}],
            }
            analysis = TidyAnalysis(scope, fix=False)
            analysis.collect(diagnostic, entry)
            assert analysis.findings == []
            diagnostic["Notes"].append({"Message": "param returned here", "FilePath": str(source), "FileOffset": 0})
            analysis.collect(diagnostic, entry)
            assert analysis.findings == []
            diagnostic["Notes"].append({"Message": "param returned here", "FilePath": str(source), "FileOffset": 11})
            analysis.collect(diagnostic, entry)
            assert len(analysis.findings) == 1
            assert analysis.findings[0].path == source.name
            assert analysis.findings[0].line == 2
            diagnostic["Notes"] = [{"Message": "no location"}]
            with pytest.raises(Failure, match="unattributable diagnostic location"):
                analysis.collect(diagnostic, entry)

    @staticmethod
    def test_context_failures_retain_each_reproduction() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "probe.cpp"
            source.write_text("int value;\n")
            scope = Scope(root, {source.name: None}, None)
            entries = [{"directory": str(root), "file": str(source), "arguments": ["clang++"]}] * 3
            exported = root / "fixes.yaml"
            exported.write_text("Diagnostics: []\n")
            results = [
                (entries[0], exported, Failure("first failure class; reproduction one")),
                (entries[1], exported, Failure("second failure class; reproduction two")),
                (entries[2], exported, CompletedProcess([], 0, "", "")),
            ]
            completed: set[int] = set()
            with (
                patch("lintmax_cpp.engine.tidy_unit", side_effect=lambda job, *_args, **_kwargs: results[job[0]]),
                patch("lintmax_cpp.engine.cache_tidy"),
            ):
                findings = tidy(scope, entries, {}, root, fix=False, completed=completed)
            assert completed == {2}, str((completed, findings))
            assert len(findings) == 2
            assert "reproduction one" in findings[0].message
            assert "reproduction two" in findings[1].message

    @staticmethod
    def test_real_macro_expansion() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "probe.cpp"
            header = root / "macro.hpp"
            header.write_text("#define BAD int *p = nullptr; return *p;\n")
            source.write_text('#include "macro.hpp"\nint f() { BAD }\n')
            exported = root / "fixes.yaml"
            result = compiler_run(
                [
                    tools["clang-tidy"],
                    str(source),
                    "--checks=-*,clang-analyzer-core.NullDereference",
                    f"--export-fixes={exported}",
                    "--",
                    "-std=c++20",
                ],
                root,
            )
            entry = {"directory": str(root), "file": str(source)}
            scope = Scope(root, {source.name: [(1, 1)]}, "base")
            analysis = TidyAnalysis(scope, fix=False)
            assert analysis.consume(entry, exported, result)
            assert analysis.findings == []
            scope.lines[source.name] = [(2, 2)]
            assert analysis.consume(entry, exported, result)
            assert any(item.rule == "clang-analyzer-core.NullDereference" for item in analysis.findings)

    @staticmethod
    def test_macro_expansion_scope() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            header = root / "macro.hpp"
            source = root / "probe.cpp"
            header.write_text("#define BAD value\n")
            source.write_text('#include "macro.hpp"\nBAD\nBAD\n')
            scope = Scope(root, {source.name: [(3, 3)]}, "base")
            entry = {"directory": str(root), "file": str(source)}
            diagnostic = {
                "DiagnosticName": "clang-diagnostic-lifetime-safety-intra-tu-suggestions",
                "DiagnosticMessage": {"Message": "lifetime", "FilePath": "", "FileOffset": 0},
                "Notes": [
                    {"Message": "param returned here", "FilePath": str(source), "FileOffset": 21},
                    {"Message": "expanded from macro 'BAD'", "FilePath": str(header), "FileOffset": 12},
                ],
            }
            analysis = TidyAnalysis(scope, fix=False)
            analysis.collect(diagnostic, entry)
            assert analysis.findings == []
            diagnostic["Notes"][0]["FileOffset"] = 25
            analysis.collect(diagnostic, entry)
            assert len(analysis.findings) == 1
            assert analysis.findings[0].line == 3
            diagnostic["DiagnosticMessage"]["FilePath"] = str(header)
            diagnostic["DiagnosticMessage"]["FileOffset"] = 12
            analysis.collect(diagnostic, entry)
            assert analysis.findings[-1].line == 3
            assert analysis.findings[-1].path == source.name
            diagnostic["DiagnosticMessage"]["FilePath"] = ""
            diagnostic["Notes"] = []
            exported = root / "fixes.yaml"
            exported.write_text(yaml.safe_dump({"Diagnostics": [diagnostic]}))
            assert not analysis.consume(entry, exported, CompletedProcess([], 1, "", ""))
            assert analysis.findings[-1].rule == "failure"
            assert "unattributable diagnostic location" in analysis.findings[-1].message

    @staticmethod
    def test_invalid_diagnostic_does_not_stop_later_contexts() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "probe.cpp"
            source.write_text("int value;\n")
            scope = Scope(root, {source.name: None}, None)
            entry = {"directory": str(root), "file": str(source)}
            exported = root / "fixes.yaml"
            exported.write_text(
                "Diagnostics:\n- DiagnosticName: defect\n  DiagnosticMessage:\n"
                "    Message: defect\n    FilePath: probe.cpp\n    FileOffset: invalid\n",
            )
            analysis = TidyAnalysis(scope, fix=False)
            result = CompletedProcess([], 1, "", "")
            assert not analysis.consume(entry, exported, result)
            assert analysis.findings[-1].rule == "failure"
            exported.write_text(
                "Diagnostics:\n- DiagnosticName: second\n  DiagnosticMessage:\n"
                "    Message: second\n    FilePath: probe.cpp\n    FileOffset: 0\n",
            )
            assert analysis.consume(entry, exported, result)
            assert analysis.findings[-1].rule == "second"
