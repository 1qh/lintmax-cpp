from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import pytest
from test_engines import installed

from lintmax_cpp.dependencies import compiler_dependencies, native_command_record, needs_native_command
from lintmax_cpp.includes import include_entry, iwyu_arguments
from lintmax_cpp.preprocess import PreprocessPolicy, cached_source, canonical_path, preprocess_arguments
from lintmax_cpp.process import WORK, Failure, compiler_run, require


def gcc_compiler() -> str:
    brew = shutil.which("brew")
    if brew is None:
        msg = "Homebrew required to locate GCC fixture compiler"
        raise Failure(msg)
    directory = Path(require([brew, "--prefix"], WORK).strip()) / "bin"
    candidates = [path for path in directory.glob("g++-*") if path.name.removeprefix("g++-").isdigit()]
    if not candidates:
        msg = "missing GCC response fixture compiler; install with brew install gcc"
        raise Failure(msg)
    return str(max(candidates, key=lambda path: int(path.name.removeprefix("g++-"))))


class ResponseInputTests(unittest.TestCase):
    @staticmethod
    def test_time_macro_in_response_prevents_cache_reuse() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source, response = root / "probe.cpp", root / "flags.rsp"
            source.write_text("const char* stamp = STAMP;\n")
            response.write_text("-DSTAMP=__TIME__\n")
            entry = {
                "file": str(source),
                "directory": temporary,
                "arguments": [tools["clang++"], "--no-default-config", "@" + str(response), "-c", str(source)],
                "lintmax-cache": {"root": str(root / "cache"), "identity": "strict"},
            }
            first = include_entry(entry, tools["include-what-you-use"])
            second = include_entry(entry, tools["include-what-you-use"])
            assert first["lintmax-cache"]["dependencies"] == second["lintmax-cache"]["dependencies"]
            assert first["lintmax-cache"]["identity"] != second["lintmax-cache"]["identity"], (
                "time macro reused native key"
            )

    @staticmethod
    def test_native_command_capture_requires_inputs_that_can_expand() -> None:
        ordinary = ["clang", "--no-default-config", "source.cpp"]
        assert not needs_native_command(ordinary)
        assert needs_native_command([*ordinary, "@options.rsp"])
        assert needs_native_command([*ordinary, "--config=flags.cfg"])
        assert needs_native_command(["clang", "source.cpp"])

    @staticmethod
    def test_missing_or_malformed_native_command_fails_with_named_reason() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            path = root / "command.json"
            entry = {"file": str(root / "source.cpp")}
            valid = {"directory": temporary, "file": entry["file"], "arguments": ["clang", entry["file"]]}
            path.write_text(json.dumps(valid) + ",\n")
            assert native_command_record(path, entry) == valid
            for content in ("{}", "1", '{"arguments": []}'):
                path.write_text(content)
                with pytest.raises(Failure, match="invalid native compilation command"):
                    native_command_record(path, entry)
            path.unlink()
            with pytest.raises(Failure, match="invalid native compilation command"):
                native_command_record(path, entry)

    def test_nested_response_changes_iwyu_key_and_raw_output(self) -> None:
        self.iwyu_case("response")

    def test_explicit_config_changes_iwyu_key_and_raw_output(self) -> None:
        self.iwyu_case("config")

    @staticmethod
    def iwyu_case(kind: str) -> None:
        tools = installed()
        executable = tools["include-what-you-use"]
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "probe.cpp"
            source.write_text("#include <vector>\n#if USE\nstd::vector<int> values;\n#endif\nint main() { return 0; }\n")
            nested = root / "nested options.rsp"
            outer = root / "outer.rsp"
            outer.write_text('@"nested options.rsp"\n')
            config = root / "flags.cfg"
            flag = "@" + str(outer) if kind == "response" else "--config=" + str(config)
            entry = {
                "file": str(source),
                "directory": temporary,
                "arguments": [tools["clang++"], "--no-default-config", "-std=c++17", flag, "-c", str(source)],
                "lintmax-cache": {"root": str(root / "cache"), "identity": "strict"},
            }
            identities, outputs, dependencies = [], [], []
            for value in (0, 1):
                (nested if kind == "response" else config).write_text(f"-DUSE={value}\n")
                prepared = include_entry(entry, executable)
                identities.append(prepared["lintmax-cache"]["identity"])
                dependencies.append(prepared["lintmax-cache"]["dependencies"])
                result = compiler_run([executable, *iwyu_arguments(entry, executable)], root)
                assert result.returncode == 0, result.stderr
                outputs.append(result.stdout + result.stderr)
            assert dependencies[0] == dependencies[1], "fixture changed compiler dependency inventory"
            assert "- #include <vector>" in outputs[0]
            assert "- #include <vector>" not in outputs[1]
            assert identities[0] != identities[1], "native command input edit reused stale IWYU key"

    def test_nested_response_changes_clang_preprocessing(self) -> None:
        self.preprocess_case(installed()["clang++"], "response")

    def test_nested_response_changes_gcc_preprocessing(self) -> None:
        self.preprocess_case(gcc_compiler(), "response")

    def test_implicit_config_changes_clang_preprocessing(self) -> None:
        self.preprocess_case(installed()["clang++"], "implicit")

    @staticmethod
    def preprocess_case(compiler: str, kind: str) -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "probe.cpp"
            source.write_text("#if VALUE\nint value = 1;\n#else\nint value = 0;\n#endif\n")
            nested, outer = root / "nested flags.rsp", root / "outer.rsp"
            outer.write_text('@"nested flags.rsp"\n')
            configuration = root / "configuration"
            configuration.mkdir()
            target = nested if kind == "response" else configuration / "clang++.cfg"
            flag = "@" + str(outer) if kind == "response" else "--config-user-dir=" + str(configuration)
            entry = {
                "file": str(source),
                "directory": temporary,
                "arguments": [compiler, "-std=c++17", flag, "-c", str(source)],
                "lintmax-cache": {"root": str(root / "cache"), "identity": "strict"},
            }
            policy = PreprocessPolicy(frozenset(), frozenset({str(source)}))
            target.write_text("-DVALUE=0\n")
            first = cached_source(root, entry, root / "first", canonical_path, policy)
            target.write_text("-DVALUE=1\n")
            second = cached_source(root, entry, root / "second", canonical_path, policy)
            assert first["file"] != second["file"], "native command input edit reused stale compiler preprocessing"
            assert Path(first["file"]).read_text(encoding="utf-8") != Path(second["file"]).read_text(encoding="utf-8")
            target.write_text("-DVALUE=0\n")
            restored = cached_source(root, entry, root / "restored", canonical_path, policy)
            assert restored["file"] == first["file"]
            assert json.loads((root / "restored/cache.json").read_text(encoding="utf-8"))["hit"]
            commands = []
            for _ in range(2):
                resolved = {}
                compiler_dependencies(
                    entry,
                    preprocess_arguments(entry["arguments"], Path(entry["directory"])),
                    resolved=resolved,
                )
                commands.append(resolved)
            assert commands[0] == commands[1], "native command expansion is nondeterministic"
            assert "VALUE=0" in json.dumps(commands[0])
