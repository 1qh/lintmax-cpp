from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from typing_extensions import override

import lintmax_cpp
from lintmax_cpp.cache import cache_root
from lintmax_cpp.dependencies import affected
from lintmax_cpp.engine import diagnostic_entry, tidy
from lintmax_cpp.includes import cached_reports, compare_reports, compiler_args, suggestions
from lintmax_cpp.process import WORK, Failure, compiler_require, compiler_run
from lintmax_cpp.scope import Scope
from lintmax_cpp.toolchain import ensure_latest


class IwyuDiagnosticsTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="iwyu-diagnostics-", dir=WORK)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tools = ensure_latest()
        self.source = self.root / "probe.cpp"
        (self.root / "public.hpp").write_text("struct Public {};\n")
        (self.root / "provider.hpp").write_text('#include "public.hpp"\n')
        self.source.write_text(
            '#include "provider.hpp"\n'
            "enum Text { text = 1 };\n"
            "enum Alignment { alignment = 2 };\n"
            "int flags() { return text | alignment; }\n"
            "Public value;\n",
        )
        self.original: dict[str, Any] = {
            "directory": str(self.root),
            "file": str(self.source),
            "arguments": [self.tools["clang++"], "-std=gnu++17", "-Wall", "-c", str(self.source)],
        }

    def test_upstream_enum_requires_complete_replay(self) -> None:
        entry = diagnostic_entry(self.original, "c++2c")
        scope = Scope(self.root, {self.source.name: [(5, 5)]}, "base")
        completed: set[int] = set()
        findings = tidy(scope, [entry], self.tools, self.root, fix=False, completed=completed)
        assert completed == {0}, findings
        assert any(item.line == 5 for item in findings)
        assert not any(item.rule == "failure" for item in findings)
        scope.lines[self.source.name] = [(4, 5)]
        completed.clear()
        findings = tidy(scope, [entry], self.tools, self.root, fix=False, completed=completed)
        assert not completed
        assert any(item.rule == "clang-diagnostic-enum-enum-conversion" for item in findings)

    def test_project_standard_preserves_include_findings(self) -> None:
        entry = diagnostic_entry(self.original, "c++2c")
        compiler_require([*self.original["arguments"], "-fsyntax-only"], self.root)
        strict = compiler_run(
            [
                self.tools["clang++"],
                "-fsyntax-only",
                *compiler_args({**entry, "lintmax-iwyu-arguments": entry["arguments"]}),
            ],
            self.root,
        )
        assert strict.returncode != 0
        assert "invalid bitwise operation" in strict.stderr
        reports = suggestions(entry, self.tools["include-what-you-use"], [])
        assert ("add", 0, '#include "public.hpp"') in reports[str(self.source)]
        saved = self.root / "probe.saved"
        shutil.copyfile(self.source, saved)
        self.source.write_text(self.source.read_text().replace('"provider.hpp"', '"public.hpp"'))
        try:
            assert suggestions(entry, self.tools["include-what-you-use"], []) == {}
        finally:
            shutil.copyfile(saved, self.source)
        assert ("add", 0, '#include "public.hpp"') in suggestions(entry, self.tools["include-what-you-use"], [])[
            str(self.source)
        ]

    def test_original_warning_policy_survives(self) -> None:
        flags = ["-Werror", "-Wno-unused-variable", "-Werror=return-type", "-fdiagnostics-show-option", "-w"]
        self.original["arguments"].extend(flags)
        arguments = compiler_args(diagnostic_entry(self.original, "c++2c"))
        assert arguments == ["--no-default-config", "-std=gnu++17", "-Wall", str(self.source), *flags]
        self.source.write_text("int value() {}\n")
        self.original["arguments"] = [self.tools["clang++"], "-std=gnu++17", "-Werror=return-type", str(self.source)]
        with pytest.raises(Failure, match="IWYU analysis blocked"):
            suggestions(diagnostic_entry(self.original, "c++2c"), self.tools["include-what-you-use"], [])

    def test_baseline_uses_original_paths_and_standard(self) -> None:
        baseline = self.root / "base"
        baseline.mkdir()
        for name in ("public.hpp", "provider.hpp", "probe.cpp"):
            shutil.copyfile(self.root / name, baseline / name)
        self.original["arguments"].extend(["-I", str(self.root)])
        entry = diagnostic_entry(self.original, "c++2c")
        scope = Scope(self.root, {"probe.cpp": [(1, 5)]}, "fixture-base")
        with patch("lintmax_cpp.includes.prepare_baseline"):
            report, old = compare_reports(scope, entry, self.tools["include-what-you-use"], [], baseline)
        assert ("add", 0, '#include "public.hpp"') in report[str(self.source)]
        assert str(baseline / "probe.cpp") in old
        assert ("add", 0, '#include "public.hpp"') in old[str(baseline / "probe.cpp")]

    def test_semantic_errors_still_block_analysis(self) -> None:
        self.source.write_text("Unknown value;\n")
        with pytest.raises(Failure, match="IWYU analysis blocked"):
            suggestions(diagnostic_entry(self.original, "c++2c"), self.tools["include-what-you-use"], [])

    def test_dependency_scanner_receives_only_compilation_fields(self) -> None:
        entry = diagnostic_entry(self.original, "c++2c")
        entry["lintmax-future"] = {"nested": [1]}
        scope = Scope(self.root, {"probe.cpp": None}, None)
        selected, covered = affected(scope, [entry], self.tools, self.root, {})
        assert selected == [entry]
        assert covered == {str(self.source)}
        assert "lintmax-iwyu-arguments" in selected[0]
        commands = json.loads((self.root / "dependency-commands.json").read_text())
        assert all(not key.startswith("lintmax-") for command in commands for key in command)

    def test_cache_hashes_headers_from_project_standard(self) -> None:
        legacy = self.root / "legacy.hpp"
        legacy.write_text("struct Legacy {};\n")
        (self.root / "modern.hpp").write_text("struct Modern {};\n")
        self.source.write_text(
            '#if __cplusplus < 202002L\n#include "legacy.hpp"\n#else\n#include "modern.hpp"\n#endif\n',
        )
        entry = diagnostic_entry(self.original, "c++2c")
        entry["lintmax-cache"] = {"identity": "fixture-modern-inputs", "root": str(cache_root(self.root))}
        scope = Scope(self.root, {"probe.cpp": None}, None)
        saved = self.root / "legacy.saved"
        shutil.copyfile(legacy, saved)
        with patch("lintmax_cpp.includes.run", wraps=compiler_run) as native:
            first = cached_reports(scope, entry, self.tools["include-what-you-use"], [], self.root / "base")
            assert native.call_count == 1
            assert cached_reports(scope, entry, self.tools["include-what-you-use"], [], self.root / "base") == first
            assert native.call_count == 1
            legacy.write_text("struct Legacy {}; Unknown value;\n")
            with pytest.raises(Failure, match="IWYU analysis blocked"):
                cached_reports(scope, entry, self.tools["include-what-you-use"], [], self.root / "base")
            assert native.call_count == 2
            shutil.copyfile(saved, legacy)
            assert cached_reports(scope, entry, self.tools["include-what-you-use"], [], self.root / "base") == first
            assert native.call_count == 2


class IwyuDiagnosticsMutationTests(unittest.TestCase):
    @staticmethod
    def test_diagnostic_guards_reject_source_mutations() -> None:
        cases = {
            "scanner": (
                "dependencies.py",
                '**{key: value for key, value in entry.items() if not key.startswith("lintmax-")},',
                "**entry,",
                "test_dependency_scanner_receives_only_compilation_fields",
            ),
            "standard": (
                "includes.py",
                'entry.get("lintmax-iwyu-arguments", entry["arguments"])',
                'entry["arguments"]',
                "test_project_standard_preserves_include_findings",
            ),
            "warnings": (
                "includes.py",
                "return original[1:]",
                'return [argument for argument in original[1:] if argument != "-Werror"]',
                "test_original_warning_policy_survives",
            ),
            "baseline": (
                "includes.py",
                '("arguments", "lintmax-iwyu-arguments")',
                '("arguments",)',
                "test_baseline_uses_original_paths_and_standard",
            ),
            "dependencies": (
                "includes.py",
                "                {path: value[0] for path, value in fingerprints.items()},",
                "                {path: path for path in fingerprints},",
                "test_cache_hashes_headers_from_project_standard",
            ),
        }
        artifacts = Path(tempfile.mkdtemp(prefix="run9-mutations-", dir=WORK))
        for name, (module, before, after, test) in cases.items():
            with tempfile.TemporaryDirectory(prefix="iwyu-source-", dir=WORK) as temporary:
                source = Path(temporary) / "lintmax_cpp"
                shutil.copytree(Path(lintmax_cpp.__file__).parent, source, ignore=shutil.ignore_patterns("__pycache__"))
                path = source / module
                original = path.read_text()
                assert before in original
                saved = Path(temporary) / "source.saved"
                shutil.copyfile(path, saved)
                path.write_text(original.replace(before, after))
                for phase in ("red", "restored"):
                    if phase == "restored":
                        shutil.copyfile(saved, path)
                        shutil.rmtree(source / "__pycache__", ignore_errors=True)
                    log = artifacts / f"{name}-{phase}.log"
                    with log.open("w") as output:
                        result = subprocess.run(
                            [
                                sys.executable,
                                "-m",
                                "unittest",
                                "discover",
                                "-s",
                                "tests",
                                "-p",
                                "test_iwyu_diagnostics.py",
                                "-k",
                                test,
                                "-v",
                            ],
                            cwd=Path(__file__).resolve().parents[1],
                            env=dict(os.environ, PYTHONPATH=temporary),
                            stdout=output,
                            stderr=subprocess.STDOUT,
                            timeout=120,
                            check=False,
                        )
                    text = log.read_text()
                    assert "Ran 1 test in " in text, str(log)
                    assert "skipped" not in text.lower(), str(log)
                    if phase == "red":
                        assert result.returncode == 1, str(log)
                        assert any(
                            token in text
                            for token in (
                                "AssertionError",
                                "IWYU analysis blocked",
                                "DID NOT RAISE",
                                "Expected string as value",
                            )
                        ), str(log)
                    else:
                        assert result.returncode == 0, str(log)
                        assert text.endswith("\nOK\n"), str(log)
