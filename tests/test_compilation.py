from __future__ import annotations

import json
import os
import shlex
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
from lintmax_cpp.compilation import normalize_entry
from lintmax_cpp.dependencies import affected, scanner_entries
from lintmax_cpp.engine import cppcheck_entry, database, diagnostic_entry, tidy
from lintmax_cpp.includes import baseline_arg, compiler_args, suggestions
from lintmax_cpp.preprocess import PreprocessPolicy, cppcheck_source, preprocess_arguments
from lintmax_cpp.process import COMPILER_ENVIRONMENT, WORK, Failure, compiler_require, run
from lintmax_cpp.scope import Scope
from lintmax_cpp.toolchain import ensure_latest


class CompilationTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="compilation-", dir=WORK)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.build = self.root / "build"
        self.build.mkdir()
        (self.build / "CMakeCache.txt").write_text(f"CMAKE_HOME_DIRECTORY:INTERNAL={self.root}\n")
        self.entry: dict[str, Any] = {
            "directory": ".",
            "file": "generated.cpp",
            "arguments": ["clang++", "-DNAME=with spaces", "-c", "generated.cpp"],
            "output": "generated.o",
        }

    def test_spec_valid_generated_and_relative_entries(self) -> None:
        scope = Scope(self.root, {"changed.hpp": None}, None)
        (self.root / "changed.hpp").write_text("struct Changed {};\n")
        command = {**self.entry, "command": shlex.join(self.entry["arguments"])}
        command.pop("arguments")
        link = self.root / "linked"
        link.symlink_to(self.build, target_is_directory=True)
        shapes = [self.entry, command, {**self.entry, "directory": str(link)}]
        database_path = self.build / "compile_commands.json"
        database_path.write_text(json.dumps(shapes))
        entries = database(scope, self.build)
        assert len(entries) == len(shapes)
        for original, entry in zip(shapes, entries, strict=True):
            directory = self.build if original["directory"] == "." else link
            assert entry["directory"] == str(directory)
            assert entry["file"] == str(directory / "generated.cpp")
            assert entry["arguments"] == self.entry["arguments"]
            assert entry["output"] == "generated.o"
            assert not Path(entry["file"]).exists()
        assert entries[0] == entries[1]
        lexical = normalize_entry({**self.entry, "directory": str(link / "..")}, self.build)
        assert lexical["directory"] == str(link / "..")
        source = self.root / "main.cpp"
        source.write_text("int main() { return 0; }\n")
        relative_source = {**self.entry, "file": "../main.cpp", "arguments": ["clang++", "-c", "../main.cpp"]}
        database_path.write_text(json.dumps([relative_source]))
        selected = database(Scope(self.root, {"main.cpp": None}, None), self.build)
        assert len(selected) == 1
        assert selected[0]["file"] == str(self.build / ".." / "main.cpp")

    def test_missing_generated_input_still_blocks_analysis(self) -> None:
        tools = ensure_latest()
        entry = normalize_entry(self.entry, self.build)
        entry["arguments"][0] = tools["clang++"]
        with pytest.raises(Failure, match=r"no such file|does not exist|cannot find"):
            affected(Scope(self.root, {"generated.cpp": None}, None), [entry], tools, self.build, {})

    def test_invalid_arguments_fail_without_command_fallback(self) -> None:
        for arguments in ([], [""], ["clang++", 3], "clang++ generated.cpp"):
            with self.subTest(arguments=arguments), pytest.raises(Failure, match="invalid compilation entry arguments"):
                normalize_entry({**self.entry, "arguments": arguments, "command": "clang++ generated.cpp"}, self.build)

    def test_every_argument_adapter_preserves_explicit_include_paths(self) -> None:
        tools = ensure_latest()
        own = self.root / "own"
        extra = self.root / "extra"
        own.mkdir()
        extra.mkdir()
        flags = ["-I", str(own), f"-I{extra}", "-isystem", str(extra), "-iquote", str(own), "-F", str(extra)]
        entry = normalize_entry({**self.entry, "directory": str(self.root)}, self.build)
        entry["arguments"] = [tools["clang++"], *flags, "-c", entry["file"], "-o", "generated.o"]
        diagnostic = diagnostic_entry(entry, "c++23")
        adapters = {
            "diagnostic": diagnostic["arguments"],
            "scanner": scanner_entries([diagnostic], tools)[0]["arguments"],
            "IWYU": compiler_args(diagnostic),
            "cppcheck": cppcheck_entry(diagnostic)["arguments"],
            "preprocessor": preprocess_arguments(diagnostic["arguments"], Path(diagnostic["directory"])),
        }
        baseline = self.root / "baseline"
        baseline.mkdir()
        mapped = [baseline_arg(argument, self.root, baseline) for argument in diagnostic["arguments"]]
        adapters["baseline"] = mapped
        for name, arguments in adapters.items():
            with self.subTest(adapter=name):
                start = arguments.index("-I")
                assert arguments[start : start + len(flags)] == flags
                assert arguments.count(str(extra)) == 2
                assert f"-I{extra}" in arguments
                assert sum(argument.startswith(("-I", "-F", "-isystem", "-iquote")) for argument in arguments) == 5

    def test_ambient_includes_cannot_enter_any_native_stage(self) -> None:
        tools = ensure_latest()
        own = self.root / "own"
        rogue = self.root / "rogue"
        own.mkdir()
        rogue.mkdir()
        header = rogue / "stddef.h"
        header.write_text('#error "ambient include escaped compilation database"\n')
        (own / "probe.hpp").write_text("inline constexpr int own_value = 7;\n")
        source = self.root / "probe.cpp"
        source.write_text("#include <stddef.h>\n#include <probe.hpp>\nint value() { return own_value; }\n")
        entry = normalize_entry({**self.entry, "directory": str(self.root), "file": str(source)}, self.build)
        entry["arguments"] = [tools["clang++"], "-isystem", str(own), "-c", str(source)]
        entry = diagnostic_entry(entry, "c++23")
        scope = Scope(self.root, {"probe.cpp": None}, None)
        command = [tools["clang++"], "-E", *compiler_args(entry)]
        saved = self.root / "probe.saved"
        shutil.copyfile(header, saved)
        with patch.dict(os.environ, {name: str(rogue) for name in COMPILER_ENVIRONMENT if name != "CCC_OVERRIDE_OPTIONS"}):
            red = run(command, self.root)
            assert red.returncode != 0
            assert "ambient include escaped" in red.stderr
            shutil.copyfile(saved, header)
            assert "own_value = 7" in compiler_require(command, self.root)
            selected, covered = affected(scope, [entry], tools, self.build, {})
            assert selected == [entry]
            assert covered == {str(source)}
            report = json.loads((self.build / "dependency-report.json").read_text())
            assert str(header) not in report["translation-units"][0]["commands"][0]["file-deps"]
            completed: set[int] = set()
            tidy(scope, [entry], tools, self.build, fix=False, completed=completed)
            assert completed == {0}
            suggestions(entry, tools["include-what-you-use"], [])
            prepared = cppcheck_source(
                self.root,
                entry,
                self.build / "preprocessed",
                policy=PreprocessPolicy(frozenset(), frozenset({str(source)})),
            )
            assert "ambient include escaped" not in Path(prepared["file"]).read_text(encoding="utf-8")
        sys.stdout.write("native includes: ambient path red; entry-only scanner, tidy, IWYU and preprocessing green\n")


class CompilationMutationTests(unittest.TestCase):
    @staticmethod
    def test_entry_and_include_guards_detect_source_mutations() -> None:
        artifacts = Path(tempfile.mkdtemp(prefix="compilation-controls-", dir=WORK))
        ambient = "test_ambient_includes_cannot_enter_any_native_stage"
        entries = "test_spec_valid_generated_and_relative_entries"
        cases = {
            "generated": (
                "compilation.py",
                "    normalized = {**entry,",
                (
                    '    if not (working / filename).is_file():\n        raise Failure("invalid compilation entry")\n'
                    "    normalized = {**entry,"
                ),
                entries,
            ),
            "relative": ("compilation.py", "build.absolute() / directory", "build.absolute()", entries),
            "source-path": (
                "engine.py",
                'if str(Path(entry["file"]).resolve()) in wanted',
                'if entry["file"] in wanted',
                entries,
            ),
            "scanner": ("dependencies.py", "compiler_require as require", "require", ambient),
            "tidy": ("engine.py", "compiler_run as run", "run", ambient),
            "IWYU": ("includes.py", "compiler_run as run", "run", ambient),
            "preprocessor": ("preprocess.py", "compiler_run as run", "run", ambient),
            "extra-path": (
                "includes.py",
                "    return original[1:]\n",
                '    return [*original[1:], "-I/planted-extra-include"]\n',
                "test_every_argument_adapter_preserves_explicit_include_paths",
            ),
        }
        results = []
        for name, (module, before, after, test) in cases.items():
            with tempfile.TemporaryDirectory(prefix="compilation-source-", dir=WORK) as temporary:
                source = Path(temporary) / "lintmax_cpp"
                shutil.copytree(Path(lintmax_cpp.__file__).parent, source, ignore=shutil.ignore_patterns("__pycache__"))
                path = source / module
                original = path.read_text()
                assert original.count(before) == 1
                saved = Path(temporary) / "source.saved"
                shutil.copyfile(path, saved)
                path.write_text(original.replace(before, after, 1))
                statuses = []
                for phase in ("red", "restored"):
                    if phase == "restored":
                        shutil.copyfile(saved, path)
                        shutil.rmtree(source / "__pycache__", ignore_errors=True)
                    log = artifacts / f"{name}-{phase}.log"
                    with log.open("w") as output:
                        status = subprocess.run(
                            [
                                sys.executable,
                                "-m",
                                "unittest",
                                "discover",
                                "-s",
                                "tests",
                                "-p",
                                "test_compilation.py",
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
                        ).returncode
                    statuses.append(status)
                    text = log.read_text()
                    assert "Ran 1 test in " in text, str(log)
                    assert "skipped" not in text.lower(), str(log)
                    if phase == "red":
                        assert "FAIL:" in text or "ERROR:" in text, str(log)
                        assert "NameError" not in text, str(log)
                        assert "ImportError" not in text, str(log)
                    else:
                        assert text.endswith("\nOK\n") or "\nOK\n" in text, str(log)
                results.append({"control": name, "red_exit": statuses[0], "restored_exit": statuses[1]})
                (artifacts / "verdict.json").write_text(json.dumps(results, indent=2) + "\n")
                assert statuses == [1, 0], str(artifacts)
                sys.stdout.write(f"compilation guard {name}: planted source defect red; copy restoration green\n")
                sys.stdout.flush()
