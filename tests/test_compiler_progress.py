from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, Any, override

import test_cache
from test_engines import installed

from lintmax_cpp.engine import TidyAnalysis
from lintmax_cpp.process import WORK, compiler_run
from lintmax_cpp.scope import Scope

if TYPE_CHECKING:
    from subprocess import CompletedProcess

SOURCE = '#include "changed.h"\nint main() { return bad(); }\n'
ENUM = "enum A { A0 }; enum B { B0 }; int old = A0 | B0;\n"


class CompilerProgressTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(dir=WORK)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tools = installed()
        (self.root / "changed.h").write_text("inline int bad() { int* pointer = nullptr; return *pointer; }\n")
        self.source = self.root / "unit.cpp"
        self.exported = self.root / "report.yaml"
        self.entry: dict[str, Any] = {"file": str(self.source), "directory": str(self.root)}

    def analyze(self, code: str, flags: list[str]) -> tuple[bool, TidyAnalysis, CompletedProcess[str]]:
        self.source.write_text(code)
        result = compiler_run(
            [
                self.tools["clang-tidy"],
                "--quiet",
                "--warnings-as-errors=*",
                "--checks=-*,clang-diagnostic-*,clang-analyzer-core.NullDereference",
                "--header-filter=.*",
                "--export-fixes=" + str(self.exported),
                str(self.source),
                "--",
                "-std=c++2c",
                *flags,
            ],
            self.root,
        )
        analysis = TidyAnalysis(Scope(self.root, {"changed.h": None}, "base"), fix=False)
        return analysis.consume(self.entry, self.exported, result), analysis, result

    def test_specific_unowned_compiler_error_blocks_judged_credit(self) -> None:
        judged, analysis, result = self.analyze(SOURCE, [])
        assert judged
        assert result.returncode == 1
        assert any(finding.rule == "clang-analyzer-core.NullDereference" for finding in analysis.findings)
        judged, analysis, result = self.analyze(SOURCE + ENUM, [])
        assert result.returncode == 1
        assert f"Error while processing {self.source}." in result.stderr
        assert not judged
        assert "Dereference of null pointer" not in result.stdout
        assert any(
            finding.rule == "failure" and "compiler stopped before completing analysis" in finding.message
            for finding in analysis.findings
        )

    def test_pragma_message_cannot_spoof_compiler_abort(self) -> None:
        marker = f"Error while processing {self.source}."
        message = json.dumps("\n" + marker + "\n")
        code = '#include "changed.h"\n#pragma message(' + message + ")\nint main() { return bad(); }\n"
        judged, analysis, result = self.analyze(code, [])
        assert marker in result.stdout
        assert marker not in result.stderr
        assert judged
        assert any(finding.rule == "clang-analyzer-core.NullDereference" for finding in analysis.findings)
        assert all(finding.rule != "failure" for finding in analysis.findings)

    def test_promoted_compiler_warning_keeps_complete_analysis(self) -> None:
        code = '#include "changed.h"\nint main() { int unused; return bad(); }\n'
        judged, analysis, result = self.analyze(code, ["-Wall"])
        assert judged
        assert result.returncode == 1
        assert "Error while processing " not in result.stderr
        assert any(finding.rule == "clang-analyzer-core.NullDereference" for finding in analysis.findings)
        assert all(finding.rule != "failure" for finding in analysis.findings)
        owned = TidyAnalysis(Scope(self.root, {"changed.h": None, "unit.cpp": [(2, 2)]}, "base"), fix=False)
        assert owned.consume(self.entry, self.exported, result)
        assert any(finding.rule == "clang-diagnostic-unused-variable" for finding in owned.findings)

    def test_recoverable_enum_warning_preserves_both_findings(self) -> None:
        judged, analysis, result = self.analyze(SOURCE + ENUM, ["-Wno-error=enum-enum-conversion"])
        assert judged
        assert result.returncode == 1
        assert "Error while processing " not in result.stderr
        assert any(finding.rule == "clang-analyzer-core.NullDereference" for finding in analysis.findings)
        assert all(finding.rule != "failure" for finding in analysis.findings)
        owned = TidyAnalysis(Scope(self.root, {"changed.h": None, "unit.cpp": [(3, 3)]}, "base"), fix=False)
        assert owned.consume(self.entry, self.exported, result)
        assert any(finding.rule == "clang-diagnostic-enum-enum-conversion" for finding in owned.findings)
        assert any(finding.rule == "clang-analyzer-core.NullDereference" for finding in owned.findings)


class CompilerProgressMutationTests(unittest.TestCase):
    @staticmethod
    def test_compiler_progress_controls() -> None:
        assignment = "compiler_failed = tidy_compiler_error(entry, result)"
        cases = (
            (
                "engine.py",
                assignment,
                "compiler_failed = False",
                "test_specific_unowned_compiler_error_blocks_judged_credit",
                "AssertionError",
            ),
            (
                "engine.py",
                assignment,
                (
                    'compiler_failed = any(item["DiagnosticName"].startswith("clang-diagnostic-") '
                    'and item.get("Level") in {"Error", "Fatal"} for item in diagnostics)'
                ),
                "test_promoted_compiler_warning_keeps_complete_analysis",
                "AssertionError",
            ),
            (
                "engine.py",
                "output = result.stderr\n    marker = re.search",
                "output = result.stdout + result.stderr\n    marker = re.search",
                "test_specific_unowned_compiler_error_blocks_judged_credit",
                "AssertionError",
            ),
            (
                "engine.py",
                assignment,
                'compiler_failed = "Error while processing " in result.stdout + result.stderr',
                "test_pragma_message_cannot_spoof_compiler_abort",
                "AssertionError",
            ),
        )
        for case in cases:
            test_cache.CacheMutationTests.assert_cache_mutation(case, pattern="test_compiler_progress.py")
