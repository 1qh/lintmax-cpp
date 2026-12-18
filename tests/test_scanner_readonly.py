from __future__ import annotations

import json
import shlex
import tempfile
import unittest
from pathlib import Path

import test_cache
from test_engines import installed

from lintmax_cpp.dependencies import affected
from lintmax_cpp.process import WORK
from lintmax_cpp.scope import Scope


def scanner_case(kind: str) -> None:
    tools = installed()
    with tempfile.TemporaryDirectory(dir=WORK) as temporary:
        root = Path(temporary)
        header = root / "include space/selected.h"
        header.parent.mkdir()
        header.write_text("#define VALUE 7\n")
        source = root / "unit.c"
        source.write_text('#include "selected.h"\nint main() { return VALUE; }\n')
        outputs = [root / name for name in ("original.json", "original.o", "original.d")]
        for path in outputs:
            path.write_text("owned output sentinel\n")
        flags = [
            "-MJ",
            str(outputs[0]),
            "-o",
            str(outputs[1]),
            "-MD",
            "-MF",
            str(outputs[2]),
            "-I",
            str(header.parent),
            "-x",
            "c++",
            "-std=c++17",
            "-Wconversion",
            "-Weverything",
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
            "output": str(outputs[1]),
            "arguments": [tools["clang++"], *options, "-c", "--", str(source)],
        }
        scope = Scope(root, {"unit.c": None, "include space/selected.h": None}, "base")
        result = affected(scope, [entry], tools, root, {})
        assert result[1] == {str(source), str(header)}
        assert all(path.read_text() == "owned output sentinel\n" for path in outputs)
        arguments = json.loads((root / "dependency-commands.json").read_text())[0]["arguments"]
        assert {"-Wconversion", "-Weverything", "-Werror"} <= set(arguments)
        assert any(str(header.parent) in argument for argument in arguments)
        assert arguments[-2:] == ["--", str(source)]
        assert json.loads((root / "dependency-coverage.json").read_text())[0]["language"] == "c++"


class ScannerReadonlyTests(unittest.TestCase):
    @staticmethod
    def test_direct_outputs_remain_unchanged() -> None:
        scanner_case("direct")

    @staticmethod
    def test_explicit_config_outputs_remain_unchanged() -> None:
        scanner_case("explicit")

    @staticmethod
    def test_default_config_outputs_remain_unchanged() -> None:
        scanner_case("default")


class ScannerReadonlyMutationTests(unittest.TestCase):
    @staticmethod
    def test_scanner_readonly_and_rule_flags_guards() -> None:
        before = 'original = read_arguments(entry["arguments"], Path(entry["directory"]))'
        cases = (
            (
                "dependencies.py",
                before,
                'original = entry["arguments"]',
                "test_direct_outputs_remain_unchanged",
                "AssertionError",
            ),
            (
                "dependencies.py",
                before,
                (
                    'original = [argument for argument in read_arguments(entry["arguments"], '
                    'Path(entry["directory"])) if not argument.startswith("-W")]'
                ),
                "test_direct_outputs_remain_unchanged",
                "AssertionError",
            ),
        )
        for case in cases:
            test_cache.CacheMutationTests.assert_cache_mutation(case, pattern="test_scanner_readonly.py")
