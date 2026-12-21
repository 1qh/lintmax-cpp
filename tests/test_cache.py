from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any
from unittest.mock import patch

import pytest
from test_engines import _EngineFixture
from typing_extensions import override

import lintmax_cpp
from lintmax_cpp.cache import (
    cache_root,
    context_directory,
    context_identity,
    digest,
    file_digest,
    input_digest,
    read_result,
    validate_inputs,
    write_result,
)
from lintmax_cpp.dependencies import compiler_dependencies
from lintmax_cpp.engine import Finding, cppcheck_execute, tidy
from lintmax_cpp.engine import run as native_run
from lintmax_cpp.gate import analyze, gate
from lintmax_cpp.preprocess import PreprocessPolicy, cppcheck_models, cppcheck_source, preprocess_arguments
from lintmax_cpp.process import WORK, Failure, require
from lintmax_cpp.scope import Scope


class CacheTests(_EngineFixture):
    @override
    def setUp(self) -> None:
        super().setUp()
        self.shared = self.root / "shared.hpp"
        self.isolated = self.root / "isolated.hpp"
        self.shared.write_text("#pragma once\n")
        self.isolated.write_text("#pragma once\n")
        for name, header in (("main.cpp", "shared.hpp"), ("second.cpp", "shared.hpp"), ("third.cpp", "isolated.hpp")):
            (self.root / name).write_text(f'#include "{header}"\nauto main() -> int\n{{\n    return 0;\n}}\n')
        project = self.root / "CMakeLists.txt"
        project.write_text(project.read_text() + "add_executable(second second.cpp)\nadd_executable(third third.cpp)\n")
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build)], self.root)
        self.scope = Scope(
            self.root,
            dict.fromkeys(("main.cpp", "second.cpp", "third.cpp", "shared.hpp", "isolated.hpp")),
            None,
        )

    def test_cppcheck_line_markers_preserve_native_identity(self) -> None:
        text = (
            f'# 100 "{self.source}"\n'
            "extern int earlier;\n"
            f'# 1 "{self.source}"\n'
            '# 1 "<built-in>"\n'
            '# 1 "<built-in>"\n'
            "\n"
            '# 567 "<built-in>"\n'
            '# 1 "<command line>"\n'
            f'# 1 "{self.isolated}"\n'
            f'# 25 "{self.source}"\n'
            "#define EMPTY_CONTINUATION \\\n"
            "\n"
            "auto main() -> int { int* pointer = nullptr; return *pointer; }\n"
        )
        folder = self.root / "marker-input"
        with patch("lintmax_cpp.preprocess.run", return_value=CompletedProcess([], 0, text, "")):
            prepared = cppcheck_source(
                self.root,
                self.entries[0],
                folder,
                policy=PreprocessPolicy(frozenset(), frozenset()),
            )
        require([self.tools["clang++"], "-std=c++2c", "-fsyntax-only", prepared["file"]], self.root)
        previous = False
        for line in Path(prepared["file"]).read_text(encoding="utf-8").splitlines():
            if line.strip():
                marker = line.startswith("#line ")
                assert not (marker and previous), "adjacent empty line markers destabilize native hashes"
                previous = marker
        native = self.root / "marker-native"
        native.mkdir()
        result = cppcheck_execute([prepared], self.tools, native)
        assert 'id="nullPointer"' in result.stderr, result.stderr
        assert 'line="27"' in result.stderr, result.stderr
        files = list((native / "cppcheck-build").glob("*.a1"))
        assert len(files) == 1
        before = files[0].stat().st_mtime_ns
        cppcheck_execute([prepared], self.tools, native)
        assert files[0].stat().st_mtime_ns == before, "unchanged native context cache rewritten"

    def test_cppcheck_source_operand_is_not_an_option(self) -> None:
        self.source.write_text("auto main() -> int { int* pointer = nullptr; return *pointer; }\n")
        prepared = cppcheck_source(
            self.root,
            self.entries[0],
            self.root / "operand-input",
            policy=PreprocessPolicy(frozenset(), frozenset()),
        )
        folder = self.root / "operand-native"
        folder.mkdir()

        def verbose(
            args: list[str],
            cwd: Path,
            data: str | None = None,
            timeout: int = 600,
            env: dict[str, str] | None = None,
        ) -> CompletedProcess[str]:
            return native_run([*args, "--verbose"], cwd, data, timeout, env)

        with patch("lintmax_cpp.engine.run", side_effect=verbose):
            result = cppcheck_execute([prepared], self.tools, folder)
        record = json.loads((folder / "cppcheck-db.json").read_text())[0]
        argument = record["arguments"][-1]
        assert not argument.startswith("/"), "compiler source was parsed as an option"
        assert (Path(record["directory"]) / argument).resolve() == Path(record["file"]).resolve()
        assert "Undefines:" in result.stdout.splitlines(), result.stdout
        assert 'id="nullPointer"' in result.stderr, result.stderr

    def test_compiler_dependency_manifest_preserves_paths(self) -> None:
        names = ("forced space.hpp", "apostrophe'header.hpp", "cash$header.hpp", "hash#header.hpp", "slash\\header.hpp")
        entry: dict[str, Any] = {**self.entries[0], "arguments": list(self.entries[0]["arguments"])}
        expected = {str(self.source), str(self.shared)}
        for name in names:
            path = self.root / name
            path.write_text("#pragma once\n")
            expected.add(str(path))
            entry["arguments"].extend(["-include", str(path)])
        actual = set(compiler_dependencies(entry, preprocess_arguments(entry["arguments"], Path(entry["directory"]))))
        assert expected <= actual, f"missing dependencies: {sorted(expected - actual)}; actual: {sorted(actual)}"

    def test_content_cache_replays_verdict_and_invalidates_exact_dependencies(self) -> None:
        def run() -> tuple[list[Finding], dict[str, Any]]:
            coverage = {}
            findings = analyze(self.scope, self.tools, self.build, fix=False, coverage=coverage)
            for tool in ("clang-tidy", "cppcheck", "IWYU"):
                assert coverage[tool]["completed_context_count"] == 3, str(findings)
                assert coverage[tool]["judged_count"] == 5, str(findings)
            return findings, coverage

        first, cold = run()
        assert first
        native_files = set((self.root / ".work/lintmax-cpp/cache").glob("cppcheck-program/*/cppcheck-build/*.a[0-9]*"))
        assert len(native_files) == 3
        native_times = {path: path.stat().st_mtime_ns for path in native_files}
        native_before = {str(path): path.read_text() for path in native_files}
        untouched = {
            path: path.stat().st_mtime_ns for path in native_files if str(self.root / "third.cpp") in path.read_text()
        }
        assert len(untouched) == 1

        def guarded_native(
            args: list[str],
            cwd: Path,
            data: str | None = None,
            timeout: int = 600,
            env: dict[str, str] | None = None,
        ) -> CompletedProcess[str]:
            assert args[0] not in {self.tools[name] for name in ("clang-tidy", "cppcheck", "include-what-you-use")}, (
                "warm native analysis launched"
            )
            return native_run(args, cwd, data, timeout, env)

        with (
            patch("lintmax_cpp.engine.run", side_effect=guarded_native),
            patch("lintmax_cpp.includes.run", side_effect=guarded_native),
            patch("lintmax_cpp.preprocess.run", side_effect=AssertionError("warm preprocessing launched")),
        ):
            second, warm = run()
        assert first == second
        for tool in ("clang-tidy", "cppcheck", "IWYU"):
            assert cold[tool]["executed_context_count"] == 3, tool
            assert warm[tool]["executed_context_count"] == 0, tool
            assert warm[tool]["cached_context_count"] == 3, tool
        saved = self.root / "header.saved"
        shutil.copyfile(self.shared, saved)
        self.shared.write_text(
            self.shared.read_text() + "inline auto cachedPointer() -> int { int* pointer = nullptr; return *pointer; }\n",
        )
        third, changed = run()
        for tool in ("clang-tidy", "cppcheck", "IWYU"):
            assert changed[tool]["executed_context_count"] == 2, tool
            assert changed[tool]["cached_context_indices"] == [2], tool
        assert all(path.stat().st_mtime_ns == modified for path, modified in untouched.items()), (
            "unchanged native context cache rewritten\n"
            + json.dumps({
                "native_before": native_before,
                "native_after": {str(path): path.read_text() for path in native_files},
                "times_before": {str(path): value for path, value in native_times.items()},
                "times_after": {str(path): path.stat().st_mtime_ns for path in native_files},
                "databases": {
                    str(path): json.loads(path.read_text())
                    for path in {native.parent.parent / "cppcheck-db.json" for native in native_files}
                },
                "sources": {
                    str(path): path.read_text()
                    for path in (self.root / ".work/lintmax-cpp/cache/preprocess").glob("*/unit-*.cpp")
                },
                "models": {str(path): file_digest(path) for path in cppcheck_models(self.tools["cppcheck"])[1]},
            })
        )
        assert (
            len(
                {
                    path
                    for path in (self.root / ".work/lintmax-cpp/cache").glob("cppcheck-program/*/cppcheck-build/*.a[0-9]*")
                    if path.stat().st_mtime_ns != native_times.get(path)
                },
            )
            == 2
        )
        assert third != first
        assert any(finding.path.endswith("shared.hpp") and finding.rule != "failure" for finding in third)
        shutil.copyfile(saved, self.shared)
        restored, green = run()
        assert restored == first
        assert all(green[tool]["executed_context_count"] == 0 for tool in ("clang-tidy", "cppcheck", "IWYU"))
        require(["git", "init", "--quiet"], self.root)
        assert require(["git", "check-ignore", str(self.root / ".work/lintmax-cpp/cache/probe")], self.root)
        (WORK / "run8-cache-verdict.json").write_text(
            json.dumps({"cold": cold, "warm": warm, "changed": changed, "restored": green}, indent=2),
        )
        sys.stdout.write("Cache: 3 cold, 0 warm, 2 shared-header edits, 0 copy-restored contexts per tool\n")
        sys.stdout.flush()

    def test_native_cache_keeps_context_slots_across_reordering(self) -> None:
        calls = 0

        def execute(
            entries: list[dict[str, Any]],
            tools: dict[str, str],
            folder: Path,
        ) -> CompletedProcess[str]:
            nonlocal calls
            calls += 1
            return cppcheck_execute(entries if calls == 1 else list(reversed(entries)), tools, folder)

        with patch("lintmax_cpp.engine.cppcheck_execute", side_effect=execute):
            self.test_content_cache_replays_verdict_and_invalidates_exact_dependencies()
        assert calls == 2

    def test_idle_pool_observed_concurrency(self) -> None:
        active = 0
        maximum = 0
        lock = threading.Lock()
        started = threading.Event()

        def execute(
            args: list[str],
            cwd: Path,
            data: str | None = None,
            timeout: int = 600,
            env: dict[str, str] | None = None,
        ) -> CompletedProcess[str]:
            nonlocal active, maximum
            with lock:
                active += 1
                maximum = max(maximum, active)
                if active == 9:
                    started.set()
            try:
                assert started.wait(30), "idle worker capacity was not admitted"
                return native_run(args, cwd, data, timeout, env)
            finally:
                with lock:
                    active -= 1

        folder = self.root / "concurrency"
        folder.mkdir()
        with (
            patch("lintmax_cpp.parallel.os.cpu_count", return_value=10),
            patch("lintmax_cpp.parallel.psutil.cpu_percent", return_value=0),
            patch("lintmax_cpp.engine.run", side_effect=execute),
        ):
            completed = set()
            tidy(self.scope, self.entries * 12, self.tools, folder, fix=False, completed=completed)
        assert completed == set(range(12))
        assert maximum == 9
        (WORK / "run8-concurrency.json").write_text(
            json.dumps({"contexts": 12, "cpus": 10, "observed": maximum, "reserved": 1}),
        )
        sys.stdout.write("Native fixture: 12 contexts, 10 idle cores, observed concurrency 9, reserved core 1\n")
        sys.stdout.flush()


class CacheIdentityTests(unittest.TestCase):
    @staticmethod
    def test_cache_cannot_overwrite_tracked_inputs() -> None:
        with tempfile.TemporaryDirectory(prefix="cache-overlap-", dir=WORK) as temporary:
            root = Path(temporary)
            directory = root / ".work/lintmax-cpp/cache"
            directory.mkdir(parents=True)
            source = directory / "input.hpp"
            source.write_text("tracked input\n")
            require(["git", "init", "--quiet"], root)
            require(["git", "add", "--", str(source)], root)
            with pytest.raises(Failure, match="cache overlaps tracked inputs"):
                cache_root(root)
            assert source.read_text() == "tracked input\n"
            assert not (directory / ".gitignore").exists()

    @staticmethod
    def test_inputs_binary_and_mapping_enter_identity() -> None:
        with tempfile.TemporaryDirectory(prefix="cache-identity-", dir=WORK) as temporary:
            root = Path(temporary)
            binary = root / "compiler"
            binary.write_text("version one")
            header = root / "input.hpp"
            header.write_text("original")
            dependencies = {str(header): file_digest(header)}
            command = {"arguments": [str(binary), "unit.cpp"], "directory": str(root)}
            identity = context_identity(command, dependencies)
            entry = {**command, "lintmax-cache": {"root": str(root), "identity": identity, "digests": dependencies}}
            first = context_directory(entry, "clang-tidy", str(binary), {"mapping": "one"})
            assert context_directory(entry, "clang-tidy", str(binary), {"mapping": "two"}) != first
            assert (
                context_identity({**command, "arguments": [str(binary), "-DCHANGE=1", "unit.cpp"]}, dependencies)
                != identity
            )
            saved = root / "header.saved"
            shutil.copyfile(header, saved)
            validate_inputs(entry)
            header.write_text("changed")
            with pytest.raises(Failure, match="cache publication refused"):
                validate_inputs(entry)
            shutil.copyfile(saved, header)
            validate_inputs(entry)
            binary.write_text("version two")
            assert context_directory(entry, "clang-tidy", str(binary), {"mapping": "one"}) != first
            header.write_text("__TIME__")
            assert input_digest(header)[1]
            with patch.dict(os.environ, {"PATH": str(root)}):
                binary.chmod(0o755)
                assert context_directory(entry, "clang-tidy", "compiler", {"mapping": "one"}) is not None


class RetentionTests(unittest.TestCase):
    @staticmethod
    def test_retain_working_set() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            cache = cache_root(root)
            program = cache / "cppcheck-program" / digest("binary")
            reused = program / digest("report")
            stale = program / digest("previous")
            old = cache / "clang-tidy" / digest("old")
            new = cache / "clang-tidy" / digest("new")
            for directory in (reused, stale, old, new):
                directory.mkdir(parents=True)
            for directory in (reused, stale, old):
                write_result(directory, {})
            (old / "log").write_bytes(b"abc")
            errors = io.StringIO()

            def evaluate(*_args: object, **_options: object) -> tuple[list[Finding], dict[str, int | None]]:
                assert read_result(reused) == {}
                write_result(new, {})
                return [], {}

            with patch("lintmax_cpp.gate._evaluate", evaluate), contextlib.redirect_stderr(errors):
                gate(root, None, None, root, {}, fix=False)
            assert not old.exists(), "unused entry retained"
            assert not stale.exists(), "unused report retained"
            assert read_result(reused) == {}, "read entry lost"
            assert read_result(new) == {}, "written entry lost"
            assert errors.getvalue() == "cache: 2 entries kept, 2 entries evicted, 7 bytes freed\n"

    @staticmethod
    def test_retain_after_abort() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            old = cache_root(root) / "cover" / digest("previous")
            old.mkdir(parents=True)
            write_result(old, {})
            with patch("lintmax_cpp.gate._evaluate", side_effect=KeyboardInterrupt), pytest.raises(KeyboardInterrupt):
                gate(root, None, None, root, {}, fix=False)
            assert read_result(old) == {}, "interrupted run evicted"
            with patch("lintmax_cpp.gate._evaluate", return_value=(["failure"], {})):
                gate(root, None, None, root, {}, fix=False)
            assert read_result(old) == {}, "failed run evicted"


class CacheMutationTests(unittest.TestCase):
    @staticmethod
    def test_retention_mutations() -> None:
        for module, before, after, test, diagnostic in (
            ("gate.py", "            evict()", "            pass", "working_set", "unused entry retained"),
            ("cache.py", "_record(directory)\n    return result", "return result", "working_set", "read entry lost"),
            ("cache.py", "        _record(directory)", "        pass", "working_set", "written entry lost"),
            ("cache.py", "del _ACTIVE[root]", "_evict(root, active)", "after_abort", "interrupted run evicted"),
            ("gate.py", "if not findings:\n            evict()", "evict()", "after_abort", "failed run evicted"),
        ):
            CacheMutationTests.assert_cache_mutation((module, before, after, f"test_retain_{test}", diagnostic))

    @staticmethod
    def test_empty_marker_guard_detects_source_mutation() -> None:
        CacheMutationTests.assert_cache_mutation((
            "preprocess.py",
            'output.write(f"#\\n#line {marker[1]} {marker[2]}\\n")',
            'output.write(f"#line {marker[1]} {marker[2]}\\n")',
            "test_cppcheck_line_markers_preserve_native_identity",
            "adjacent empty line markers destabilize native hashes",
        ))

    @staticmethod
    def test_source_operand_guard_detects_source_mutation() -> None:
        CacheMutationTests.assert_cache_mutation((
            "engine.py",
            '"./" + str(source.relative_to(Path(entry["directory"]).resolve(), walk_up=True))',
            "str(source)",
            "test_cppcheck_source_operand_is_not_an_option",
            "compiler source was parsed as an option",
        ))

    @staticmethod
    def test_native_context_slot_guard_detects_source_mutation() -> None:
        CacheMutationTests.assert_cache_mutation((
            "preprocess.py",
            'stem = "unit-" + digest(command_identity) if "lintmax-cache" in entry else "unit"',
            'stem = "unit"',
            "test_native_cache_keeps_context_slots_across_reordering",
            "unchanged native context cache rewritten",
        ))

    @staticmethod
    def test_stale_header_cache_defect_is_detected() -> None:
        CacheMutationTests.assert_cache_mutation((
            "cache.py",
            '"dependencies": dependencies,',
            '"dependencies": sorted(dependencies),',
            "test_content_cache_replays_verdict_and_invalidates_exact_dependencies",
            "AssertionError: clang-tidy",
        ))

    @staticmethod
    def test_cache_identity_guard_detects_source_mutation() -> None:
        CacheMutationTests.assert_cache_mutation((
            "cache.py",
            '"config": config,',
            '"config": {},',
            "test_inputs_binary_and_mapping_enter_identity",
            "AssertionError",
        ))

    @staticmethod
    def test_dependency_path_guard_detects_source_mutation() -> None:
        CacheMutationTests.assert_cache_mutation((
            "dependencies.py",
            "lexer = shlex.shlex(text, posix=True)",
            'lexer = shlex.shlex(text.replace(chr(92), ""), posix=True)',
            "test_compiler_dependency_manifest_preserves_paths",
            "missing dependencies",
        ))

    @staticmethod
    def test_cache_overlap_guard_detects_source_mutation() -> None:
        CacheMutationTests.assert_cache_mutation((
            "cache.py",
            "if any(tracked):",
            "if False:",
            "test_cache_cannot_overwrite_tracked_inputs",
            "DID NOT RAISE",
        ))

    @staticmethod
    def assert_cache_mutation(case: tuple[str, str, str, str, str], pattern: str = "test_cache.py") -> None:
        module, before, after, test, diagnostic = case
        artifacts = Path(tempfile.mkdtemp(prefix="cache-controls-", dir=WORK))
        with tempfile.TemporaryDirectory(prefix="cache-source-", dir=WORK) as temporary:
            source = Path(temporary) / "lintmax_cpp"
            shutil.copytree(Path(lintmax_cpp.__file__).parent, source, ignore=shutil.ignore_patterns("__pycache__"))
            path = source / module
            saved = Path(temporary) / "cache.saved"
            shutil.copyfile(path, saved)
            assert path.read_text().count(before) == 1
            path.write_text(path.read_text().replace(before, after))
            statuses = []
            for phase in ("red", "restored"):
                if phase == "restored":
                    shutil.copyfile(saved, path)
                    shutil.rmtree(source / "__pycache__", ignore_errors=True)
                log = artifacts / f"{phase}.log"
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
                            pattern,
                            "-k",
                            test,
                            "-v",
                        ],
                        cwd=Path(__file__).resolve().parents[1],
                        env=dict(os.environ, PYTHONPATH=temporary),
                        stdout=output,
                        stderr=subprocess.STDOUT,
                        timeout=300,
                        check=False,
                    )
                statuses.append(result.returncode)
                text = log.read_text()
                assert "Ran 1 test in " in text
                assert "skipped" not in text.lower()
                if phase == "red":
                    assert diagnostic in text, str(log)
                else:
                    assert text.endswith("\nOK\n"), str(log)
            (artifacts / "verdict.json").write_text(json.dumps({"red": statuses[0], "restored": statuses[1]}))
            assert statuses == [1, 0]
            sys.stdout.write(f"Cache guard {test}: planted defect red; restoration by copy green\n")
            sys.stdout.flush()
