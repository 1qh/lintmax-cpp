from __future__ import annotations

import json
import os
import re
import shutil
import site
import subprocess
import sys
import tempfile
import unittest
import venv
from pathlib import Path
from typing import Any
from unittest.mock import patch

import test_cache
from test_engines import installed

import lintmax_cpp
from lintmax_cpp.cache import context_identity, executable_digest, executable_path, file_digest
from lintmax_cpp.preprocess import PreprocessPolicy, cached_source, canonical_path
from lintmax_cpp.process import WORK, compiler_environment, compiler_run

PYTHON_RUNTIME = ("VIRTUAL_ENV", "VIRTUAL_ENV_PROMPT", "PYTHONHOME", "PYTHONPATH", "UV_NATIVE_TEST")
ORCHESTRATION_RUNTIME = (
    "AI_AGENT",
    "BOOK_PY",
    "CLAUDECODE",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_FUTURE_FIELD",
    "CLAUDE_PID",
    "CODEX_FUTURE_FIELD",
    "CODEX_SESSION_ID",
    "CODEX_TOOL_CALL_ID",
    "UV_NATIVE_TEST",
    "ZELLIJ_FUTURE_FIELD",
    "ZELLIJ_PANE_ID",
)


def platform_compiler() -> str:
    result = compiler_run(["/usr/bin/xcrun", "--find", "clang++"], WORK)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def native_producer(root: Path, compiler: str, label: str) -> None:
    os.environ["PYTHONHOME"] = sys.prefix
    os.environ["PYTHONPATH"] = str(Path(sys.prefix) / "python-imports")
    source = root / "probe.cpp"
    entry = {
        "file": str(source),
        "directory": str(root),
        "arguments": [compiler, "--no-default-config", "-std=c++17", "-c", str(source)],
        "lintmax-cache": {"identity": "fixture", "root": str(root / "cache")},
    }
    result = compiler_run([compiler, "--no-default-config", "-E", "-P", str(source)], root)
    assert result.returncode == 0, result.stderr
    prepared = cached_source(
        root,
        entry,
        root / label,
        canonical_path,
        PreprocessPolicy(frozenset(), frozenset({str(source)})),
    )
    environment = compiler_run(["/usr/bin/env"], root)
    assert environment.returncode == 0
    actual = dict(line.split("=", 1) for line in environment.stdout.splitlines() if "=" in line)
    assert all(name not in actual for name in PYTHON_RUNTIME), "gate Python runtime reached native child"
    assert actual["LINTMAX_CPP_WORK"] == os.environ["LINTMAX_CPP_WORK"]
    version = compiler_run([compiler, "--version"], root)
    assert version.returncode == 0
    sys.stdout.write(
        json.dumps({
            "prefix": sys.prefix,
            "compiler": str(executable_path(compiler, root)),
            "compiler_digest": executable_digest(compiler, root),
            "unfiltered_compiler": shutil.which(compiler),
            "compiler_version": version.stdout.splitlines()[0],
            "identity": context_identity(
                {"arguments": entry["arguments"], "directory": str(root)},
                {str(source): file_digest(source)},
            ),
            "preprocess_identity": prepared["lintmax-cache"]["identity"],
            "stdout": result.stdout,
            "stderr": result.stderr,
            "retained": file_digest(Path(prepared["file"])),
            "cache_hit": json.loads((root / label / "cache.json").read_text(encoding="utf-8"))["hit"],
            "native_path": actual["PATH"],
            "custom": actual["NATIVE_ENVIRONMENT_TEST"],
        })
        + "\n",
    )


def fresh_producer(
    prefix: Path,
    root: Path,
    compiler: str,
    label: str,
    native: Path | str | None = None,
) -> dict[str, Any]:
    environment = dict(os.environ)
    environment.pop("PYTHONHOME", None)
    environment.update({
        "VIRTUAL_ENV": str(prefix),
        "VIRTUAL_ENV_PROMPT": prefix.name,
        "UV_NATIVE_TEST": str(prefix),
        "PYTHONPATH": os.pathsep.join([str(Path(lintmax_cpp.__file__).resolve().parent.parent), *site.getsitepackages()]),
        "PATH": os.pathsep.join([str(prefix / "bin"), *([] if native is None else [str(native)]), environment["PATH"]]),
        "LINTMAX_CPP_WORK": str(WORK),
        "NATIVE_ENVIRONMENT_TEST": "preserved",
    })
    result = subprocess.run(
        [str(prefix / "bin/python"), str(Path(__file__).resolve()), str(root), compiler, label],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


class NativeEnvironmentTests(unittest.TestCase):
    @staticmethod
    def test_orchestration_metadata_keeps_native_verdict_cached() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "probe.cpp"
            source.write_text("int value = 42;\n", encoding="utf-8")
            entry = {
                "file": str(source),
                "directory": str(root),
                "arguments": [tools["clang++"], "--no-default-config", "-std=c++17", "-c", str(source)],
                "lintmax-cache": {"identity": "fixture", "root": str(root / "cache")},
            }
            outputs = []
            for index in range(2):
                controlled = dict.fromkeys(ORCHESTRATION_RUNTIME, f"orchestrator-{index}")
                controlled["CUSTOM_NATIVE_CONFIG"] = "preserved"
                with patch.dict(os.environ, controlled):
                    result = compiler_run([tools["clang++"], "--no-default-config", "-E", "-P", str(source)], root)
                    assert result.returncode == 0, result.stderr
                    child = compiler_run(["/usr/bin/env"], root)
                    assert child.returncode == 0
                    actual = dict(line.split("=", 1) for line in child.stdout.splitlines() if "=" in line)
                    assert all(name not in actual for name in ORCHESTRATION_RUNTIME)
                    for name in ("HOME", "PATH", "LANG", "LC_ALL", "SDKROOT", "CUSTOM_NATIVE_CONFIG"):
                        if name in compiler_environment():
                            assert actual[name] == compiler_environment()[name]
                    prepared = cached_source(
                        root,
                        entry,
                        root / str(index),
                        canonical_path,
                        PreprocessPolicy(frozenset(), frozenset({str(source)})),
                    )
                    outputs.append({
                        "identity": context_identity(
                            {"arguments": entry["arguments"]},
                            {str(source): file_digest(source)},
                        ),
                        "preprocess_identity": prepared["lintmax-cache"]["identity"],
                        "hit": json.loads((root / str(index) / "cache.json").read_text())["hit"],
                        "stdout": result.stdout,
                        "stderr": result.stderr,
                    })
            assert outputs[0]["identity"] == outputs[1]["identity"]
            assert outputs[0]["preprocess_identity"] == outputs[1]["preprocess_identity"]
            assert not outputs[0]["hit"]
            assert outputs[1]["hit"], "orchestration metadata re-executed native preprocessing"
            assert outputs[0]["stdout"] == outputs[1]["stdout"] == "int value = 42;\n"
            assert (outputs[0]["stderr"], outputs[1]["stderr"]) == ("", "")

    @staticmethod
    def test_native_temporary_outputs_use_owned_work() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            inherited = root / "inherited"
            inherited.mkdir()
            source = root / "temporary.cpp"
            source.write_text("int main() { return 0; }\n")
            environment = {**os.environ, "TMPDIR": str(inherited)}
            child = compiler_run(["/usr/bin/env"], root, env=environment)
            assert child.returncode == 0
            actual = dict(line.split("=", 1) for line in child.stdout.splitlines() if "=" in line)
            assert Path(actual["TMPDIR"]).resolve().is_relative_to(WORK.resolve())
            result = compiler_run(
                [tools["clang++"], "--no-default-config", "-###", str(source), "-o", str(root / "application")],
                root,
                env=environment,
            )
            assert result.returncode == 0, result.stderr
            objects = re.findall(r'"-o" "([^"\n]+\.o)"', result.stderr)
            assert objects, result.stderr
            label = "owned" if actual["TMPDIR"] == str(WORK) else "inherited"
            (WORK / f"run18-native-temp-{label}.json").write_text(
                json.dumps({
                    "child_tmpdir": actual["TMPDIR"],
                    "temporary_objects": objects,
                    "inherited_tmpdir": str(inherited),
                    "work": str(WORK),
                }),
            )
            assert actual["TMPDIR"] == str(WORK)
            assert all(Path(name).parent == WORK for name in objects)

    @staticmethod
    def test_fresh_gate_interpreters_share_actual_native_cache() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            first, second = root / "runner-a", root / "runner-b"
            for prefix in (first, second):
                venv.EnvBuilder(with_pip=False, symlinks=True).create(prefix)
            (root / "probe.cpp").write_text("int value = 42;\n", encoding="utf-8")
            before = fresh_producer(first, root, tools["clang++"], "first")
            after = fresh_producer(second, root, tools["clang++"], "second")
            assert before["prefix"] != after["prefix"]
            assert before["identity"] == after["identity"], "gate interpreter changed native context identity"
            assert before["preprocess_identity"] == after["preprocess_identity"]
            assert not before["cache_hit"]
            assert after["cache_hit"], "unchanged second interpreter launched native preprocessing"
            assert before["stdout"] == after["stdout"] == "int value = 42;\n"
            assert before["stderr"] == after["stderr"]
            assert not after["stderr"]
            assert before["retained"] == after["retained"]
            assert before["native_path"] == after["native_path"]
            assert before["custom"] == after["custom"] == "preserved"
            (WORK / "run18-native-environment-proof.json").write_text(
                json.dumps({"first": before, "second": after}, indent=2),
                encoding="utf-8",
            )

    @staticmethod
    def test_other_path_compiler_selection_remains_in_native_identity() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            prefix = root / "runner"
            venv.EnvBuilder(with_pip=False, symlinks=True).create(prefix)
            (root / "probe.cpp").write_text("int value = 42;\n", encoding="utf-8")
            outputs = []
            for index, compiler in enumerate((platform_compiler(), tools["clang++"])):
                directory = root / f"native-{index}"
                directory.mkdir()
                (directory / "native-compiler").symlink_to(compiler)
                outputs.append(fresh_producer(prefix, root, "native-compiler", f"native-{index}-analysis", directory))
            assert outputs[0]["compiler"] != outputs[1]["compiler"]
            assert outputs[0]["identity"] != outputs[1]["identity"]
            assert outputs[0]["preprocess_identity"] != outputs[1]["preprocess_identity"]
            assert not any(output["cache_hit"] for output in outputs)
            assert outputs[0]["stdout"] == outputs[1]["stdout"]

    @staticmethod
    def test_gate_bin_shadow_is_not_hashed_as_executed_compiler() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            prefix, retained = root / "runner", root / "native"
            compiler = platform_compiler()
            venv.EnvBuilder(with_pip=False, symlinks=True).create(prefix)
            retained.mkdir()
            (prefix / "bin/native-compiler").symlink_to(tools["clang++"])
            (retained / "native-compiler").symlink_to(compiler)
            (root / "probe.cpp").write_text("int value = 42;\n", encoding="utf-8")
            actual = fresh_producer(prefix, root, "native-compiler", "shadow", retained)
            expected = compiler_run([compiler, "--version"], root)
            assert actual["unfiltered_compiler"] == str(prefix / "bin/native-compiler")
            assert actual["compiler"] == str(Path(compiler).resolve()), "hashed compiler differs from executed compiler"
            assert actual["compiler_digest"] == executable_digest(compiler, root)
            assert actual["compiler_version"] == expected.stdout.splitlines()[0]

    @staticmethod
    def test_only_actual_gate_path_and_runtime_fields_are_removed() -> None:
        other = str(WORK / "another-venv/bin")
        environment = {
            "PATH": os.pathsep.join([
                str(Path(sys.prefix) / "bin"),
                str(Path(sys.prefix) / "Scripts"),
                other,
                "",
                "relative/bin",
            ]),
            "VIRTUAL_ENV": str(WORK / "another-venv"),
            "VIRTUAL_ENV_PROMPT": "prompt",
            "PYTHONHOME": "python-home",
            "PYTHONPATH": "python-path",
            "UV_NATIVE_TEST": "runner",
            "CPATH": "ambient",
            "CCC_OVERRIDE_OPTIONS": "ambient",
            "HOME": "home",
            "LANG": "locale",
            "SDKROOT": "sdk",
            "CUSTOM_NATIVE_CONFIG": "custom",
            "PYTHONSAFEPATH": "safe",
            "PYTHONDONTWRITEBYTECODE": "bytecode",
            "LINTMAX_CPP_WORK": str(WORK),
        }
        actual = compiler_environment(environment)
        assert all(name not in actual for name in (*PYTHON_RUNTIME, "CPATH", "CCC_OVERRIDE_OPTIONS"))
        assert actual["PATH"] == os.pathsep.join([other, "", "relative/bin"])
        executed = compiler_run(["/usr/bin/env"], WORK, env=environment)
        assert executed.returncode == 0
        emitted = dict(line.split("=", 1) for line in executed.stdout.splitlines() if "=" in line)
        assert all(name not in emitted for name in (*PYTHON_RUNTIME, "CPATH", "CCC_OVERRIDE_OPTIONS"))
        assert emitted["PATH"] == actual["PATH"]
        for name in (
            "HOME",
            "LANG",
            "SDKROOT",
            "CUSTOM_NATIVE_CONFIG",
            "LINTMAX_CPP_WORK",
            "PYTHONSAFEPATH",
            "PYTHONDONTWRITEBYTECODE",
        ):
            assert actual[name] == environment[name]
            assert emitted[name] == environment[name]

    @staticmethod
    def test_explicit_executable_paths_keep_their_meaning() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            executable = root / "native/compiler"
            executable.parent.mkdir()
            executable.write_text("fixture executable\n", encoding="utf-8")
            assert executable_path(str(executable), root / "different-directory") == executable.resolve()
            assert executable_path("native/compiler", root) == executable.resolve()

    @staticmethod
    def test_relative_and_empty_path_entries_use_native_child_directory() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            prefix = root / "runner"
            venv.EnvBuilder(with_pip=False, symlinks=True).create(prefix)
            compiler = platform_compiler()
            (root / "probe.cpp").write_text("int value = 42;\n", encoding="utf-8")
            for index, relative in enumerate(("relative-bin", "")):
                directory = root / relative
                if relative:
                    directory.mkdir()
                (directory / "native-compiler").symlink_to(compiler)
                actual = fresh_producer(prefix, root, "native-compiler", f"lookup-{index}", relative)
                assert actual["compiler"] == str(Path(compiler).resolve())
                assert actual["stdout"] == "int value = 42;\n"
                assert relative in actual["native_path"].split(os.pathsep)


class NativeEnvironmentMutationTests(unittest.TestCase):
    @staticmethod
    def test_orchestration_prefix_guard() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "process.py",
                "not name.startswith(COMPILER_RUNTIME_PREFIXES)",
                'not name.startswith("UV_")',
                "test_orchestration_metadata_keeps_native_verdict_cached",
                "AssertionError",
            ),
            pattern="test_native_environment.py",
        )

    @staticmethod
    def test_orchestration_field_guard() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "process.py",
                '    "AI_AGENT",\n',
                "",
                "test_orchestration_metadata_keeps_native_verdict_cached",
                "AssertionError",
            ),
            pattern="test_native_environment.py",
        )

    @staticmethod
    def test_native_temporary_output_guard() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "process.py",
                '    environment["TMPDIR"] = str(WORK)\n',
                "",
                "test_native_temporary_outputs_use_owned_work",
                "AssertionError",
            ),
            pattern="test_native_environment.py",
        )


if __name__ == "__main__":
    if len(sys.argv) != 4:
        msg = "provide producer directory, compiler and probe name"
        raise SystemExit(msg)
    native_producer(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
