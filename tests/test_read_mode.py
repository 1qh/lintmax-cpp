from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from typing import override

import pytest
import test_cache

from lintmax_cpp.driver_reader import ANCHORS, driver_prefix, driver_sources
from lintmax_cpp.process import WORK, Failure, compiler_require, require
from lintmax_cpp.read_mode import llvm_prefix, option_parser, read_arguments


class _ParserFixture(unittest.TestCase):
    @staticmethod
    @override
    def setUpClass() -> None:
        option_parser()


class ReadModeTests(_ParserFixture):
    @staticmethod
    def test_native_option_boundaries() -> None:
        cases = (
            (
                ("-Xclang", "-emit-pch", "-Xclang", "-include", "-Xclang", "keep.h", "main.cpp"),
                ("-Xclang", "-include", "-Xclang", "keep.h", "main.cpp"),
            ),
            (("-Xclang=-emit-pch", "main.cpp"), ("main.cpp",)),
            (("-I", "-S", "-S", "main.cpp"), ("-I", "-S", "main.cpp")),
            (
                ("-Xclang", "-include", "-Xclang", "-emit-pch", "main.cpp"),
                ("-Xclang", "-include", "-Xclang", "-emit-pch", "main.cpp"),
            ),
            (("-S", "--", "-emit-pch", "-S"), ("--", "-emit-pch", "-S")),
            (("-Xclang=-include", "-Xclang=keep.h", "main.cpp"), ("-Xclang=-include", "-Xclang=keep.h", "main.cpp")),
            (("-I", "--", "-S", "main.cpp"), ("-I", "--", "main.cpp")),
            (("-I", "-o", "-o", "--", "-S", "main.cpp"), ("-I", "-o", "main.cpp")),
            (("-include-pch", "keep.pch", "-MD", "-MF", "deps.d", "main.cpp"), ("-include-pch", "keep.pch", "main.cpp")),
            (("-std=c++17", "main.cpp"), ("-std=c++17", "main.cpp")),
            (
                ("-Xclang=-o", "-Xclang=out.o", "-Xclang", "-dependency-file", "-Xclang", "deps.d", "main.cpp"),
                ("main.cpp",),
            ),
            (
                ("-fmodule-output=out.pcm", "-fmodule-file=keep.pcm", "-MJ", "db.json", "main.cpp"),
                ("-fmodule-file=keep.pcm", "main.cpp"),
            ),
        )
        for original, expected in cases:
            assert read_arguments(["c++", *original], WORK) == ["c++", *expected]

    @staticmethod
    def test_native_preprocessing_replaces_pch_action() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            directory = Path(temporary)
            header = directory / "forced.h"
            source = directory / "main.cpp"
            output_file = directory / "original.o"
            dependency_file = directory / "original.d"
            output_file.write_text("object sentinel", encoding="utf-8")
            dependency_file.write_text("dependency sentinel", encoding="utf-8")
            header.write_text("#define OBSERVED 73\n", encoding="utf-8")
            source.write_text("int observed = OBSERVED;\n", encoding="utf-8")
            original = [
                str(llvm_prefix() / "bin/clang++"),
                "--no-default-config",
                "-Xclang",
                "-emit-pch",
                "-Xclang",
                "-include",
                "-Xclang",
                str(header),
                "-x",
                "c++-header",
                "-MD",
                "-MF",
                str(dependency_file),
                "-MT",
                "original-target",
                "-o",
                str(output_file),
                str(source),
            ]
            normalized = read_arguments(original, directory)
            dependencies = compiler_require([normalized[0], "-M", "-MT", "lintmax", *normalized[1:]], directory)
            assert dependencies.startswith("lintmax:")
            assert str(header) in dependencies
            output = compiler_require([normalized[0], "-E", *normalized[1:]], directory)
            assert "int observed = 73;" in output
            assert output_file.read_text(encoding="utf-8") == "object sentinel"
            assert dependency_file.read_text(encoding="utf-8") == "dependency sentinel"

    @staticmethod
    def test_action_filter_guard() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "read_mode.py",
                "option.matches(clang::options::OPT_Action_Group)",
                "false",
                "test_native_option_boundaries",
                "AssertionError",
            ),
            "test_read_mode.py",
        )

    @staticmethod
    def test_response_expansion_guard() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "read_mode.py",
                "clang::driver::expandResponseFiles(expanded, cl, allocator)",
                "llvm::Error::success()",
                "test_nested_response_action_uses_entry_directory",
                "AssertionError",
            ),
            "test_read_mode.py",
        )

    @staticmethod
    def test_forwarded_dependency_destination_guard() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "read_mode.py",
                "option.matches(clang::options::OPT_dependency_file)",
                "false",
                "test_forwarded_output_sentinels",
                "AssertionError",
            ),
            "test_read_mode.py",
        )

    @staticmethod
    def test_output_destination_guard() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "read_mode.py",
                "option.matches(clang::options::OPT_o)",
                "false",
                "test_native_preprocessing_replaces_pch_action",
                "AssertionError",
            ),
            "test_read_mode.py",
        )

    @staticmethod
    def test_relaxed_warnings_preserve_option_operands() -> None:
        arguments = ["c++", "-I", "-Werror", "-Weverything", "-Werror", "-Wconversion", "main.cpp"]
        assert read_arguments(arguments, WORK) == arguments
        assert read_arguments(arguments, WORK, relaxed=True) == ["c++", "-I", "-Werror", "-Wconversion", "main.cpp"]

    @staticmethod
    def test_gcc_preprocessing_retains_source() -> None:
        prefix = Path(require(["brew", "--prefix", "gcc"], WORK).strip())
        compilers = sorted((prefix / "bin").glob("g++-*"))
        assert compilers
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            directory = Path(temporary)
            source = directory / "main.cpp"
            source.write_text("int visible = VALUE;\n", encoding="utf-8")
            compiler = directory / "clang++"
            compiler.symlink_to(compilers[-1])
            (directory / "clang++.cfg").write_text("-Xclang -emit-pch -DWRONG_FRONTEND=1\n", encoding="utf-8")
            (directory / "inner.rsp").write_text("-std=c++17 -DVALUE=41 main.cpp", encoding="utf-8")
            (directory / "outer.rsp").write_text("-S @inner.rsp", encoding="utf-8")
            normalized = read_arguments([str(compiler), "@outer.rsp"], directory)
            assert normalized == [str(compiler), "-std=c++17", "-DVALUE=41", "main.cpp"]
            dependencies = compiler_require([normalized[0], "-M", "-MT", "lintmax", *normalized[1:]], directory)
            assert dependencies.startswith("lintmax:")
            output = compiler_require([normalized[0], "-E", *normalized[1:]], directory)
            assert "int visible = 41;" in output

    @staticmethod
    def test_gcc_family_config_guard() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "read_mode.py",
                "kind = native_command_kind(executable, executable_digest(arguments[0], directory))",
                'kind = "clang"',
                "test_gcc_preprocessing_retains_source",
                "AssertionError",
            ),
            "test_read_mode.py",
        )

    @staticmethod
    def test_native_driver_actions_and_terminator() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            directory = Path(temporary)
            source = directory / "-emit-pch"
            source.write_text("int visible = 19;\n", encoding="utf-8")
            for action in ("-S", "-c"):
                original = [
                    str(llvm_prefix() / "bin/clang++"),
                    "--no-default-config",
                    action,
                    "-x",
                    "c++",
                    "--",
                    "./-emit-pch",
                ]
                normalized = read_arguments(original, directory)
                output = compiler_require([normalized[0], "-E", *normalized[1:]], directory)
                assert "int visible = 19;" in output

    @staticmethod
    def test_native_parser_reports_missing_operand() -> None:
        with pytest.raises(Failure, match="exit 2"):
            read_arguments(["c++", "-I"], WORK)

    @staticmethod
    def test_parser_preserves_frontend_include_operand() -> None:
        arguments = ["c++", "-Xclang", "-include", "-Xclang", "-emit-pch"]
        assert read_arguments(arguments, WORK) == arguments

    @staticmethod
    def test_nested_response_action_uses_entry_directory() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            directory = Path(temporary)
            (directory / "inner.rsp").write_text("-Xclang -emit-pch -DOBSERVED=73", encoding="utf-8")
            (directory / "outer.rsp").write_text('@inner.rsp -I "space dir" -x c++-header main.cpp', encoding="utf-8")
            source = directory / "main.cpp"
            source.write_text("int observed = OBSERVED;\n", encoding="utf-8")
            original = [str(llvm_prefix() / "bin/clang++"), "--no-default-config", "@outer.rsp"]
            normalized = read_arguments(original, directory)
            assert normalized == [
                original[0],
                "--no-default-config",
                "-DOBSERVED=73",
                "-I",
                "space dir",
                "-x",
                "c++-header",
                "main.cpp",
            ]
            output = compiler_require([normalized[0], "-M", "-MT", "lintmax", *normalized[1:]], directory)
            assert output.startswith("lintmax:")
            output = compiler_require([normalized[0], "-E", *normalized[1:]], directory)
            assert "int observed = 73;" in output

    @staticmethod
    def test_forwarded_output_sentinels() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            directory = Path(temporary)
            source = directory / "main.cpp"
            source.write_text("int visible = 29;\n", encoding="utf-8")
            destinations = [directory / name for name in ("out.o", "deps.d", "diagnostics.dia", "db.json")]
            for destination in destinations:
                destination.write_text("unchanged sentinel", encoding="utf-8")
            arguments = [
                str(llvm_prefix() / "bin/clang++"),
                "--no-default-config",
                "-Xclang",
                "-o",
                "-Xclang",
                str(destinations[0]),
                "-Xclang",
                "-dependency-file",
                "-Xclang",
                str(destinations[1]),
                "-serialize-diagnostics",
                str(destinations[2]),
                "-MJ",
                str(destinations[3]),
                str(source),
            ]
            normalized = read_arguments(arguments, directory)
            dependencies = compiler_require([normalized[0], "-M", "-MT", "lintmax", *normalized[1:]], directory)
            assert dependencies.startswith("lintmax:")
            output = compiler_require([normalized[0], "-E", *normalized[1:]], directory)
            assert "int visible = 29;" in output
            for destination in destinations:
                assert destination.read_text(encoding="utf-8") == "unchanged sentinel"

    @staticmethod
    def test_explicit_config_output_action() -> None:
        ReadModeTests._assert_config_preprocessing(implicit=False)

    @staticmethod
    def test_implicit_config_output_action() -> None:
        ReadModeTests._assert_config_preprocessing(implicit=True)

    @staticmethod
    def _assert_config_preprocessing(*, implicit: bool) -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            directory = Path(temporary)
            source = directory / "main.cpp"
            source.write_text("int configured = OBSERVED;\n", encoding="utf-8")
            (directory / "nested.rsp").write_text("-Xclang -emit-pch -DOBSERVED=67", encoding="utf-8")
            config = directory / ("clang++.cfg" if implicit else "explicit.cfg")
            config.write_text("@nested.rsp\n", encoding="utf-8")
            arguments = [str(llvm_prefix() / "bin/clang++"), f"--config-user-dir={directory}"]
            if not implicit:
                arguments.extend(["--no-default-config", f"--config={config}"])
            arguments.extend(["-x", "c++-header", str(source)])
            normalized = read_arguments(arguments, directory)
            assert "-D" in normalized
            assert normalized[normalized.index("-D") + 1] == "OBSERVED=67"
            assert "-emit-pch" not in normalized
            assert "--no-default-config" in normalized
            dependencies = compiler_require([normalized[0], "-M", "-MT", "lintmax", *normalized[1:]], directory)
            assert dependencies.startswith("lintmax:")
            assert "\0" not in dependencies
            output = compiler_require([normalized[0], "-E", *normalized[1:]], directory)
            assert "int configured = 67;" in output

    @staticmethod
    def test_config_expansion_guard() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "read_mode.py",
                "!expandConfigs(expanded, allocator, explicitConfig)",
                "false",
                "test_explicit_config_output_action",
                "AssertionError",
            ),
            "test_read_mode.py",
        )

    @staticmethod
    def test_missing_explicit_config_is_named_failure() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            directory = Path(temporary)
            with pytest.raises(Failure, match="exit 6") as raised:
                read_arguments(["clang++", "--no-default-config", "--config=absent.cfg", "main.cpp"], directory)
            assert "absent.cfg" in str(raised.value)

    @staticmethod
    def test_benign_config_preserves_original_action_and_terminator() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            directory = Path(temporary)
            (directory / "clang++.cfg").write_text("-DVALUE=83\n", encoding="utf-8")
            (directory / "-o").write_text("int retained = VALUE;\n", encoding="utf-8")
            arguments = [
                str(llvm_prefix() / "bin/clang++"),
                f"--config-user-dir={directory}",
                "-c",
                "-x",
                "c++",
                "--",
                "./-o",
            ]
            normalized = read_arguments(arguments, directory)
            assert normalized == [arguments[0], arguments[1], "-x", "c++", "--", "./-o"]
            output = compiler_require([normalized[0], "-E", *normalized[1:]], directory)
            assert "int retained = 83;" in output

    @staticmethod
    def test_benign_config_materialization_guard() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "read_mode.py",
                "loaded && configOutput(compilation->getInputArgs())",
                "loaded",
                "test_benign_config_preserves_original_action_and_terminator",
                "AssertionError",
            ),
            "test_read_mode.py",
        )


class ReadonlyDriverTests(_ParserFixture):
    @staticmethod
    def test_default_driver_reading_keeps_outputs_untouched() -> None:
        for flags in ([], ["-save-temps"], ["-pipe"]):
            ReadonlyDriverTests._assert_readonly_driver(flags, configured=False)

    @staticmethod
    def test_config_driver_reading_keeps_outputs_untouched() -> None:
        ReadonlyDriverTests._assert_readonly_driver([], configured=True)

    @staticmethod
    def _assert_readonly_driver(flags: list[str], *, configured: bool) -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            directory = Path(temporary)
            source = directory / "main.cpp"
            source.write_text("int value;\n", encoding="utf-8")
            sentinel = directory / "database.json"
            sentinel.write_text("unchanged sentinel\n", encoding="utf-8")
            arguments = [str(llvm_prefix() / "bin/clang++"), *flags]
            if configured:
                configuration = directory / "args.cfg"
                configuration.write_text(f"-MJ {sentinel}\n", encoding="utf-8")
                arguments.append(f"--config={configuration}")
            else:
                arguments.extend(["-MJ", str(sentinel)])
            arguments.extend(["-c", str(source)])
            before = {
                str(path.relative_to(directory)): path.read_bytes() for path in directory.rglob("*") if path.is_file()
            }
            normalized = read_arguments(arguments, directory)
            after = {
                str(path.relative_to(directory)): path.read_bytes() for path in directory.rglob("*") if path.is_file()
            }
            assert before == after
            assert normalized[-1] == str(source)
            assert "-MJ" not in normalized
            compiler_require(
                [
                    arguments[0],
                    "--no-default-config",
                    "-MJ",
                    str(sentinel),
                    "-c",
                    str(source),
                    "-o",
                    str(directory / "positive.o"),
                ],
                directory,
            )
            assert sentinel.read_text(encoding="utf-8") != "unchanged sentinel\n"

    @staticmethod
    def test_default_driver_readonly_guard() -> None:
        ReadonlyDriverTests._assert_reader_mutation("test_default_driver_reading_keeps_outputs_untouched")

    @staticmethod
    def test_config_driver_readonly_guard() -> None:
        ReadonlyDriverTests._assert_reader_mutation("test_config_driver_reading_keeps_outputs_untouched")

    @staticmethod
    def _assert_reader_mutation(test: str) -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "read_mode.py",
                'native_source = adapted_source(SOURCE, sources / "Driver.cpp")',
                "native_source = SOURCE",
                test,
                "AssertionError",
            ),
            "test_read_mode.py",
        )

    @staticmethod
    def test_native_reader_source_contract() -> None:
        version = require([str(llvm_prefix() / "bin/llvm-config"), "--version"], WORK).strip()
        original, _ = driver_sources(WORK / "cache/tools/read-mode", version)
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            copied = root / "sources" / version
            shutil.copytree(original, copied)
            driver = copied / "Driver.cpp"
            driver.write_text("changed source", encoding="utf-8")
            with pytest.raises(Failure, match="checksum or version mismatch"):
                driver_sources(root, version)
            shutil.copyfile(original / "Driver.cpp", driver)
            driver_sources(root, version)
            with pytest.raises(Failure, match="prefix recipe changed"):
                driver_prefix(driver.read_text(encoding="utf-8").replace(ANCHORS[-1], "changed anchor"))
