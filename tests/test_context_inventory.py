from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import test_cache
from test_engines import installed

from lintmax_cpp.context_cover import covering_indices, scan_configurations
from lintmax_cpp.dependencies import affected
from lintmax_cpp.engine import diagnostic_entry
from lintmax_cpp.includes import iwyu_arguments
from lintmax_cpp.preprocess import preprocess_arguments
from lintmax_cpp.process import WORK
from lintmax_cpp.scope import Scope


class ContextInventoryTests(unittest.TestCase):
    @staticmethod
    def test_response_time_macro_prevents_cache_reuse() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            header = root / "changed.h"
            header.write_text("inline const char* value() { return VALUE; }\n")
            source = root / "unit.cpp"
            source.write_text('#include "changed.h"\n')
            response = root / "options.rsp"
            response.write_text("-DVALUE=__TIME__\n")
            arguments = [tools["clang++"], "--no-default-config", "@" + str(response), "-c", str(source)]
            entry: dict[str, Any] = {
                "file": str(source),
                "directory": str(root),
                "arguments": arguments,
                "lintmax-iwyu-arguments": arguments,
                "lintmax-cache": {"identity": "strict", "root": str(root / "cache"), "digests": {}},
            }
            rows = [{"judged": [str(header)], "dependencies": [str(source), str(header)]}]
            scope = Scope(root, {header.name: None}, "base")
            with (
                patch("lintmax_cpp.context_cover.time", SimpleNamespace(time_ns=iter((1, 2)).__next__)),
                patch("lintmax_cpp.context_cover.scan_configurations", wraps=scan_configurations) as scan,
            ):
                covering_indices(scope, [entry], rows, tools, root, original_diagnostics=True)
                covering_indices(scope, [entry], rows, tools, root, original_diagnostics=True)
                assert scan.call_count == 2

    @staticmethod
    def test_original_only_header_retains_context() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            header = root / "original.h"
            header.write_text("inline int value() { return 1; }\n")
            source = root / "unit.cpp"
            source.write_text('#if __cplusplus < 202002L\n#include "original.h"\n#endif\n')
            entry = diagnostic_entry(
                {
                    "file": str(source),
                    "directory": str(root),
                    "arguments": [tools["clang++"], "-c", str(source), "-std=c++17"],
                },
                "c++26",
            )
            executable = tools["include-what-you-use"]
            commands = {
                "IWYU": [[executable, "-E", "-fdirectives-only", *iwyu_arguments(entry, executable)]],
                "cppcheck": [preprocess_arguments(entry["arguments"], Path(entry["directory"]))],
            }
            scope = Scope(root, {header.name: None}, "base")
            selected, covered = affected(scope, [entry], tools, root, commands)
            assert selected == [entry]
            assert covered == {str(header)}
            rows = json.loads((root / "dependency-coverage.json").read_text())
            assert rows[0]["judged"] == []
            assert str(header) not in rows[0]["dependencies"]
            assert rows[0]["tool-judged"] == {"IWYU": [str(header)], "cppcheck": []}
            assert covering_indices(scope, selected, rows, tools, root, applicable=set()) == set()
            strict_report = json.loads((root / "context-cover.json").read_text())
            assert strict_report["coverage"][0]["uncompiled_lines"] == [1]
            assert covering_indices(scope, selected, rows, tools, root, original_diagnostics=True) == {0}
            report = json.loads((root / "context-cover.json").read_text())
            assert report["coverage"][0]["covered_lines"] == [1]

    @staticmethod
    def test_own_cover_resolves_response_and_config_contents() -> None:
        tools = installed()
        for option in ("@", "--config="):
            with tempfile.TemporaryDirectory(dir=WORK) as temporary:
                root = Path(temporary)
                header = root / "changed.h"
                header.write_text("inline int value() { return VALUE; }\n")
                source = root / "unit.cpp"
                source.write_text('#include "changed.h"\n')
                configuration = root / "options.cfg"
                configuration.write_text("-DVALUE=1\n")
                arguments = [tools["clang++"], "--no-default-config", option + str(configuration), "-c", str(source)]
                entry: dict[str, Any] = {
                    "file": str(source),
                    "directory": str(root),
                    "arguments": arguments,
                    "lintmax-iwyu-arguments": arguments,
                    "lintmax-cache": {"identity": "strict", "root": str(root / "cache"), "digests": {}},
                }
                rows = [{"judged": [str(header)], "dependencies": [str(source), str(header)]}]
                scope = Scope(root, {header.name: None}, "base")
                covering_indices(scope, [entry], rows, tools, root, original_diagnostics=True)
                first = (root / "context-signatures-0.json").read_text()
                configuration.write_text("-DVALUE=2\n")
                covering_indices(scope, [entry], rows, tools, root, original_diagnostics=True)
                assert (root / "context-signatures-0.json").read_text() != first


class ContextInventoryMutationTests(unittest.TestCase):
    @staticmethod
    def test_inventory_and_command_key_controls() -> None:
        cases = (
            (
                "context_cover.py",
                "token in str((command, resolved))",
                'token in ""',
                "test_response_time_macro_prevents_cache_reuse",
                "AssertionError",
            ),
            (
                "dependencies.py",
                'if row["judged"] or any(row["tool-judged"].values()):',
                'if row["judged"]:',
                "test_original_only_header_retains_context",
                "absent from every CMake",
            ),
            (
                "context_cover.py",
                "restored = read_result(cached)",
                (
                    'saved = folder / f"context-signatures-{index}.json"\n'
                    "        restored = json.loads(saved.read_text()) if saved.exists() else read_result(cached)"
                ),
                "test_own_cover_resolves_response_and_config_contents",
                "AssertionError",
            ),
        )
        for case in cases:
            test_cache.CacheMutationTests.assert_cache_mutation(case, pattern="test_context_inventory.py")
