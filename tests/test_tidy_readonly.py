from __future__ import annotations

import json
import shlex
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess

import test_cache
from test_engines import installed

from lintmax_cpp.engine import tidy_execute
from lintmax_cpp.process import WORK


def tidy_case(kind: str) -> None:
    tools = installed()
    with tempfile.TemporaryDirectory(dir=WORK) as temporary:
        root = Path(temporary)
        header = root / "include space/selected.h"
        header.parent.mkdir()
        header.write_text("#pragma once\nusing Provider = int;\n")
        source = root / "unit.c"
        source.write_text(
            '#include "selected.h"\n#ifndef CONFIG_ACTIVE\n#error compiler configuration missing\n#endif\n'
            "int main() { Provider* pointer = nullptr; return *pointer; }\n",
        )
        target = root / "original.json"
        target.write_text("original output sentinel\n")
        flags = [
            "-MJ",
            str(target),
            "-DCONFIG_ACTIVE=1",
            "-I",
            str(header.parent),
            "-x",
            "c++",
            "-std=c++17",
            "-Wconversion",
            "-Werror",
        ]
        config = root / "clang++.cfg"
        if kind == "direct":
            options = ["--no-default-config", *flags]
        else:
            config.write_text(shlex.join(flags))
            options = ["--no-default-config", "--config=./clang++.cfg"] if kind == "explicit" else ["--config-user-dir=."]
        entry = {
            "directory": str(root),
            "file": str(source),
            "arguments": [tools["clang++"], *options, "-c", "--", str(source)],
        }
        _, exported, result = tidy_execute((0, entry), tools, root, [])
        assert isinstance(result, CompletedProcess), str(result)
        assert "clang-analyzer-core.NullDereference" in result.stdout + result.stderr
        assert target.read_text() == "original output sentinel\n"
        assert exported.is_file()
        arguments = json.loads((root / "tidy-unit-0/compile_commands.json").read_text())[0]["arguments"]
        assert {"-Wconversion", "-Werror"} <= set(arguments)
        assert any(str(header.parent) in argument for argument in arguments)
        assert arguments[-2:] == ["--", str(source)]


class TidyReadonlyTests(unittest.TestCase):
    @staticmethod
    def test_tidy_direct_outputs_remain_unchanged() -> None:
        tidy_case("direct")

    @staticmethod
    def test_tidy_explicit_config_outputs_remain_unchanged() -> None:
        tidy_case("explicit")

    @staticmethod
    def test_tidy_default_config_outputs_remain_unchanged() -> None:
        tidy_case("default")


class TidyReadonlyMutationTests(unittest.TestCase):
    @staticmethod
    def test_tidy_reader_and_rule_flags_guards() -> None:
        before = 'compilation = {**entry, "arguments": read_arguments(entry["arguments"], Path(entry["directory"]))}'
        cases = (
            (
                "engine.py",
                before,
                "compilation = entry",
                "test_tidy_explicit_config_outputs_remain_unchanged",
                "AssertionError",
            ),
            (
                "engine.py",
                before,
                (
                    'compilation = {**entry, "arguments": read_arguments(entry["arguments"], '
                    'Path(entry["directory"]), relaxed=True)}'
                ),
                "test_tidy_direct_outputs_remain_unchanged",
                "AssertionError",
            ),
        )
        for case in cases:
            test_cache.CacheMutationTests.assert_cache_mutation(case, pattern="test_tidy_readonly.py")
