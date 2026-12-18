from __future__ import annotations

import shlex
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_cache
from test_engines import _EngineFixture

from lintmax_cpp import context_cover, read_mode
from lintmax_cpp.cache import executable_digest
from lintmax_cpp.gate import analyze
from lintmax_cpp.process import WORK, require
from lintmax_cpp.scope import Scope


def helper_builds(root: Path) -> tuple[Path, Path]:
    original = Path(read_mode.option_parser())
    prefix = read_mode.llvm_prefix()
    configuration = str(prefix / "bin/llvm-config")
    version = require([configuration, "--version"], WORK).strip()
    flags = shlex.split(require([configuration, "--cxxflags"], WORK))
    links = shlex.split(require([configuration, "--ldflags", "--link-shared", "--libs", "--system-libs"], WORK))
    source = (original.parent / "actions.cpp").read_text(encoding="utf-8")
    builds = []
    assert read_mode.parser_build_identity(prefix, version, flags, links, source) == original.parent.name
    for metadata in (version, version + ".controlled"):
        namespace = read_mode.parser_build_identity(prefix, metadata, flags, links, source)
        binary = root / namespace / original.name
        binary.parent.mkdir()
        shutil.copy2(original, binary)
        builds.append(binary)
    assert executable_digest(str(builds[0])) == executable_digest(str(builds[1]))
    return builds[0], builds[1]


class NativeParserBuildTests(_EngineFixture):
    def test_same_byte_helper_builds_keep_distinct_tool_keys(self) -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            one, two = helper_builds(Path(temporary))
            with patch.object(read_mode, "option_parser", return_value=str(one)):
                first_identity = read_mode.parser_identity()
                first_coverage = {}
                first = analyze(self.scope, self.tools, self.build, fix=False, coverage=first_coverage)
            with patch.object(read_mode, "option_parser", return_value=str(two)):
                second_identity = read_mode.parser_identity()
                second_coverage = {}
                second = analyze(self.scope, self.tools, self.build, fix=False, coverage=second_coverage)
                third_coverage = {}
                third = analyze(self.scope, self.tools, self.build, fix=False, coverage=third_coverage)
            for tool in ("clang-tidy", "IWYU", "cppcheck"):
                assert first_coverage[tool]["executed_context_count"] == 1, str(first_coverage)
                assert second_coverage[tool]["executed_context_count"] == 1, str(second_coverage)
                assert third_coverage[tool]["executed_context_count"] == 0, str(third_coverage)
            assert first_identity["binary"] == second_identity["binary"]
            assert first_identity["build"] != second_identity["build"]
            assert first == second
            assert second == third

    def test_same_byte_helper_builds_keep_distinct_cover_keys(self) -> None:
        header = self.root / "changed.h"
        header.write_text("inline int configured() { return 1; }\n", encoding="utf-8")
        self.source.write_text('#include "changed.h"\n', encoding="utf-8")
        scope = Scope(self.root, {header.name: None}, "base")
        entry = {
            **self.entries[0],
            "lintmax-cache": {"identity": "strict", "root": str(self.root / "cache"), "digests": {}},
        }
        rows = [{"judged": [str(header)], "dependencies": [str(self.source), str(header)]}]
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            one, two = helper_builds(Path(temporary))
            with patch.object(context_cover, "scan_configurations", wraps=context_cover.scan_configurations) as scan:
                with patch.object(read_mode, "option_parser", return_value=str(one)):
                    first = context_cover.covering_indices(
                        scope,
                        [entry],
                        rows,
                        self.tools,
                        self.root,
                        original_diagnostics=True,
                    )
                assert scan.call_count == 1
                with patch.object(read_mode, "option_parser", return_value=str(two)):
                    second = context_cover.covering_indices(
                        scope,
                        [entry],
                        rows,
                        self.tools,
                        self.root,
                        original_diagnostics=True,
                    )
                    assert scan.call_count == 2
                    third = context_cover.covering_indices(
                        scope,
                        [entry],
                        rows,
                        self.tools,
                        self.root,
                        original_diagnostics=True,
                    )
                assert scan.call_count == 2
                assert first == second == third == {0}


class ParserBuildMutationTests(unittest.TestCase):
    @staticmethod
    def test_parser_build_namespace_guard() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "read_mode.py",
                '"build": Path(binary).parent.name',
                '"build": "discarded"',
                "test_same_byte_helper_builds_keep_distinct_tool_keys",
                "AssertionError",
            ),
            "test_parser_identity.py",
        )

    @staticmethod
    def test_cover_build_namespace_guard() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "read_mode.py",
                '"build": Path(binary).parent.name',
                '"build": "discarded"',
                "test_same_byte_helper_builds_keep_distinct_cover_keys",
                "AssertionError",
            ),
            "test_parser_identity.py",
        )
