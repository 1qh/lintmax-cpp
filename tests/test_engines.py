from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from functools import cache, partial
from pathlib import Path
from subprocess import CompletedProcess
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import patch

import pytest
from typing_extensions import override

from lintmax_cpp.cli import main
from lintmax_cpp.dependencies import affected
from lintmax_cpp.dependencies import require as scan_require
from lintmax_cpp.engine import (
    POLICY_FAMILIES,
    TIDY_CONFIG,
    TOOL_LANGUAGE_LIMITS,
    Finding,
    applicable_contexts,
    cppcheck,
    cppcheck_batch,
    database,
    diagnostic_entry,
    format_file,
    newest_standard,
    qml_compiler_exception,
    qml_imports,
    qmllint,
    suppressions,
    tidy,
    tidy_config,
    tidy_unit,
)
from lintmax_cpp.engine import run as engine_run
from lintmax_cpp.gate import Analysis, analyze, attempt, gate
from lintmax_cpp.includes import compare_reports, includes
from lintmax_cpp.preprocess import cached_source
from lintmax_cpp.process import WORK, Failure, compiler_run, require
from lintmax_cpp.scope import Scope, discover, source_state
from lintmax_cpp.toolchain import ensure_latest, qml_categories, tool_version

if TYPE_CHECKING:
    from collections.abc import Callable


@cache
def installed() -> dict[str, str]:
    return ensure_latest()


class _EngineFixture(unittest.TestCase):
    @classmethod
    @override
    def setUpClass(cls) -> None:
        cls.tools = installed()

    @override
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="lintmax-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "main.cpp"
        self.source.write_text("auto main() -> int\n{\n    return 0;\n}\n")
        self.qml = self.root / "Probe.qml"
        self.qml.write_text("import QtQuick\n\nItem {\n}\n")
        self.scope = Scope(self.root, {"main.cpp": None, "Probe.qml": None}, None)
        self.build = self.root / "build"
        project = self.root / "CMakeLists.txt"
        project.write_text(
            (
                "cmake_minimum_required(VERSION 3.22)\nproject(probe LANGUAGES CXX)\n"
                "set(CMAKE_EXPORT_COMPILE_COMMANDS ON)\nadd_executable(probe main.cpp)\n"
            ),
        )
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build), "-G", "Ninja"], self.root)
        self.entries = json.loads((self.build / "compile_commands.json").read_text())

        for entry in self.entries:
            entry["arguments"] = entry.get("arguments") or shlex.split(entry["command"])
        self.standard = newest_standard(self.entries[0]["arguments"][0], self.root)
        self.entries = [diagnostic_entry(entry, self.standard) for entry in self.entries]

    def control(self, tool: str, path: Path, defect: str, check: Callable[[], list[Finding]]) -> None:
        saved = self.root / (path.name + ".saved")
        shutil.copyfile(path, saved)
        assert check() == [], f"{tool}: initial green"
        path.write_text(defect, encoding="utf-8")
        try:
            red = check()
            assert red, f"{tool}: planted defect must fail"
            assert any(finding.tool == tool for finding in red), str(red)
        finally:
            shutil.copyfile(saved, path)
        assert check() == [], f"{tool}: restored green"
        sys.stdout.write(f"{tool}: red -> restore by copy -> green" + "\n")
        sys.stdout.flush()


class FormattingTests(_EngineFixture):
    def test_clang_format(self) -> None:
        self.control(
            "clang-format",
            self.source,
            "int main(){return 0;}\n",
            lambda: format_file(self.scope, "main.cpp", self.tools, fix=False),
        )

    def test_real_native_concurrency_uses_shared_budget(self) -> None:

        project = self.root / "CMakeLists.txt"
        project.write_text(
            project.read_text()
            + "add_executable(second main.cpp)\ntarget_compile_definitions(second PRIVATE PROBE_CONTEXT=1)\n",
        )
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        (self.root / ".gitignore").write_text("build/\n*.saved\n")
        require(["git", "init", "--quiet"], self.root)
        require(["git", "add", "--", ".gitignore", "main.cpp", "Probe.qml", "CMakeLists.txt"], self.root)
        for cpus in (1, 2, 10):
            self._assert_native_budget(cpus)
        sys.stdout.write(
            (
                "Native budget: real engines cover every context on 1, 2, and 10 CPUs; combined workers "
                "never exceed the CPU budget\n"
            ),
        )
        sys.stdout.flush()

    def _assert_native_budget(self, cpus: int) -> None:
        shutil.rmtree(self.root / ".work/lintmax-cpp/cache", ignore_errors=True)
        pools = {"stages": [], "contexts": []}
        scanner = []
        cppcheck_jobs = []

        def context_pool(*, max_workers: int) -> ThreadPoolExecutor:
            pools["contexts"].append(max_workers)
            return ThreadPoolExecutor(max_workers=max_workers)

        def stage_pool(*, max_workers: int) -> ThreadPoolExecutor:
            pools["stages"].append(max_workers)
            return ThreadPoolExecutor(max_workers=max_workers)

        def scanned(arguments: list[str], cwd: Path, data: str | None = None, timeout: int = 600) -> str:
            if arguments[0] == self.tools["clang-scan-deps"]:
                scanner.append(int(arguments[arguments.index("-j") + 1]))
            return scan_require(arguments, cwd, data, timeout)

        def executed(
            arguments: list[str],
            cwd: Path,
            data: str | None = None,
            timeout: int = 600,
            env: dict[str, str] | None = None,
        ) -> CompletedProcess[str]:
            if arguments[0] == self.tools["cppcheck"]:
                cppcheck_jobs.extend(int(argument[2:]) for argument in arguments if argument.startswith("-j"))
            return engine_run(arguments, cwd, data, timeout, env)

        with (
            self.subTest(cpus=cpus),
            patch("lintmax_cpp.parallel.os.cpu_count", return_value=cpus),
            patch("lintmax_cpp.engine.ThreadPoolExecutor", side_effect=context_pool),
            patch("lintmax_cpp.includes.ThreadPoolExecutor", side_effect=context_pool),
            patch("lintmax_cpp.gate.ThreadPoolExecutor", side_effect=stage_pool),
            patch("lintmax_cpp.dependencies.require", side_effect=scanned),
            patch("lintmax_cpp.engine.run", side_effect=executed),
        ):
            coverage = {}
            findings, counts = gate(self.root, None, None, self.build, self.tools, fix=False, coverage=coverage)
            assert findings == []
            assert all(count == 0 for count in counts.values())
            assert pools["stages"]
            assert pools["contexts"]
            assert max(pools["stages"]) * max(pools["contexts"]) <= cpus, "native worker budget exceeded"
            assert scanner
            assert all(count <= cpus for count in scanner), "scanner worker budget exceeded"
            assert cppcheck_jobs
            assert max(pools["stages"]) * max(cppcheck_jobs) <= cpus, "native worker budget exceeded"
            for name in ("clang-tidy", "cppcheck", "IWYU"):
                assert coverage[name]["completed_context_count"] == 2, name
                assert coverage[name]["judged_count"] == 1, name

    def test_full_gate_readonly_fix_and_coverage(self) -> None:
        (self.root / ".gitignore").write_text("build/\n*.saved\n")
        require(["git", "init", "--quiet"], self.root)
        require(["git", "add", "--", ".gitignore", "main.cpp", "Probe.qml", "CMakeLists.txt"], self.root)
        saved = self.root / "gate.saved"
        shutil.copyfile(self.source, saved)
        self.source.write_text("auto main()->int{return 0;}\n")
        red = self.source.read_bytes()
        coverage = {}
        artifact_root = self.build / "snapshot"
        passes: list[Path] = []
        run = Analysis.run

        def capture(analysis: Analysis) -> list[Finding]:
            result = run(analysis)
            if not passes:
                shutil.copytree(analysis.artifacts, artifact_root)
            passes.append(analysis.artifacts)
            return result

        with patch.object(Analysis, "run", capture):
            findings, counts = gate(self.root, None, None, self.build, self.tools, fix=False, coverage=coverage)
        format_count = counts["clang-format"]
        assert format_count is not None, str(findings)
        assert format_count > 0, str(findings)
        record = Path(coverage["clang-format"]["artifacts"]) / "failures.json"
        assert json.loads(record.read_text()) == [finding.__dict__ for finding in findings]
        assert self.source.read_bytes() == red
        for name in ("clang-tidy", "cppcheck", "IWYU", "clang-format", "qmllint", "qmlformat"):
            assert coverage[name]["judged_count"] == coverage[name]["eligible_count"], name
            assert coverage[name]["eligible_count"] == 1, name
        assert coverage["upstream-style"]["judged_count"] == 0
        original_manifest = (artifact_root / "compilation-coverage.json").read_bytes()
        assert (artifact_root / "tidy-unit-0/output.log").is_file()
        assert (artifact_root / "cppcheck.stderr.xml").is_file()
        for name in ("clang-tidy", "cppcheck", "IWYU"):
            stage = json.loads((artifact_root / f"stage-{name}.json").read_text())
            assert stage["completed_contexts"] == [0], name
        with patch.object(Analysis, "run", capture):
            findings, counts = gate(self.root, None, None, self.build, self.tools, fix=True, coverage=coverage)
        assert len(set(passes)) == 3
        assert not any(path.exists() for path in passes)
        assert record.is_file()
        assert findings == []
        assert self.source.read_bytes() == saved.read_bytes()
        assert "artifacts" not in coverage["clang-tidy"]
        assert (artifact_root / "compilation-coverage.json").read_bytes() == original_manifest
        output = io.StringIO()
        errors = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main(["check", str(self.root), "--build", str(self.build)])
        assert code == 0, errors.getvalue()
        assert output.getvalue() == "ok\n"
        self.assert_gate_output(errors.getvalue())
        sys.stdout.write(
            ("full gate: format defect red; check read-only; fix restores green; CLI prints one ok; coverage complete\n"),
        )
        sys.stdout.flush()

    def assert_gate_output(self, errors: str) -> None:
        expected = json.loads((WORK / "cache/toolchain.json").read_text())
        upstream = json.loads((WORK / "cache/upstream.json").read_text())
        lag = [
            f"{name} installer {version}; upstream {upstream[name]}"
            for name, version in sorted(expected.items())
            if tuple(map(int, upstream[name].split("."))) > tuple(map(int, version.split(".")))
        ]
        kept = len(list((self.root / ".work/lintmax-cpp/cache").rglob("result.json")))
        assert kept > 0
        assert errors == (
            ("lintmax-cpp: info: Homebrew release lag: " + " | ".join(lag) + "\n" if lag else "")
            + f"cache: {kept} entries kept, 0 entries evicted, 0 bytes freed\n"
        )

    def test_source_changes_invalidate_every_count(self) -> None:

        (self.root / ".gitignore").write_text("build/\n*.saved\n")
        require(["git", "init", "--quiet"], self.root)
        require(["git", "add", "--", ".gitignore", "CMakeLists.txt", "main.cpp", "Probe.qml"], self.root)
        require(
            [
                "git",
                "-c",
                "user.name=lintmax-cpp",
                "-c",
                "user.email=lintmax-cpp@localhost",
                "commit",
                "--quiet",
                "-m",
                "baseline",
            ],
            self.root,
        )
        baseline = require(["git", "rev-parse", "HEAD"], self.root).strip()
        saved = self.root / "source-version.saved"
        shutil.copyfile(self.source, saved)

        def change(*arguments: object, commit: bool, **keywords: object) -> list[Finding]:
            result = cast("Callable[..., list[Finding]]", analyze)(*arguments, **keywords)
            self.source.write_text(self.source.read_text().replace("return 0", "return 1"))
            if commit:
                require(["git", "add", "--", "main.cpp"], self.root)
                require(
                    [
                        "git",
                        "-c",
                        "user.name=lintmax-cpp",
                        "-c",
                        "user.email=lintmax-cpp@localhost",
                        "commit",
                        "--quiet",
                        "-m",
                        "concurrent source change",
                    ],
                    self.root,
                )
            return result

        coverage = {}
        for commit in (False, True):
            try:
                with patch("lintmax_cpp.gate.analyze", side_effect=partial(change, commit=commit)):
                    findings, counts = gate(self.root, None, None, self.build, self.tools, fix=False, coverage=coverage)
                assert all(count is None for count in counts.values()), str(counts)
                assert all(not row["source_stable"] for row in coverage.values())
                assert all("source changed during analysis" in finding.message for finding in findings), str(findings)
            finally:
                require(["git", "reset", "--mixed", baseline], self.root)
                shutil.copyfile(saved, self.source)
        findings, counts = gate(self.root, None, None, self.build, self.tools, fix=False, coverage=coverage)
        assert findings == []
        assert all(count == 0 for count in counts.values()), str(counts)
        sys.stdout.write(
            ("source version: concurrent edit and commit invalidate all counts; copy restoration returns green\n"),
        )
        sys.stdout.flush()

    def test_source_state_includes_untracked_inputs(self) -> None:

        require(["git", "init", "--quiet"], self.root)
        saved = self.root / "untracked.saved"
        shutil.copyfile(self.source, saved)
        baseline = source_state(self.root)
        self.source.write_text(self.source.read_text().replace("return 0", "return 1"))
        try:
            assert source_state(self.root) != baseline
        finally:
            shutil.copyfile(saved, self.source)
        assert source_state(self.root) == baseline

    def test_work_artifacts_never_enter_source_scope(self) -> None:
        (self.root / ".gitignore").write_text("build/\n*.saved\n")
        require(["git", "init", "--quiet"], self.root)
        require(["git", "add", "--", ".gitignore", "CMakeLists.txt", "main.cpp", "Probe.qml"], self.root)
        work = self.root / ".work"
        generated = work / "analysis-old/unit.cpp"
        generated.parent.mkdir(parents=True)
        generated.write_text("#error retained native artifact\n")
        with patch("lintmax_cpp.scope.WORK", work), patch("lintmax_cpp.gate.WORK", work):
            scope = discover(self.root, None, None)
            assert scope.files({".cpp"}) == ["main.cpp"]
            findings, counts = gate(self.root, None, None, self.build, self.tools, fix=False)
            assert findings == []
            assert all(count == 0 for count in counts.values()), str(counts)
            require(["git", "add", "--", ".work/analysis-old/unit.cpp"], self.root)
            try:
                with pytest.raises(Failure) as error:
                    discover(self.root, None, None)
                assert "artifact root overlaps tracked source" in str(error.value)
            finally:
                require(["git", "rm", "--cached", "--", ".work/analysis-old/unit.cpp"], self.root)
            assert discover(self.root, None, None).files({".cpp"}) == ["main.cpp"]
        sys.stdout.write(
            (
                "artifact scope: retained source stays outside scope; tracked source collision red; index "
                "restoration green\n"
            ),
        )
        sys.stdout.flush()

    def test_fix_refreshes_changed_line_spans(self) -> None:
        (self.root / ".gitignore").write_text("build/\n*.saved\n")
        self.source.write_text("int *upstream = 0;\nauto main() -> int\n{\n    return 0;\n}\n")
        require(["git", "init", "--quiet"], self.root)
        require(["git", "add", "--", ".gitignore", "main.cpp", "Probe.qml", "CMakeLists.txt"], self.root)
        require(
            [
                "git",
                "-c",
                "user.name=lintmax-cpp",
                "-c",
                "user.email=lintmax-cpp@localhost",
                "commit",
                "--quiet",
                "-m",
                "baseline",
            ],
            self.root,
        )
        self.source.write_text("int *upstream = 0;\nauto main() -> int { typedef int Count; return Count{0}; }\n")
        findings, _ = gate(self.root, "HEAD", None, self.build, self.tools, fix=True)
        assert "using Count = int;" in self.source.read_text(), str(findings)
        assert self.source.read_text().splitlines()[0] == "int *upstream = 0;"
        assert not any(finding.rule == "failure" for finding in findings), str(findings)
        sys.stdout.write(
            ("fix scope: formatting expands changed lines; tidy fixes the new span; upstream line remains exact\n"),
        )
        sys.stdout.flush()

    def test_fix_formats_tidy_replacements(self) -> None:
        (self.root / ".gitignore").write_text("build/\n*.saved\n")
        require(["git", "init", "--quiet"], self.root)
        require(["git", "add", "--", ".gitignore", "main.cpp", "Probe.qml", "CMakeLists.txt"], self.root)
        name = "helper" + "x" * 104
        self.source.write_text(f"int {name}() {{ return 0; }}\nint main() {{ return 0; }}\n")
        gate(self.root, None, None, self.build, self.tools, fix=True)
        assert "-> int" in self.source.read_text()
        assert format_file(self.scope, "main.cpp", self.tools, fix=False) == []
        sys.stdout.write(
            ("fix formatting: tidy expands a signature past 123 columns; final formatter restores normal form\n"),
        )
        sys.stdout.flush()

    def test_clang_tidy(self) -> None:
        self.control(
            "clang-tidy",
            self.source,
            "int main() { int *pointer = 0; return pointer == 0; }\n",
            lambda: tidy(self.scope, self.entries, self.tools, self.build, fix=False),
        )

    def test_upstream_warnings_cannot_hide_changed_defect(self) -> None:
        prefix = "#warning upstream diagnostic\n" * 30
        self.source.write_text(prefix + "auto main() -> int { return 0; }\n")
        self.scope.lines = {"main.cpp": [(31, 31)]}
        saved = self.root / "warnings.saved"
        shutil.copyfile(self.source, saved)
        assert tidy(self.scope, self.entries, self.tools, self.build, fix=False) == []
        self.source.write_text(prefix + "auto main() -> int { int* pointer = 0; return pointer == 0; }\n")
        try:
            findings = tidy(self.scope, self.entries, self.tools, self.build, fix=False)
            assert any(f.rule == "modernize-use-nullptr" and f.line == 31 for f in findings), str(findings)
        finally:
            shutil.copyfile(saved, self.source)
        assert tidy(self.scope, self.entries, self.tools, self.build, fix=False) == []
        sys.stdout.write(
            ("diagnostic limit: 30 upstream warnings cannot hide changed nullptr defect; copy restore green\n"),
        )
        sys.stdout.flush()

    def test_policy_inventory(self) -> None:
        inventory = require([self.tools["clang-tidy"], "--list-checks", f"--config={TIDY_CONFIG}"], self.root)
        assert "bugprone-use-after-move" in inventory
        assert "modernize-use-trailing-return-type" in inventory
        for family in POLICY_FAMILIES:
            assert not any(line.strip().startswith(family + "-") for line in inventory.splitlines()), family

    def test_textual_pch(self) -> None:
        project = self.root / "CMakeLists.txt"
        project.write_text(project.read_text() + "target_precompile_headers(probe PRIVATE <vector>)\n")
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)

        entry = next(
            item
            for item in json.loads((self.build / "compile_commands.json").read_text())
            if item["file"] == str(self.source)
        )
        entry["arguments"] = shlex.split(entry["command"])
        original = dict(entry)
        assert tidy(self.scope, [original], self.tools, self.build, fix=False)
        entry = diagnostic_entry(entry, self.standard)
        assert tidy(self.scope, [entry], self.tools, self.build, fix=False) == []
        sys.stdout.write("PCH: missing binary red -> textual header green\n")
        sys.stdout.flush()


class CppcheckTests(_EngineFixture):
    def test_cppcheck_receives_cmake_forced_include(self) -> None:
        header = self.root / "forced.h"
        header.write_text("#define FORCED_VALUE 0\n")
        self.source.write_text(
            (
                "#if !defined(FORCED_VALUE)\n#error missing CMake forced include\n#endif\nauto main() -> "
                "int { return FORCED_VALUE; }\n"
            ),
        )
        project = self.root / "CMakeLists.txt"
        project.write_text(project.read_text() + "target_precompile_headers(probe PRIVATE forced.h)\n")
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        entries = [
            diagnostic_entry(entry, self.standard)
            for entry in database(self.scope, self.build)
            if entry["file"] == str(self.source)
        ]
        assert cppcheck(self.scope, entries, self.tools, self.build) == []
        saved = self.root / "forced.saved"
        shutil.copyfile(header, saved)
        header.write_text("#error invalid forced header\n")
        try:
            assert cppcheck(self.scope, entries, self.tools, self.build)
        finally:
            shutil.copyfile(saved, header)
        assert cppcheck(self.scope, entries, self.tools, self.build) == []
        sys.stdout.write("Cppcheck PCH: required header green; header error red -> copy restore green\n")
        sys.stdout.flush()

    def test_cppcheck_no_configuration_is_not_coverage(self) -> None:

        for identifier in ("noValidConfiguration", "internalAstError", "checkersReport"):
            location = "" if identifier == "checkersReport" else '<location file="upstream.h" line="1"/>'
            message = (
                "Active checkers: There was critical errors" if identifier == "checkersReport" else "No working analysis"
            )
            report = (
                '<results version="2"><cppcheck version="2.22.0"/><errors>'
                f'<error id="{identifier}" severity="information" msg="{message}">'
                f"{location}</error></errors></results>"
            )
            completed = set()
            with patch("lintmax_cpp.engine.run", return_value=CompletedProcess([], 0, "", report)):
                findings = cppcheck(self.scope, self.entries, self.tools, self.build, completed=completed)
            assert completed == set(), identifier
            assert any(finding.rule == "failure" for finding in findings), identifier
        assert cppcheck(self.scope, self.entries, self.tools, self.build, completed=completed) == []
        assert completed == {0}
        sys.stdout.write("Cppcheck coverage: no valid configuration red; restored real engine green\n")
        sys.stdout.flush()

    def test_cppcheck_failed_context_preserves_other_coverage(self) -> None:
        other = self.root / "other.cpp"
        other.write_text("auto other() -> int { return 0; }\n")
        project = self.root / "CMakeLists.txt"
        project.write_text(project.read_text() + "add_library(other OBJECT other.cpp)\n")
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        self.scope.lines["other.cpp"] = None
        entries = [diagnostic_entry(entry, self.standard) for entry in database(self.scope, self.build)]
        saved = self.root / "cppcheck-context.saved"
        shutil.copyfile(self.source, saved)
        self.source.write_text("#error invalid CMake context\n")
        completed: set[int] = set()
        try:
            findings = cppcheck(self.scope, entries, self.tools, self.build, completed=completed)
            assert any(finding.rule == "failure" for finding in findings), str(findings)
            assert completed == {index for index, entry in enumerate(entries) if entry["file"] == str(other)}
            manifests = [json.loads(path.read_text()) for path in self.build.glob("cppcheck-unit-*/coverage.json")]
            assert len(manifests) == 2
            assert sum(manifest["completed"] for manifest in manifests) == 1
        finally:
            shutil.copyfile(saved, self.source)
        completed.clear()
        assert not any(
            finding.rule == "failure"
            for finding in cppcheck(self.scope, entries, self.tools, self.build, completed=completed)
        )
        assert completed == set(range(len(entries)))
        sys.stdout.write("Cppcheck contexts: invalid unit red; valid sibling retains coverage; copy restore green\n")
        sys.stdout.flush()

    def test_cppcheck_uses_compiler_features_and_library_models(self) -> None:

        self.source.write_text(
            (
                "#include <memory>\n#if __has_cpp_attribute(fallthrough)\nauto main() -> int { auto value "
                "= std::make_unique<int>(0); return *value; }\n#else\n#error compiler attribute "
                "unavailable\n#endif\n"
            ),
        )
        native = cppcheck_batch(self.scope, self.entries, self.tools, self.build)
        assert any(finding.rule == "failure" for finding in native), str(native)
        self.control(
            "cppcheck",
            self.source,
            (
                "#include <memory>\n#if __has_cpp_attribute(fallthrough)\nauto main() -> int { int* value "
                "= nullptr; return *value; }\n#else\n#error compiler attribute unavailable\n#endif\n"
            ),
            lambda: cppcheck(self.scope, self.entries, self.tools, self.build),
        )
        sys.stdout.write(
            ("Cppcheck frontend: native builtin failure red; real compiler preprocessing and standard model green\n"),
        )
        sys.stdout.flush()

    def test_cppcheck_qt_macro_models_complete(self) -> None:
        project = self.root / "CMakeLists.txt"
        project.write_text(
            project.read_text()
            + "find_package(Qt6 REQUIRED COMPONENTS Core)\ntarget_link_libraries(probe PRIVATE Qt6::Core)\n",
        )
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        entries = [diagnostic_entry(entry, self.standard) for entry in database(self.scope, self.build)]
        prefix = (
            '#include <QtCore/QObject>\nQ_MOC_INCLUDE("annotation.h")\nclass Probe { Q_GADGET public: '
            "enum Kind { Empty }; Q_ENUM(Kind) };\n"
        )
        self.source.write_text(prefix + "auto main() -> int { return 0; }\n")

        def checked() -> list[Finding]:
            completed: set[int] = set()
            findings = cppcheck(self.scope, entries, self.tools, self.build, completed=completed)
            assert completed == {0}, str(findings)
            assert not any(finding.rule == "failure" for finding in findings), str(findings)
            return [finding for finding in findings if finding.rule == "nullPointer"]

        self.control(
            "cppcheck",
            self.source,
            prefix + "auto main() -> int { int* value = nullptr; return *value; }\n",
            checked,
        )
        manifest = json.loads((self.build / "cppcheck-source-0/sources.json").read_text())
        command = [argument for argument in manifest["command"] if argument not in {"-E", "-fdirectives-only"}]
        require([*command, "-fsyntax-only"], self.root)
        sys.stdout.write(
            (
                "Cppcheck Qt models: compiler accepts Q_GADGET, Q_ENUM, and Q_MOC_INCLUDE; null defect "
                "red; copy restore green\n"
            ),
        )
        sys.stdout.flush()

    def test_cppcheck_googletest_models_preserve_changed_headers(self) -> None:
        include = self.root / "vendor/include"
        header = include / "gtest/gtest.h"
        header.parent.mkdir(parents=True)
        prefix = "#pragma once\n#define TEST(A, B) auto A##_##B() -> void\n"
        header.write_text(prefix + "inline auto vendor_value() -> int { return 0; }\n")
        project = self.root / "CMakeLists.txt"
        project.write_text(
            project.read_text()
            + 'target_include_directories(probe SYSTEM PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/vendor/include")\n',
        )
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        entries = [diagnostic_entry(entry, self.standard) for entry in database(self.scope, self.build)]
        source = (
            "#include <gtest/gtest.h>\nTEST(Probe, Body) { }\nauto main() -> int { Probe_Body(); "
            "return vendor_value(); }\n"
        )
        self.source.write_text(source)

        def checked() -> list[Finding]:
            completed: set[int] = set()
            findings = cppcheck(self.scope, entries, self.tools, self.build, completed=completed)
            assert completed == {0}, str(findings)
            assert not any(finding.rule == "failure" for finding in findings), str(findings)
            return [finding for finding in findings if finding.rule == "nullPointer"]

        defect = source.replace("TEST(Probe, Body) { }", "TEST(Probe, Body) { int* value = nullptr; *value = 1; }")
        self.control("cppcheck", self.source, defect, checked)
        manifest = json.loads((self.build / "cppcheck-source-0/sources.json").read_text())
        assert str(header.parent) in manifest["modeled_roots"]
        assert str(header) not in manifest["retained"]
        self.scope.lines[str(header.relative_to(self.root))] = None
        self.control(
            "cppcheck",
            header,
            prefix + "inline auto vendor_value() -> int { int* value = nullptr; return *value; }\n",
            checked,
        )
        manifest = json.loads((self.build / "cppcheck-source-0/sources.json").read_text())
        assert str(header) in manifest["retained"]
        command = [argument for argument in manifest["command"] if argument not in {"-E", "-fdirectives-only"}]
        require([*command, "-fsyntax-only"], self.root)
        sys.stdout.write(
            ("Cppcheck GoogleTest models: test-body and changed-header null defects red; both copy restorations green\n"),
        )
        sys.stdout.flush()

    def test_cppcheck_models_ignore_project_config(self) -> None:
        (self.root / "qt.cfg").write_text("<invalid project model>")
        (self.root / "std.cfg").write_text("<invalid project model>")
        (self.root / "googletest.cfg").write_text("<invalid project model>")
        self.control(
            "cppcheck",
            self.source,
            "auto main() -> int { int* value = nullptr; return *value; }\n",
            lambda: cppcheck(self.scope, self.entries, self.tools, self.build),
        )

    def test_cppcheck_retained_headers_define_coverage(self) -> None:

        header = self.root / "probe.h"
        header.write_text("#pragma once\ninline constexpr int result = 0;\n")
        self.source.write_text('#include "probe.h"\nauto main() -> int\n{\n    return result;\n}\n')
        (self.root / ".gitignore").write_text("build/\n")
        require(["git", "init", "--quiet"], self.root)
        require(["git", "add", "--", ".gitignore", "main.cpp", "probe.h", "Probe.qml", "CMakeLists.txt"], self.root)

        def omit(
            root: Path,
            entry: dict[str, Any],
            folder: Path,
            *arguments: object,
            **keywords: object,
        ) -> dict[str, Any]:
            result = cast("Callable[..., dict[str, Any]]", cached_source)(root, entry, folder, *arguments, **keywords)
            path = folder / "sources.json"
            manifest = json.loads(path.read_text())
            manifest["retained"].remove(str(header))
            path.write_text(json.dumps(manifest))
            return result

        coverage = {}
        with patch("lintmax_cpp.engine.cached_source", side_effect=omit):
            findings, counts = gate(self.root, None, None, self.build, self.tools, fix=False, coverage=coverage)
        assert counts["cppcheck"] is None, str(findings)
        assert coverage["cppcheck"]["judged_count"] == 1
        assert coverage["cppcheck"]["eligible_count"] == 2
        findings, counts = gate(self.root, None, None, self.build, self.tools, fix=False, coverage=coverage)
        assert counts["cppcheck"] == 0, str(findings)
        assert coverage["cppcheck"]["judged_count"] == 2
        sys.stdout.write("Cppcheck input coverage: omitted changed header red; restored compiler manifest green\n")
        sys.stdout.flush()

    def test_cppcheck_requires_execution_evidence(self) -> None:

        report = '<results version="2"><cppcheck version="2.22.0"/><errors/></results>'
        completed: set[int] = set()
        with patch("lintmax_cpp.engine.run", return_value=CompletedProcess([], 0, "", report)):
            findings = cppcheck_batch(self.scope, self.entries, self.tools, self.build, completed=completed)
        assert completed == set()
        assert any(finding.rule == "failure" for finding in findings), str(findings)
        assert cppcheck_batch(self.scope, self.entries, self.tools, self.build, completed=completed) == []
        assert completed == {0}
        sys.stdout.write("Cppcheck execution: empty success report red; restored real execution green\n")
        sys.stdout.flush()

    def test_cppcheck_attributes_parser_failures_to_contexts(self) -> None:

        other = self.root / "other.cpp"
        other.write_text("auto other() -> int { return 0; }\n")
        first = self.entries[0]
        second = {
            **first,
            "file": str(other),
            "arguments": [str(other) if argument == str(self.source) else argument for argument in first["arguments"]],
        }
        entries = [first, second]
        report = (
            '<results version="2"><cppcheck version="2.22.0"/><errors><error id="unknownMacro" '
            f'severity="error" msg="Configuration required" file0="{self.source}">'
            '<location file="upstream.h" line="1"/></error><error id="checkersReport" '
            'severity="information" msg="Active checkers: There was critical errors"/></errors></results>'
        )
        output = f"Checking {self.source} ...\nChecking {other} ...\n"
        completed: set[int] = set()
        blocked: set[int] = set()
        with patch("lintmax_cpp.engine.run", return_value=CompletedProcess([], 1, output, report)):
            findings = cppcheck_batch(
                self.scope,
                entries,
                self.tools,
                self.build,
                completed=completed,
                blocked_contexts=blocked,
            )
        assert any(finding.rule == "failure" for finding in findings), str(findings)
        assert completed == {1}
        assert blocked == {0}
        completed.clear()
        blocked.clear()
        assert (
            cppcheck_batch(self.scope, entries, self.tools, self.build, completed=completed, blocked_contexts=blocked)
            == []
        )
        assert completed == {0, 1}
        assert blocked == set()
        sys.stdout.write(
            ("Cppcheck attribution: one failed context red; sibling remains judged; restored real execution green\n"),
        )
        sys.stdout.flush()

    def test_cppcheck_rejects_empty_report_schemas(self) -> None:

        completed = set()
        header = '<results version="2"><cppcheck version="2.22.0"/><errors>'
        footer = "</errors></results>"
        reports = (
            "<other/>",
            '<results version="2"/>',
            header + "<other/>" + footer,
            header + "<error/>" + footer,
            header
            + '<error id="probe" severity="error" msg="probe"><location file="upstream.h" line="invalid"/></error>'
            + footer,
        )
        for report in reports:
            with patch("lintmax_cpp.engine.run", return_value=CompletedProcess([], 0, "", report)):
                with pytest.raises(Failure) as error:
                    cppcheck(self.scope, self.entries, self.tools, self.build, completed=completed)
                assert report in str(error.value)
            assert completed == set()
        assert cppcheck(self.scope, self.entries, self.tools, self.build, completed=completed) == []
        assert completed == {0}


class CoverageTests(_EngineFixture):
    def test_tidy_rejects_empty_report_schemas(self) -> None:

        for payload in ("{}", "[]", "", "Diagnostics: [{}]"):

            def corrupt(
                *arguments: object,
                payload: str,
                **keywords: object,
            ) -> tuple[dict[str, Any], Path, CompletedProcess[str] | Failure]:
                entry, exported, result = cast(
                    "Callable[..., tuple[dict[str, Any], Path, CompletedProcess[str] | Failure]]",
                    tidy_unit,
                )(*arguments, **keywords)
                exported.write_text(payload)
                return entry, exported, result

            completed = set()
            with patch("lintmax_cpp.engine.tidy_unit", side_effect=partial(corrupt, payload=payload)):
                findings = tidy(self.scope, self.entries, self.tools, self.build, fix=False, completed=completed)
            assert any(finding.rule == "failure" for finding in findings), payload
            assert completed == set()
        assert tidy(self.scope, self.entries, self.tools, self.build, fix=False) == []

    def test_qmllint_rejects_empty_report_schemas(self) -> None:

        reports = [
            {},
            {"files": []},
            {"files": [{}]},
            {"files": [{"filename": str(self.root / "Other.qml"), "success": True, "warnings": []}]},
            {"files": [{"filename": str(self.qml), "success": False, "warnings": []}]},
            {"files": [{"filename": str(self.qml), "success": False, "warnings": [{}]}]},
        ]
        for payload in reports:
            report = json.dumps(payload)
            with patch("lintmax_cpp.engine.run", return_value=CompletedProcess([], 0, report, "")):
                with pytest.raises(Failure) as error:
                    qmllint(self.scope, self.tools, fix=False, build=self.build)
                assert report in str(error.value)
        assert qmllint(self.scope, self.tools, fix=False, build=self.build) == []

    def test_qml_syntax_failure_outside_changed_lines(self) -> None:
        self.scope.lines = {"Probe.qml": [(4, 4)]}
        saved = self.root / "qml-syntax.saved"
        shutil.copyfile(self.qml, saved)
        assert qmllint(self.scope, self.tools, fix=False, build=self.build) == []
        self.qml.write_text("import QtQuick\n\nItem @ {\n}\n")
        try:
            findings = qmllint(self.scope, self.tools, fix=False, build=self.build)
            assert any(finding.rule == "failure" for finding in findings), str(findings)
        finally:
            shutil.copyfile(saved, self.qml)
        assert qmllint(self.scope, self.tools, fix=False, build=self.build) == []

    def test_incomplete_analysis_has_no_finding_count(self) -> None:
        (self.root / ".gitignore").write_text("build/\n*.saved\n")
        require(["git", "init", "--quiet"], self.root)
        require(["git", "add", "--", ".gitignore", "CMakeLists.txt", "Probe.qml", "main.cpp"], self.root)
        coverage = {}
        with (
            patch("lintmax_cpp.gate.cppcheck", side_effect=Failure("blocked analyzer")),
            patch("lintmax_cpp.gate.suppressions", side_effect=Failure("blocked policy")),
        ):
            findings, counts = gate(self.root, None, None, self.build, self.tools, fix=False, coverage=coverage)
        assert any(finding.rule == "failure" for finding in findings)
        assert counts["cppcheck"] is None
        assert counts["policy"] is None
        assert counts["clang-format"] == 0
        assert coverage["cppcheck"]["judged_count"] == 0
        findings, counts = gate(self.root, None, None, self.build, self.tools, fix=False, coverage=coverage)
        assert findings == []
        assert counts["cppcheck"] == 0
        assert counts["policy"] == 0
        with patch("lintmax_cpp.gate.suppressions", side_effect=[Failure("blocked fix phase"), []]):
            findings, counts = gate(self.root, None, None, self.build, self.tools, fix=True, coverage=coverage)
        assert any(finding.rule == "failure" for finding in findings)
        assert counts["policy"] is None

    def test_real_cmake_variants_fill_coverage(self) -> None:
        extra = self.root / "extra.cpp"
        extra.write_text("auto extra() -> int { return 1; }\n")
        self.scope.lines["extra.cpp"] = None
        with pytest.raises(Failure):
            database(self.scope, self.build)
        project = self.root / "CMakeLists.txt"
        project.write_text(project.read_text() + "if(EXTRA)\nadd_library(extra OBJECT extra.cpp)\nendif()\n")
        variant = self.build / "lintmax-variants/extra"
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(variant), "-G", "Ninja", "-DEXTRA=ON"], self.root)
        assert {Path(entry["file"]).name for entry in database(self.scope, self.build)} == {"main.cpp", "extra.cpp"}
        saved = self.root / "cache.saved"
        cache = variant / "CMakeCache.txt"
        shutil.copyfile(cache, saved)
        cache.write_text("CMAKE_HOME_DIRECTORY:INTERNAL=/wrong/source\n")
        try:
            with pytest.raises(Failure):
                database(self.scope, self.build)
        finally:
            shutil.copyfile(saved, cache)
        assert len(database(self.scope, self.build)) == 2
        sys.stdout.write(
            ("CMake variants: missing coverage red -> real configure green; wrong source red -> copy restore green\n"),
        )
        sys.stdout.flush()

    def test_cmake_hook_uses_real_owner_context(self) -> None:
        names = [
            "src/stubs/project/projectconfigurationstub.cpp",
            "src/web/appshell/view/mainwindowtitleprovider.cpp",
            "src/framework/audio/engine/internal/abstracteventsequencer.h",
        ]
        for name in names:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            body = (
                "static_assert(CONTEXT_HEADER_PRESENT == 1);\n"
                if path.suffix == ".h"
                else "auto main() -> int { return 0; }\n"
            )
            path.write_text(
                (
                    '#include "context.h"\n#if !defined(PROBE_CONTEXT) || !defined(CONTEXT_HEADER_PRESENT)\n'
                    "#error missing owner context\n#endif\n"
                )
                + body,
            )
        context = self.root / "context"
        context.mkdir()
        (context / "context.h").write_text("#define CONTEXT_HEADER_PRESENT 1\n")
        project = self.root / "CMakeLists.txt"
        project.write_text(
            (
                "cmake_minimum_required(VERSION 3.22)\nproject(MuseScore LANGUAGES CXX)\n"
                "set(CMAKE_EXPORT_COMPILE_COMMANDS ON)\nadd_library(project OBJECT main.cpp)\n"
                'add_library(appshell OBJECT main.cpp)\noption(PROBE_AUDIO "Audio target" ON)\n'
                "if(PROBE_AUDIO)\nadd_library(muse_audio_engine OBJECT main.cpp)\nendif()\nforeach(owner "
                "project appshell muse_audio_engine)\nif(TARGET ${owner})\n"
                "target_compile_definitions(${owner} PRIVATE PROBE_CONTEXT=1)\n"
                'target_include_directories(${owner} PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/context")\n'
                "endif()\nendforeach()\n"
            ),
        )
        scope = Scope(self.root, dict.fromkeys(names), None)
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        with pytest.raises(Failure):
            database(scope, self.build)
        hook = Path(__file__).resolve().parents[1] / "src/lintmax_cpp/musescore.cmake"
        require(
            [
                self.tools["cmake"],
                "-S",
                str(self.root),
                "-B",
                str(self.build),
                f"-DCMAKE_PROJECT_MuseScore_INCLUDE={hook}",
            ],
            self.root,
        )
        entries = database(scope, self.build)
        assert len(entries) == 6
        entries = [diagnostic_entry(entry, self.standard) for entry in entries]
        assert tidy(scope, entries, self.tools, self.build, fix=False) == []
        cache_saved = self.root / "primary-cache.saved"
        shutil.copyfile(self.build / "CMakeCache.txt", cache_saved)
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build), "-DPROBE_AUDIO=OFF"], self.root)
        inactive = Scope(self.root, dict.fromkeys(names[:2]), None)
        assert len(database(inactive, self.build)) == 2
        shutil.copyfile(cache_saved, self.build / "CMakeCache.txt")
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        assert len(database(scope, self.build)) == 6
        sys.stdout.write("CMake hook: missing coverage red -> real owner context and clang-tidy green\n")
        sys.stdout.flush()

    def test_dependency_coverage_reaches_changed_headers(self) -> None:
        header = self.root / "probe.h"
        header.write_text("#pragma once\ninline constexpr int result = 0;\n")
        self.source.write_text('#include "probe.h"\nauto main() -> int { return result; }\n')
        other = self.root / "other.cpp"
        other.write_text("auto other() -> int { return 0; }\n")
        project = self.root / "CMakeLists.txt"
        project.write_text(project.read_text() + "add_library(other OBJECT other.cpp)\n")
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        scope = Scope(self.root, {"probe.h": None}, None)
        entries = [diagnostic_entry(entry, self.standard) for entry in database(scope, self.build)]
        selected, covered = affected(scope, entries, self.tools, self.build, {})
        assert [entry["file"] for entry in selected] == [str(self.source)]
        assert covered == {str(header)}
        saved = self.root / "dependency.saved"
        shutil.copyfile(self.source, saved)
        self.source.write_text("auto main() -> int { return 0; }\n")
        try:
            with pytest.raises(Failure):
                affected(scope, entries, self.tools, self.build, {})
        finally:
            shutil.copyfile(saved, self.source)
        selected, covered = affected(scope, entries, self.tools, self.build, {})
        assert [entry["file"] for entry in selected] == [str(self.source)]
        assert covered == {str(header)}
        sys.stdout.write("header coverage: unreachable header red -> copy restore green; unrelated context omitted\n")
        sys.stdout.flush()

    def test_dependency_paths_resolve_once_per_scan(self) -> None:
        header = self.root / "probe.h"
        header.write_text("#pragma once\ninline constexpr int result = 0;\n")
        self.source.write_text('#include "probe.h"\nauto main() -> int { return result; }\n')
        scope = Scope(self.root, {"probe.h": None}, None)
        entries = [diagnostic_entry(entry, self.standard) for entry in database(scope, self.build)]
        selected, covered = affected(scope, entries * 2, self.tools, self.build, {})
        assert len(selected) == 2
        assert covered == {str(header)}
        cache = json.loads((self.build / "dependency-paths.json").read_text())
        assert cache["hits"] > 0
        assert cache["requests"] == cache["unique"] * 2
        assert len(json.loads((self.build / "dependency-report.json").read_text())["translation-units"]) == 2
        sys.stdout.write(
            ("dependency paths: repeated real contexts retain complete coverage; each input resolves once\n"),
        )
        sys.stdout.flush()

    def test_cppcheck_paths_resolve_once_per_analysis(self) -> None:
        self.source.write_text("#include <vector>\nauto main() -> int { return 0; }\n")
        completed = set()
        findings = cppcheck(self.scope, self.entries * 2, self.tools, self.build, completed=completed)
        assert findings == []
        assert completed == {0, 1}
        cache = json.loads((self.build / "cppcheck-paths.json").read_text())
        assert cache["hits"] > 0
        assert cache["requests"] > cache["unique"]
        assert (self.build / "cppcheck-source-0/unit.cpp").read_bytes() == (
            self.build / "cppcheck-source-1/unit.cpp"
        ).read_bytes()
        sys.stdout.write(
            (
                "Cppcheck paths: shared headers resolve once per analysis; retained bodies stay identical; "
                "both contexts complete\n"
            ),
        )
        sys.stdout.flush()

    def check_dispatch_crash(self, objc: Path) -> None:
        saved = self.root / "dispatch.saved"
        shutil.copyfile(objc, saved)
        objc.write_text(saved.read_text(encoding="utf-8") + "int exposed_global = 1;\n", encoding="utf-8")
        try:
            coverage = {}
            findings, _ = gate(self.root, None, None, self.build, self.tools, fix=False, coverage=coverage)
            failures = [item.message for item in findings if item.tool == "clang-tidy" and item.rule == "failure"]
            assert coverage["clang-tidy"]["judged_count"] == 1, str(findings)
            assert coverage["clang-tidy"]["failures"], str(findings)
            assert any(
                "misc-no-recursion" in message
                and "dispatch.mm" in message
                and "https://github.com/llvm/llvm-project/issues/254758" in message
                for message in failures
            ), str(failures)
            assert any(
                item.path == "dispatch.mm" and item.rule == "cppcoreguidelines-avoid-non-const-global-variables"
                for item in findings
            ), str(findings)
        finally:
            shutil.copyfile(saved, objc)

    def test_native_language_applicability_and_dispatch_exception(self) -> None:
        evidence = (Path(__file__).parents[1] / "docs/objc-dispatch.md").read_text()
        source = evidence.split("```objc\n", 1)[1].split("\n```", 1)[0] + "\n"
        objc = self.root / "dispatch.mm"
        objc.write_text(source)
        self.source.write_text(
            (
                "auto recursive(int value) -> int { return value ? recursive(value - 1) : 0; }\nauto "
                "main() -> int { return recursive(1); }\n"
            ),
        )
        project = self.root / "CMakeLists.txt"
        project.write_text(
            project.read_text() + "set(CMAKE_TRY_COMPILE_TARGET_TYPE STATIC_LIBRARY)\n"
            f'set(CMAKE_OBJCXX_COMPILER "{self.tools["clang++"]}")\n'
            "enable_language(OBJCXX)\nadd_library(dispatch OBJECT dispatch.mm)\n",
        )
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        (self.root / ".gitignore").write_text("build/\n")
        require(["git", "init", "--quiet"], self.root)
        require(["git", "add", "--", ".gitignore", "CMakeLists.txt", "main.cpp", "dispatch.mm", "Probe.qml"], self.root)
        if tool_version("clang-tidy", self.tools["clang-tidy"]) == "23.1.8":
            self.check_dispatch_crash(objc)
            objc.write_text(source.replace("[target visit:nullptr]", "[(Leaf*)target visit:nullptr]"), encoding="utf-8")
        coverage = {}
        findings, counts = gate(self.root, None, None, self.build, self.tools, fix=False, coverage=coverage)
        assert coverage["clang-tidy"]["judged_count"] == 2, str(findings)
        assert not coverage["clang-tidy"]["failures"], str(findings)
        assert any(finding.rule == "misc-no-recursion" and finding.path == "main.cpp" for finding in findings), str(
            findings,
        )
        for name, binary in (("cppcheck", "cppcheck"), ("IWYU", "include-what-you-use")):
            row = coverage[name]
            expected = 1 if tool_version(binary, self.tools[binary]) in TOOL_LANGUAGE_LIMITS[name] else 0
            assert row["unsupported_count"] == expected, str(findings)
            assert row["eligible_count"] == 2 - expected
            assert row["context_selection"]["before"] == 2 - expected
            assert row["judged_count"] == row["eligible_count"], str(findings)
            assert not row["failures"], str(findings)
            assert counts[name] is not None, str(findings)
            assert len(row["translation_units"]) == len(row["context_indices"])
            if expected:
                assert [item["file"] for item in row["unsupported"]] == ["dispatch.mm"]
                assert row["unsupported"][0]["languages"] == ["objective-c++"]
        sys.stdout.write(
            (
                "native applicability: real CMake C++ and Objective-C++ contexts; C++ recursion stays red; "
                "dispatch analysis completes; supported tools cover every applicable file\n"
            ),
        )
        sys.stdout.flush()

    def test_language_exceptions_expire_with_versions(self) -> None:
        with patch("lintmax_cpp.engine.tool_version", return_value="999.0.0"):
            assert tidy_config(self.tools["clang-tidy"], "objective-c++") == TIDY_CONFIG
            for name, binary in (("cppcheck", "cppcheck"), ("IWYU", "include-what-you-use")):
                assert applicable_contexts(name, self.tools[binary], ["c++", "objective-c++"]) == {0, 1}
        assert tidy_config(self.tools["clang-tidy"], "c++") == TIDY_CONFIG

    def test_dependency_language_cannot_be_inferred(self) -> None:
        selected, covered = affected(self.scope, self.entries, self.tools, self.build, {})
        assert len(selected) == 1
        assert covered == {str(self.source)}
        report = self.build / "dependency-report.json"
        saved = self.root / "language-report.saved"
        shutil.copyfile(report, saved)
        data = json.loads(report.read_text())
        arguments = data["translation-units"][0]["commands"][0]["command-line"]
        index = arguments.index("-x")
        del arguments[index : index + 2]
        report.write_text(json.dumps(data))
        try:
            with (
                patch("lintmax_cpp.dependencies.require", return_value=report.read_text()),
                pytest.raises(Failure, match="unproven compiler language"),
            ):
                affected(self.scope, self.entries, self.tools, self.build, {})
        finally:
            shutil.copyfile(saved, report)
        with patch("lintmax_cpp.dependencies.require", return_value=report.read_text()):
            selected, covered = affected(self.scope, self.entries, self.tools, self.build, {})
        assert len(selected) == 1
        assert covered == {str(self.source)}
        sys.stdout.write(
            ("compiler language: missing backend evidence red; copy restoration returns complete coverage\n"),
        )
        sys.stdout.flush()


class LanguageTests(_EngineFixture):
    def test_cppcheck(self) -> None:
        self.control(
            "cppcheck",
            self.source,
            "int main() { int *pointer = nullptr; return *pointer; }\n",
            lambda: cppcheck(self.scope, self.entries, self.tools, self.build),
        )

    def test_iwyu(self) -> None:
        self.control(
            "IWYU",
            self.source,
            "#include <vector>\nint main() { return 0; }\n",
            lambda: includes(self.scope, self.entries, self.tools["include-what-you-use"], fix=False),
        )

    def test_iwyu_failure_does_not_hide_other_contexts(self) -> None:
        second = self.root / "second.cpp"
        second.write_text("#include <vector>\nauto other() -> int { return 0; }\n")
        project = self.root / "CMakeLists.txt"
        project.write_text(project.read_text() + "add_library(second OBJECT second.cpp)\n")
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        scope = Scope(self.root, {"main.cpp": None, "second.cpp": None}, None)
        entries = [diagnostic_entry(entry, self.standard) for entry in database(scope, self.build)]
        saved = self.root / "iwyu-context.saved"
        shutil.copyfile(self.source, saved)
        self.source.write_text("#error blocked first context\n")
        try:
            completed = set()
            findings = includes(
                scope,
                entries,
                self.tools["include-what-you-use"],
                fix=False,
                completed=completed,
                artifacts=self.build / "IWYU",
            )
            assert any(finding.rule == "failure" for finding in findings)
            assert any(finding.path == "second.cpp" and finding.rule == "remove" for finding in findings)
            assert completed == {1}
            manifests = [json.loads(path.read_text()) for path in (self.build / "IWYU").glob("context-*.json")]
            assert len(manifests) == 2
            assert sum(manifest["completed"] for manifest in manifests) == 1
        finally:
            shutil.copyfile(saved, self.source)
        findings = includes(scope, entries, self.tools["include-what-you-use"], fix=False)
        assert not any(finding.rule == "failure" for finding in findings)
        sys.stdout.write(
            ("IWYU contexts: first parse failure red; later include defect found; copy restore clears failure\n"),
        )
        sys.stdout.flush()

    def test_iwyu_compares_baseline_only_for_relevant_additions(self) -> None:
        self.source.write_text("#error baseline cannot compile\n")
        require(["git", "init", "--quiet"], self.root)
        require(["git", "add", "--", "main.cpp"], self.root)
        require(
            [
                "git",
                "-c",
                "user.name=lintmax-cpp",
                "-c",
                "user.email=lintmax-cpp@localhost",
                "commit",
                "--quiet",
                "-m",
                "baseline",
            ],
            self.root,
        )
        self.source.write_text("#include <vector>\nauto main() -> int { return 0; }\n")
        scope = Scope(self.root, {"main.cpp": [(1, 2)]}, "HEAD")
        completed = set()
        findings = includes(scope, self.entries, self.tools["include-what-you-use"], fix=False, completed=completed)
        assert completed == {0}, str(findings)
        assert not any(finding.rule == "failure" for finding in findings), str(findings)
        assert any(finding.rule == "remove" for finding in findings), str(findings)
        saved = self.root / "baseline-scope.saved"
        shutil.copyfile(self.source, saved)
        self.source.write_text(
            (
                "#include <vector>\nauto main() -> int { auto values = std::vector<int>{}; auto moved = "
                "std::move(values); return static_cast<int>(moved.size()); }\n"
            ),
        )
        try:
            completed = set()
            findings = includes(scope, self.entries, self.tools["include-what-you-use"], fix=False, completed=completed)
            assert completed == {0}, str(findings)
            assert not any(finding.rule == "failure" for finding in findings), str(findings)
            assert any(
                finding.rule == "add" and finding.line == 2 and finding.message == "#include <utility>"
                for finding in findings
            ), str(findings)
            with patch("lintmax_cpp.includes.cached_reports", side_effect=compare_reports):
                completed = set()
                findings = includes(
                    scope,
                    self.entries,
                    self.tools["include-what-you-use"],
                    fix=False,
                    completed=completed,
                )
                assert any(finding.rule == "failure" for finding in findings), str(findings)
                assert completed == set()
        finally:
            shutil.copyfile(saved, self.source)
        findings = includes(scope, self.entries, self.tools["include-what-you-use"], fix=False)
        assert not any(finding.rule == "failure" for finding in findings), str(findings)
        sys.stdout.write(
            ("IWYU: changed use completes without baseline; explicit comparison red -> copy restore green\n"),
        )
        sys.stdout.flush()

    def test_iwyu_checks_changed_headers(self) -> None:
        header = self.root / "probe.h"
        header.write_text("#pragma once\n")
        self.source.write_text('#include "probe.h"\nauto main() -> int { return 0; }\n')
        self.scope.lines = {"probe.h": None}
        self.control(
            "IWYU",
            header,
            "#pragma once\n#include <vector>\n",
            lambda: includes(self.scope, self.entries, self.tools["include-what-you-use"], fix=False),
        )

    def test_iwyu_addition_stays_in_preamble(self) -> None:
        (self.root / "provider.hpp").write_text("#pragma once\n#include <vector>\n")
        self.source.write_text(
            '#include "provider.hpp"\nauto main() -> int {\n'
            "    std::vector<int> values;\n    return values.empty() ? 0 : 1;\n}\n",
        )
        self.scope.lines = {"main.cpp": [(3, 3)]}
        saved = self.source.read_bytes()
        findings = includes(self.scope, self.entries, self.tools["include-what-you-use"], fix=True)
        assert findings
        assert any(finding.rule == "add" and finding.message == "#include <vector>" for finding in findings)
        assert all(finding.rule != "failure" for finding in findings)
        assert self.source.read_bytes() == saved

    def test_qmllint(self) -> None:
        self.control(
            "qmllint",
            self.qml,
            "import QtQuick\nItem { width: missingName }\n",
            lambda: qmllint(self.scope, self.tools, fix=False),
        )

    def test_qml_finally_matches_runtime(self) -> None:
        source = (
            "import QtQuick\nItem {\n    id: root\n    function guarded(): int {\n        try { return "
            '1 } finally { console.log("finally ran") }\n    }\n    Component.onCompleted: {\n        '
            "const result = root.guarded()\n        if (result !== 1)\n            throw new "
            'Error("wrong result")\n        console.log("runtime-guarded=1")\n        Qt.quit()\n    '
            "}\n}\n"
        )
        self.qml.write_text(source)
        runtime = Path(self.tools["qmllint"]).parent / "qml"
        result = subprocess.run(
            [str(runtime), str(self.qml)],
            capture_output=True,
            text=True,
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
            timeout=15,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "runtime-guarded=1" in result.stdout + result.stderr
        defect = source.replace("return 1", "return missingName")
        self.control("qmllint", self.qml, defect, lambda: qmllint(self.scope, self.tools, fix=False))
        assert not qml_compiler_exception({"id": "compiler", "message": "Cannot find function missingName"}, "6.12.1")
        assert not qml_compiler_exception(
            {"id": "compiler", "message": 'Instruction "generate_SetUnwindHandler" not implemented'},
            "6.12.2",
        )

    def test_qmlformat(self) -> None:
        formatted = require(
            [
                self.tools["qmlformat"],
                "--ignore-settings",
                "--normalize",
                "--newline",
                "unix",
                "--indent-width",
                "4",
                "--column-width",
                "123",
                str(self.qml),
            ],
            self.root,
        )
        self.qml.write_text(formatted)
        self.control(
            "qmlformat",
            self.qml,
            "import QtQuick\nItem{width:1}\n",
            lambda: format_file(self.scope, "Probe.qml", self.tools, fix=False),
        )

    def test_qml_partial_reordering_is_atomic(self) -> None:
        self.qml.write_text("import QtQuick\nItem {\n    function probe() { return 1 }\n    property int count: 0\n}\n")
        self.scope.lines = {"Probe.qml": [(3, 3)]}
        saved = self.qml.read_bytes()
        assert format_file(self.scope, "Probe.qml", self.tools, fix=True)
        assert self.qml.read_bytes() == saved

    def test_categories(self) -> None:
        categories = qml_categories(self.tools["qmllint"], self.root)
        assert "compiler" in categories
        assert "QtDesignStudio.ImperativeCodeNotEditableInVisualDesigner" in categories
        assert "Quick.attached-property-reuse" in categories
        assert qmllint(self.scope, self.tools, fix=False) == []

    def test_cmake_qml_imports(self) -> None:
        module = self.build / "imports/Probe/Elements"
        module.mkdir(parents=True)
        directory = module / "qmldir"
        directory.write_text("module Probe.Elements\nProbeItem 1.0 ProbeItem.qml\n")
        variant = self.build / "lintmax-variants/extra/imports/Other/Elements"
        variant.mkdir(parents=True)
        (variant / "qmldir").write_text("module Other.Elements\n")
        assert qml_imports(self.build) == [str(self.build / "imports")]
        (module / "ProbeItem.qml").write_text("import QtQuick\nItem {}\n")
        self.qml.write_text("import QtQuick\nimport Probe.Elements 1.0\nProbeItem {}\n")

        def check() -> list[Finding]:
            return qmllint(self.scope, self.tools, fix=False, build=self.build)

        saved = self.root / "qmldir.saved"
        shutil.copyfile(directory, saved)
        assert check() == []
        directory.unlink()
        try:
            assert check()
        finally:
            shutil.copyfile(saved, directory)
        assert check() == []
        sys.stdout.write("QML imports: missing module red -> copy restore green\n")
        sys.stdout.flush()

    def test_qml_autofix_with_unicode(self) -> None:
        self.qml.write_text(
            'import QtQuick\nItem { id: root; property string label: "😀"; property int foo: 42; Item { height: foo } }\n',
        )
        assert qmllint(self.scope, self.tools, fix=False)
        qmllint(self.scope, self.tools, fix=True)
        assert "height: root.foo" in self.qml.read_text()
        assert qmllint(self.scope, self.tools, fix=False) == []


class ScopeTests(_EngineFixture):
    def test_command_warnings_preserve_source_errors(self) -> None:
        for warning, flags in (
            ("missing-include-dirs", ["-I", str(self.root / "absent")]),
            ("missing-sysroot", ["-isysroot", str(self.root / "absent-sdk")]),
            ("unused-command-line-argument", ["-L", str(self.root / "absent-library"), "-lunused"]),
        ):
            with self.subTest(warning=warning):
                entry = diagnostic_entry(
                    {"file": str(self.source), "arguments": [self.tools["clang++"], *flags, str(self.source)]},
                    self.standard,
                )
                arguments = [*entry["arguments"], "-fsyntax-only"]
                raw = [arg for arg in arguments if not arg.startswith("-Wno-")]
                red = compiler_run(raw, self.root)
                assert red.returncode != 0
                assert warning in red.stderr, red.stderr
                green = compiler_run(arguments, self.root)
                assert green.returncode == 0, green.stderr
                saved = self.root / "command-warning.saved"
                shutil.copyfile(self.source, saved)
                self.source.write_text('#warning "source defect"\n' + self.source.read_text())
                try:
                    source_red = compiler_run(arguments, self.root)
                    assert source_red.returncode != 0
                    assert "source defect" in source_red.stderr
                finally:
                    shutil.copyfile(saved, self.source)
                restored = compiler_run(arguments, self.root)
                assert restored.returncode == 0, restored.stderr

    def test_config_cannot_disable(self) -> None:
        (self.root / ".clang-tidy").write_text('Checks: "-*"\n')
        (self.root / ".clang-format").write_text("DisableFormat: true\n")
        (self.root / ".qmllint.ini").write_text("[Warnings]\nUnqualified=disable\n")
        (self.root / ".qmlformat.ini").write_text("[General]\nIndentWidth=19\n")
        self.source.write_text("int main(){int *pointer=0;return pointer==0;}\n")
        self.qml.write_text("import QtQuick\nItem{width:missingName}\n")
        assert tidy(self.scope, self.entries, self.tools, self.build, fix=False)
        assert format_file(self.scope, "main.cpp", self.tools, fix=False)
        assert qmllint(self.scope, self.tools, fix=False)
        assert format_file(self.scope, "Probe.qml", self.tools, fix=False)

    def test_suppression_tokens(self) -> None:
        self.source.write_text('const char* label = R"(NOLINT clang-format off)";\n')
        self.qml.write_text('import QtQuick\nItem { property string label: "qmllint disable" }\n')
        self.control("policy", self.source, "// NOLINT\n", lambda: suppressions(self.scope))
        self.control("policy", self.qml, "// qmllint disable\n", lambda: suppressions(self.scope))
        self.control(
            "policy",
            self.source,
            '#pragma clang diagnostic ignored "-Wunused"\n',
            lambda: suppressions(self.scope),
        )

    def test_suppression_blocks_are_independent(self) -> None:
        self.source.write_text(
            "// NOLINTBEGIN\n// clang-format off\n// clang-format on\nauto main() -> int { return 0; }\n// NOLINTEND\n",
        )
        self.scope.lines = {"main.cpp": [(4, 4)]}
        assert suppressions(self.scope)
        self.source.write_text(
            (
                '#pragma clang diagnostic ignored "-Wunused"\n#pragma clang diagnostic push\n#pragma clang '
                "diagnostic pop\nauto main() -> int { return 0; }\n"
            ),
        )
        assert suppressions(self.scope)

    def test_scope(self) -> None:
        self.source.write_text("int *upstream = 0;\nint main(){return 0;}\n")
        self.scope.lines = {"main.cpp": [(2, 2)]}
        findings = tidy(self.scope, self.entries, self.tools, self.build, fix=False)
        assert not any(finding.line == 1 for finding in findings), str(findings)
        assert format_file(self.scope, "main.cpp", self.tools, fix=False)
        format_file(self.scope, "main.cpp", self.tools, fix=True)
        assert self.source.read_text().splitlines()[0] == "int *upstream = 0;"

    def test_deletion_only_source_needs_no_compile_entry(self) -> None:
        (self.root / "inactive.cpp").write_text("#error unreachable source\n")
        scope = Scope(self.root, {"main.cpp": None, "inactive.cpp": []}, None)
        assert scope.files({".cpp"}) == ["main.cpp"]
        assert scope.files({".cpp"}, include_deletions=True) == ["inactive.cpp", "main.cpp"]
        assert len(database(scope, self.build)) == 1

    def test_every_compilation_context_runs(self) -> None:
        self.source.write_text(
            "auto main() -> int {\n#if MUTANT\nint *pointer = 0; return pointer == 0;\n#else\nreturn 0;\n#endif\n}\n",
        )
        project = self.root / "CMakeLists.txt"
        project.write_text(
            project.read_text()
            + (
                "target_compile_definitions(probe PRIVATE MUTANT=1)\nadd_library(other OBJECT main.cpp)\n"
                "target_compile_definitions(other PRIVATE MUTANT=0)\n"
            ),
        )
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        entries = database(self.scope, self.build)
        assert len(entries) == 2
        entries = [diagnostic_entry(entry, self.standard) for entry in entries]
        findings = tidy(self.scope, entries, self.tools, self.build, fix=False)
        assert any(finding.rule == "modernize-use-nullptr" for finding in findings), str(findings)

    def test_locationless_warning_respects_fork_scope(self) -> None:
        project = self.root / "CMakeLists.txt"
        project.write_text(
            project.read_text() + 'target_include_directories(probe PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/missing")\n',
        )
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        entries = [diagnostic_entry(entry, self.standard) for entry in database(self.scope, self.build)]
        entries[0]["arguments"].extend(["-L", str(self.root / "missing-library"), "-lunused"])
        findings = tidy(self.scope, entries, self.tools, self.build, fix=False)
        assert findings == [], str(findings)
        self.scope.base = "fixture-base"
        self.control(
            "clang-tidy",
            self.source,
            "auto main() -> int { int *pointer = 0; return pointer == 0; }\n",
            lambda: tidy(self.scope, entries, self.tools, self.build, fix=False),
        )

    def test_c_standard_stays_in_its_language(self) -> None:
        project = self.root / "CMakeLists.txt"
        project.write_text(
            project.read_text().replace("LANGUAGES CXX", "LANGUAGES C CXX")
            + "add_library(c_probe OBJECT Probe.c)\ntarget_compile_options(c_probe PRIVATE -std=c17)\n",
        )
        path = self.root / "Probe.c"
        path.write_text("int main(void) { return 0; }\n")
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        scope = Scope(self.root, {"Probe.c": None}, None)
        entries = [diagnostic_entry(entry, self.standard) for entry in database(scope, self.build)]
        assert "-std=c17" in entries[0]["arguments"]
        assert "-Wno-c++98-compat" not in entries[0]["arguments"]
        assert tidy(scope, entries, self.tools, self.build, fix=False) == []

    def test_capital_c_uses_newest_cxx_standard(self) -> None:
        path = self.root / "Probe.C"
        path.write_text(
            (
                "#if __cplusplus <= 201703L\n#error diagnostic standard was not raised\n#endif\nauto "
                "main() -> int { return 0; }\n"
            ),
        )
        project = self.root / "CMakeLists.txt"
        project.write_text(
            project.read_text()
            + "add_library(capital OBJECT Probe.C)\nset_target_properties(capital PROPERTIES CXX_STANDARD 17)\n",
        )
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        scope = Scope(self.root, {"Probe.C": None}, None)
        entries = [diagnostic_entry(entry, self.standard) for entry in database(scope, self.build)]
        assert tidy(scope, entries, self.tools, self.build, fix=False) == []

    def test_child_absence(self) -> None:
        for tool in (
            "clang-format",
            "qmlformat",
            "qmllint",
            "clang-tidy",
            "cppcheck",
            "include-what-you-use",
            "clang-scan-deps",
        ):
            broken = dict(self.tools)
            broken[tool] = str(self.root / "missing")
            if tool == "clang-scan-deps":
                with self.subTest(tool=tool), pytest.raises(Failure):
                    affected(self.scope, self.entries, broken, self.build, {})
                continue
            with self.subTest(tool=tool):
                assert attempt(tool, self._missing_action(tool, broken))

    def _missing_action(self, tool: str, broken: dict[str, str]) -> Callable[[], list[Finding]]:
        actions = {
            "clang-format": partial(format_file, self.scope, "main.cpp", broken, fix=False),
            "qmlformat": partial(format_file, self.scope, "Probe.qml", broken, fix=False),
            "qmllint": partial(qmllint, self.scope, broken, fix=False),
            "clang-tidy": partial(tidy, self.scope, self.entries, broken, self.build, fix=False),
            "cppcheck": partial(cppcheck, self.scope, self.entries, broken, self.build),
            "include-what-you-use": partial(
                includes,
                self.scope,
                self.entries,
                broken["include-what-you-use"],
                fix=False,
            ),
        }
        return actions[tool]


if __name__ == "__main__":
    unittest.main(verbosity=2)
