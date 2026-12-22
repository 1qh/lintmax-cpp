from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest
import test_cache

from lintmax_cpp.gate import Analysis
from lintmax_cpp.process import WORK, Failure
from lintmax_cpp.scope import Scope


class IwyuCoverageCreditTests(unittest.TestCase):
    @staticmethod
    def test_conditional_cpp_headers_remain_applicable() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            for original_only in (False, True):
                header = root / "conditional.h"
                name = "cppcheck" if original_only else "IWYU"
                scope = Scope(root, {header.name: None}, "base")
                analysis = Analysis(scope, {}, root, fix=False, coverage={}, artifacts=root)
                analysis.dependency_rows = [
                    {
                        "context": 0,
                        "language": "c++",
                        "judged": [] if original_only else [str(header)],
                        "tool-judged": {"IWYU": [str(header)] if original_only else [], "cppcheck": []},
                    },
                ]
                analysis.initialize_coverage()
                with patch("lintmax_cpp.gate.applicable_contexts", side_effect=lambda *_: {0}):
                    analysis.tools = {"cppcheck": "cppcheck", "include-what-you-use": "iwyu"}
                    analysis.languages = ["c++"]
                    analysis.resolve_capabilities()
                analysis.unsupported(name, set())
                assert analysis.coverage is not None
                row = analysis.coverage[name]
                assert row["eligible"] == [header.name], row
                assert row["unsupported"] == [], row
                row["failures"] = []
                analysis.judged_native(name, row)
                assert row["judged"] == [], row
                assert any(header.name in item.message for item in analysis.findings)

    @staticmethod
    def test_documented_language_exclusion_remains() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            header = root / "objc.h"
            analysis = Analysis(Scope(root, {header.name: None}, "base"), {}, root, fix=False, coverage={}, artifacts=root)
            analysis.dependency_rows = [
                {
                    "context": 0,
                    "language": "objective-c++",
                    "judged": [str(header)],
                    "tool-judged": {"IWYU": [], "cppcheck": []},
                },
            ]
            analysis.languages = ["objective-c++"]
            analysis.tools = {"cppcheck": "cppcheck", "include-what-you-use": "iwyu"}
            with patch("lintmax_cpp.gate.applicable_contexts", side_effect=lambda *_: set()):
                analysis.resolve_capabilities()
            analysis.initialize_coverage()
            for name in ("IWYU", "cppcheck"):
                analysis.unsupported(name, set())
                assert analysis.coverage is not None
                row = analysis.coverage[name]
                assert row["eligible"] == []
                assert row["unsupported"][0]["languages"] == ["objective-c++"]

    @staticmethod
    def test_tool_inputs_reach_dependency_selection() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            entry = {
                "directory": str(root),
                "file": str(root / "main.cpp"),
                "arguments": ["/usr/bin/c++", "-std=c++2c", "-c", str(root / "main.cpp")],
                "lintmax-iwyu-arguments": ["/usr/bin/c++", "-std=c++17", "-c", str(root / "main.cpp")],
            }
            tools = {"include-what-you-use": "/opt/homebrew/bin/include-what-you-use"}
            scope = Scope(root, {"main.cpp": None}, "base")
            analysis = Analysis(scope, tools, root, fix=False, coverage={}, artifacts=root)
            with (
                patch("lintmax_cpp.gate.database", return_value=[entry]),
                patch("lintmax_cpp.gate.newest_standard", return_value="c++2c"),
                patch("lintmax_cpp.gate.diagnostic_entry", return_value=entry),
                patch("lintmax_cpp.gate.affected", side_effect=Failure("selection reached")) as selected,
                pytest.raises(Failure, match="selection reached"),
            ):
                analysis.prepare_native()
            commands = selected.call_args.args[4]
            assert commands["IWYU"][0][0] == tools["include-what-you-use"]
            assert "-std=c++17" in commands["IWYU"][0]
            assert "-std=c++2c" not in commands["IWYU"][0]
            assert commands["cppcheck"][0][0] == "/usr/bin/c++"
            assert "-std=c++2c" in commands["cppcheck"][0]

    @staticmethod
    def test_applicability_retains_own_inventory_only() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            analysis = Analysis(
                Scope(root, {}, "base"),
                {"cppcheck": "cppcheck", "include-what-you-use": "iwyu"},
                root,
                fix=False,
                coverage={},
                artifacts=root,
            )
            analysis.languages = ["c++", "c++"]
            analysis.dependency_rows = [
                {"context": 0, "judged": ["strict.h"], "tool-judged": {"IWYU": [], "cppcheck": ["strict.h"]}},
                {"context": 1, "judged": [], "tool-judged": {"IWYU": ["original.h"], "cppcheck": []}},
            ]
            with patch("lintmax_cpp.gate.applicable_contexts", side_effect=lambda *_: {0, 1}):
                analysis.resolve_capabilities()
            assert analysis.applicable["IWYU"] == {1}
            assert analysis.applicable["cppcheck"] == {0}

    @staticmethod
    def test_original_inventory_preserves_header_eligibility() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            header = root / "original.h"
            header.write_text("int value;\n")
            analysis = Analysis(Scope(root, {header.name: None}, "base"), {}, root, fix=False, coverage={}, artifacts=root)
            analysis.entries = [{"file": str(root / "main.cpp")}]
            analysis.dependency_rows = [
                {
                    "context": 0,
                    "judged": [],
                    "language": "c++",
                    "tool-judged": {"IWYU": [], "cppcheck": []},
                },
            ]
            analysis.context_totals = dict.fromkeys(analysis.applicable, 1)
            analysis.applicable["IWYU"] = {0}
            analysis.completed["IWYU"] = {0}
            analysis.initialize_coverage()
            analysis.native_coverage()
            analysis.iwyu_dependencies = {0: {str(header)}}
            analysis.finish_coverage()
            assert analysis.coverage is not None
            row = analysis.coverage["IWYU"]
            assert row["eligible"] == [header.name], row
            assert row["unsupported"] == [], row
            assert row["judged"] == [header.name], row

    @staticmethod
    def test_unread_header_never_receives_iwyu_credit() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "main.cpp"
            header = root / "new.h"
            source.write_text("int main() { return 0; }\n")
            header.write_text("int value;\n")
            analysis = Analysis(Scope(root, {header.name: None}, "base"), {}, root, fix=False, coverage={}, artifacts=root)
            analysis.dependency_rows = [
                {
                    "context": 0,
                    "judged": [str(header)],
                    "tool-judged": {"IWYU": [str(header)], "cppcheck": [str(header)]},
                },
            ]
            analysis.applicable["IWYU"] = {0}
            analysis.completed["IWYU"] = {0}
            analysis.iwyu_dependencies = {0: {str(source)}}
            missing = {"eligible": [header.name], "failures": []}
            analysis.judged_native("IWYU", missing)
            assert missing["judged"] == []
            assert any("incomplete analysis coverage: new.h" in item.message for item in analysis.findings)
            analysis.findings.clear()
            analysis.iwyu_dependencies[0].add(str(header))
            present = {"eligible": [header.name], "failures": []}
            analysis.judged_native("IWYU", present)
            assert present["judged"] == [header.name]
            assert analysis.findings == []


class IwyuCoverageCreditMutationTests(unittest.TestCase):
    @staticmethod
    def test_conditional_language_exclusion_defect_is_detected() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "gate.py",
                "if contexts and not contexts & self.language_applicable[name]:",
                "if contexts:",
                "test_conditional_cpp_headers_remain_applicable",
                "AssertionError",
            ),
            pattern="test_iwyu_coverage_credit.py",
        )

    @staticmethod
    def test_tool_inventory_eligibility_defect_is_detected() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "gate.py",
                'if row["tool-judged"][name]',
                'if row["judged"]',
                "test_applicability_retains_own_inventory_only",
                "AssertionError",
            ),
            pattern="test_iwyu_coverage_credit.py",
        )

    @staticmethod
    def test_original_inventory_eligibility_defect_is_detected() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "gate.py",
                'self.coverage[name]["context_indices"] = indices',
                'self.coverage[name]["context_indices"] = indices\n            self.coverage[name]["eligible"] = []',
                "test_original_inventory_preserves_header_eligibility",
                "AssertionError",
            ),
            pattern="test_iwyu_coverage_credit.py",
        )

    @staticmethod
    def test_strict_dependency_credit_defect_is_detected() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "gate.py",
                'self.iwyu_dependencies.get(dependency["context"], set())',
                'dependency["judged"]',
                "test_unread_header_never_receives_iwyu_credit",
                "AssertionError",
            ),
            pattern="test_iwyu_coverage_credit.py",
        )
