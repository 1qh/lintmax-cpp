from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any, override
from unittest.mock import patch

import pytest
import yaml
from test_engines import installed
from yaml.cyaml import CSafeLoader

from lintmax_cpp import context_cover
from lintmax_cpp.cache import context_directory
from lintmax_cpp.context_cover import (
    canonical,
    configurations,
    covering_indices,
    expanded_arguments,
    greedy_cover,
    parser_signatures,
    restored_signatures,
    scan_configurations,
    trace_configurations,
    trace_data,
)
from lintmax_cpp.process import WORK, Failure, compiler_require, compiler_run
from lintmax_cpp.scope import Scope
from lintmax_cpp.trace_tool import preprocessing_trace

if TYPE_CHECKING:
    from collections.abc import Callable


def monitored_call[**P, R](
    original: Callable[P, R],
    before: Callable[[], None],
    after: Callable[[R], None],
) -> Callable[P, R]:
    def call(*args: P.args, **kwargs: P.kwargs) -> R:
        before()
        result = original(*args, **kwargs)
        after(result)
        return result

    return call


class ContextCoverTests(unittest.TestCase):
    @staticmethod
    def test_include_history_does_not_split_configuration() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            trace_tool = preprocessing_trace(tools, root)
            header = root / "a.h"
            header.write_text('#pragma once\n#include "b.h"\ninline int value() { return helper(); }\n')
            (root / "b.h").write_text("#pragma once\ninline int helper() { return 0; }\n")
            signatures = []
            for index, prefix in enumerate(("", '#include "b.h"\n')):
                source = root / f"unit{index}.cpp"
                source.write_text(prefix + '#include "a.h"\n')
                entry = {"directory": str(root), "file": str(source)}
                command = expanded_arguments([tools["clang++"], "-c", str(source)], root)
                signatures.append(scan_configurations(command, entry, {str(header)}, root, trace_tool)[str(header)])
            assert signatures[0] == signatures[1]

    @staticmethod
    def test_parser_children_overlap_within_worker_budget() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "unit.cpp"
            source.write_text("int common;\n")
            trace = root / "callbacks.yaml"
            record = f'- Callback: PragmaDirective\n  Loc: "{source}:1:1"\n'
            trace.write_text(
                f'---\n- Callback: FileChanged\n  Loc: "{source}:1:1"\n  Reason: EnterFile\n  FileType: C_User\n'
                + record * 20000
                + "- Callback: EndOfMainFile\n...\n",
            )
            budget = 2
            barrier = threading.Barrier(budget)
            lock = threading.Lock()
            children: list[subprocess.Popen[str]] = []
            observed = []

            def before() -> None:
                try:
                    barrier.wait(timeout=10)
                except threading.BrokenBarrierError as error:
                    msg = "parser workers did not reach admission together within 10 seconds"
                    raise AssertionError(msg) from error

            def after(child: subprocess.Popen[str]) -> None:
                with lock:
                    children.append(child)
                    observed.append(sum(value.poll() is None for value in children))

            def parse(index: int) -> dict[str, tuple[str, set[int]]]:
                workspace = root / str(index)
                workspace.mkdir()
                return parser_signatures(trace, {"directory": str(root), "file": str(source)}, {str(source)}, workspace)

            with (
                patch("lintmax_cpp.process.subprocess.Popen", side_effect=monitored_call(subprocess.Popen, before, after)),
                ThreadPoolExecutor(max_workers=budget) as workers,
            ):
                results = list(workers.map(parse, range(budget)))
            assert max(observed) == budget
            assert all(count <= budget for count in observed)
            assert all(result[str(source)][1] == {1} for result in results)

    @staticmethod
    def test_trace_stream_yields_before_reading_remaining_records() -> None:
        class CountingSource(io.StringIO):
            lines = 0

            @override
            def __next__(self) -> str:
                self.lines += 1
                return super().__next__()

        record = '- Callback: PragmaDirective\n  Loc: "<built-in>:1:1"\n'
        source = CountingSource("---\n" + record * 10000 + "...\n")
        with patch.object(Path, "open", return_value=source):
            records = trace_data(Path("callbacks.yaml"))
            assert next(records)["Callback"] == "PragmaDirective"
            first_yield_lines = 4
            assert source.lines == first_yield_lines
            records.close()

    @staticmethod
    def test_trace_stream_matches_full_normalized_parse() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            path = Path(temporary) / "callbacks.yaml"
            content = (
                "---\n- Callback: MacroExpands\n  MacroNameTok: VALUE\n"
                '  Range: ["file:1:1", "file:1:2"]\n  Args: [value]\n'
                '- Callback: PragmaMessage\n  Loc: "file:2:1"\n  Message: "first\n\nlast"\n...\n'
            )
            path.write_text(content)
            expected = yaml.load(content, Loader=CSafeLoader)
            expected[0] = {key: value for key, value in expected[0].items() if key in {"Callback", "Range"}}
            assert list(trace_data(path)) == expected
            path.write_text("---\n- Callback: MacroExpands\n  Range: [, bad]\n...\n")
            with pytest.raises(Failure, match="invalid preprocessing trace record"):
                list(trace_data(path))

    @staticmethod
    def test_multiline_raw_macro_argument_remains_traceable() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            trace_tool = preprocessing_trace(tools, root)
            source = root / "unit.cpp"
            source.write_text('#define IGNORE(a,b)\nIGNORE(,R"(first\nsecond)")\nint common;\n')
            entry = {"directory": str(root), "file": str(source)}
            command = expanded_arguments([tools["clang++"], "-c", str(source)], root)
            result = scan_configurations(command, entry, {str(source)}, root, trace_tool)
            assert result[str(source)][1] == {1, 2, 3, 4}

    @staticmethod
    def test_empty_macro_argument_metadata_is_ignored() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            path = Path(temporary) / "callbacks.yaml"
            path.write_text(
                "---\n- Callback: MacroExpands\n  Range: [(nonfile), (nonfile)]\n  Args: [, QT_VERSION_MAJOR]\n"
                "- Callback: PragmaMessage\n  Loc: '<built-in>:1:1'\n  Args: [retained]\n...\n",
            )
            data = list(trace_data(path))
            assert "Args" not in data[0]
            assert data[0]["Range"] == ["(nonfile)", "(nonfile)"]
            assert data[1]["Args"] == ["retained"]

    @staticmethod
    def test_trace_uses_outermost_macro_expansion() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "unit.cpp"
            source.write_text("first\nsecond\nthird\n")
            outer = {"Callback": "MacroExpands", "Range": [f"{source}:1:1", f"{source}:3:1"]}
            inner = {"Callback": "MacroExpands", "Range": [f"{source}:2:1", f"{source}:2:2"]}
            start = {"Callback": "FileChanged", "Loc": f"{source}:1:1", "Reason": "EnterFile", "FileType": "C_User"}
            pragma = {"Callback": "PragmaDirective", "Loc": "(nonfile)", "Introducer": "PIK__Pragma"}
            finish = {"Callback": "EndOfMainFile"}
            first = trace_configurations([start, outer, pragma, finish], root, {str(source)}, str(source))
            nested = trace_configurations([start, outer, inner, pragma, finish], root, {str(source)}, str(source))
            assert nested == first
            with pytest.raises(Failure, match="unattributable preprocessing pragma"):
                trace_configurations([start, pragma, finish], root, {str(source)}, str(source))

    @staticmethod
    def test_macro_pragma_event_changes_configuration() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            trace_tool = preprocessing_trace(tools, root)
            source = root / "unit.cpp"
            source.write_text('#include "header.h"\n')
            header = root / "header.h"
            header.write_text("DO_PRAGMA\nint common;\n")
            entry = {"directory": str(root), "file": str(source)}
            tokens = []
            combined = []
            for macro in ('_Pragma("once")', ""):
                command = expanded_arguments([tools["clang++"], "-c", str(source), f"-DDO_PRAGMA={macro}"], root)
                output = compiler_require(command, root)
                tokens.append(configurations(output, root, {str(header)})[str(header)][0])
                combined.append(
                    scan_configurations(command, entry, {str(header)}, root, trace_tool)[str(header)][0],
                )
            assert tokens[0] == tokens[1]
            assert combined[0] != combined[1]

    @staticmethod
    def test_trace_failure_retains_reproduction() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            trace_tool = preprocessing_trace(tools, root)
            source = root / "unit.cpp"
            source.write_text("int common;\n")
            entry = {"directory": str(root), "file": str(source)}
            command = expanded_arguments([tools["clang++"], "-c", str(source)], root)

            def malformed(arguments: list[str], directory: Path) -> str:
                if arguments[0] == trace_tool:
                    destination = next(value.split("=", 1)[1] for value in arguments if value.startswith("--output="))
                    Path(destination).write_text("[]\n", encoding="utf-8")
                    return ""
                return compiler_require(arguments, directory)

            with (
                patch("lintmax_cpp.context_cover.require", side_effect=malformed),
                pytest.raises(Failure, match="reproduction"),
            ):
                scan_configurations(command, entry, {str(source)}, root, trace_tool)
            retained = list(root.glob("pp-trace-failure-*"))
            assert len(retained) == 1
            database = json.loads((retained[0] / "compile_commands.json").read_text())
            assert database[0]["file"] == str(source)
            assert database[0]["arguments"] == [command[0], *command[3:]]

    @staticmethod
    def test_trace_guards_and_numeric_macros() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            trace_tool = preprocessing_trace(tools, root)
            source = root / "unit.cpp"
            source.write_text('#include "header.h"\n')
            header = root / "header.h"
            entry = {"directory": str(root), "file": str(source)}
            header.write_text("#ifndef DISABLED\n#pragma once\n#endif\nint common;\n")
            signatures = []
            for flags in ([], ["-DDISABLED"]):
                command = expanded_arguments([tools["clang++"], "-c", str(source), *flags], root)
                signatures.append(scan_configurations(command, entry, {str(header)}, root, trace_tool)[str(header)])
            assert signatures[0][0] != signatures[1][0]
            assert 2 in signatures[0][1]
            assert 2 not in signatures[1][1]
            header.write_text("inline int value() { return NUMBER; }\n")
            hashes = []
            for number in (1, 2):
                command = expanded_arguments([tools["clang++"], "-c", str(source), f"-DNUMBER={number}"], root)
                hashes.append(scan_configurations(command, entry, {str(header)}, root, trace_tool)[str(header)][0])
            assert hashes[0] != hashes[1]

    @staticmethod
    def test_malformed_trace_fails_with_positive_control() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "unit.cpp"
            source.write_text("int first;\nint second;\n")
            events = [
                {"Callback": "FileChanged", "Loc": f"{source}:1:1", "Reason": "EnterFile", "FileType": "C_User"},
                {"Callback": "EndOfMainFile"},
            ]
            assert trace_configurations(events, root, {str(source)}, str(source))[str(source)][1] == {1, 2}
            for data in (None, [], [{}], [{"Callback": "PragmaDirective", "Loc": "nowhere"}]):
                with pytest.raises(Failure, match="preprocessing trace"):
                    trace_configurations(data, root, {str(source)}, str(source))

    @staticmethod
    def test_active_directive_configurations_remain_distinct() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            trace_tool = preprocessing_trace(tools, root)
            source = root / "unit.cpp"
            source.write_text('#include "header.h"\n')
            header = root / "header.h"
            (root / "a.h").write_text("struct A {};\n")
            (root / "b.h").write_text("struct B {};\n")
            for first, second in (
                ('#include "a.h"', '#include "b.h"'),
                ("#warning first", "#warning second"),
                ("#define VALUE 1", "#define VALUE 2"),
                ('#pragma message("first")', '#pragma message("second")'),
                ("#pragma once", "#pragma once"),
                ('_Pragma("once")', "#pragma once"),
            ):
                header.write_text(f"#if MODE\n{first}\n#else\n{second}\n#endif\ninline int common() {{ return 0; }}\n")
                signatures = []
                for mode in (0, 1):
                    arguments = expanded_arguments([tools["clang++"], "-c", str(source), f"-DMODE={mode}"], root)
                    entry = {"directory": str(root), "file": str(source)}
                    signatures.append(
                        scan_configurations(arguments, entry, {str(header)}, root, trace_tool)[str(header)][0],
                    )
                assert signatures[0] != signatures[1], first

    @staticmethod
    def test_cover_cache_ignores_selection_and_report_edits() -> None:
        adapter = Path(context_cover.__file__).resolve()
        original = adapter.read_text()
        reader = Path.read_text
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            entry = {"directory": str(root), "lintmax-cache": {"root": str(root), "identity": "fixture"}}
            first = context_directory(entry, "cover", sys.executable, {})
            for before, after, same in (
                ("def greedy_cover(", "def selection_changed(", True),
                ("def covering_indices(", "def report_changed(", True),
                ("hashlib.sha256", "hashlib.sha512", False),
                ('errors="surrogateescape"', 'errors="strict"', False),
            ):
                changed = original.replace(before, after)
                assert changed != original

                def contents(
                    path: Path,
                    encoding: str | None = None,
                    errors: str | None = None,
                    newline: str | None = None,
                    snapshot: str = changed,
                ) -> str:
                    return snapshot if path == adapter else reader(path, encoding=encoding, errors=errors, newline=newline)

                with patch.object(Path, "read_text", contents):
                    assert (context_directory(entry, "cover", sys.executable, {}) == first) is same

    @staticmethod
    def test_association_requires_same_directory() -> None:
        entries = [{"file": "b/header.cpp"}, {"file": "c/cheap.cpp"}, {"file": "a/header.cpp"}]
        obligations = [{("a/header.h", "same")}] * len(entries)
        assert greedy_cover(entries, obligations, set(), [1, 1, 10]) == {2}
        assert greedy_cover(entries[:2], obligations[:2], set(), [2, 1]) == {1}


class ContextCoverCacheTests(unittest.TestCase):
    @staticmethod
    def test_original_standard_header_invalidates_cover_cache() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            older = root / "older.h"
            older.write_text("#define VALUE 1\n")
            (root / "newer.h").write_text("#define VALUE 0\n")
            changed = root / "changed.h"
            changed.write_text("inline int value() { return VALUE; }\n")
            source = root / "unit.cpp"
            source.write_text(
                '#if __cplusplus < 202002L\n#include "older.h"\n#else\n#include "newer.h"\n#endif\n#include "changed.h"\n',
            )
            entry: dict[str, Any] = {
                "file": str(source),
                "directory": str(root),
                "arguments": [tools["clang++"], "-c", str(source), "-std=c++26"],
                "lintmax-iwyu-arguments": [tools["clang++"], "-c", str(source), "-std=c++17"],
                "lintmax-cache": {"identity": "strict-fixture", "root": str(root / "cache"), "digests": {}},
            }
            rows = [{"judged": [str(changed)], "dependencies": [str(source), str(changed), str(root / "newer.h")]}]
            scope = Scope(root, {changed.name: None}, "base")
            covering_indices(scope, [entry], rows, tools, root, original_diagnostics=True)
            first = (root / "context-signatures-0.json").read_text()
            older.write_text("#define VALUE 2\n")
            covering_indices(scope, [entry], rows, tools, root, original_diagnostics=True)
            assert (root / "context-signatures-0.json").read_text() != first
            (root / "newer.h").write_text("#define VALUE 99\n")
            metadata = entry["lintmax-cache"]
            assert isinstance(metadata, dict)
            metadata["identity"] = "different-strict-only-input"
            with patch("lintmax_cpp.context_cover.require", side_effect=AssertionError("unchanged cover re-executed")):
                covering_indices(scope, [entry], rows, tools, root, original_diagnostics=True)

    @staticmethod
    def test_marker_paths_share_resolution_and_preserve_identity() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            header = root / "header.h"
            header.write_text("int safe;\n")
            alias = root / "alias.h"
            alias.symlink_to(header.name)
            canonical.cache_clear()
            output = f'# 1 "{header}"\nint safe;\n' * 5 + f'# 1 "{alias}"\nint safe;\n'
            signatures = configurations(output, root, {str(header)})
            assert signatures[str(header)][1] == {1}
            assert canonical.cache_info().misses == 2
            assert canonical.cache_info().hits == 4
            assert canonical(root, alias.name) == str(header.resolve())

    @staticmethod
    def test_preprocessor_bytes_are_preserved() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            header = root / "header.h"
            header.write_bytes(b'#define COPYRIGHT "\xa9"\nint safe;\n')
            source = root / "unit.cpp"
            source.write_text('#include "header.h"\n')
            entries: list[dict[str, Any]] = [
                {"file": str(source), "directory": str(root), "arguments": [tools["clang++"], "-c", str(source)]},
            ]
            entries[0]["lintmax-cache"] = {"identity": "fixture", "root": str(root / "cache"), "digests": {}}
            rows = [{"judged": [str(header)], "dependencies": [str(header), str(source)]}]
            scope = Scope(root, {header.name: None}, "base")
            assert covering_indices(scope, entries, rows, tools, root) == {0}

    @staticmethod
    def test_invalid_cached_cover_fails() -> None:
        for saved in ({}, {"header.h": []}, {"header.h": ["a" * 64, ["wrong"]]}):
            with pytest.raises(Failure, match="invalid context cover cache"):
                restored_signatures(saved, {"header.h"})

    @staticmethod
    def test_identical_includers_keep_one() -> None:
        entries = [{"file": f"unit{index}.cpp"} for index in range(20)]
        obligations = [{("header.h", "same")} for _ in entries]
        assert len(greedy_cover(entries, obligations, set(), [1] * len(entries))) == 1

    @staticmethod
    def test_associated_source_and_changed_source() -> None:
        entries = [{"file": "other.cpp"}, {"file": "header.cpp"}, {"file": "feature.cpp"}]
        obligations = [{("header.h", "same")}, {("header.h", "same")}, set()]
        assert greedy_cover(entries, obligations, {"feature.cpp"}, [1, 2, 1]) == {1, 2}

    @staticmethod
    def test_macro_configurations_retain_private_branch_defect() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            header = root / "header.h"
            header.write_text("#if MODE\n#error planted active branch defect\n#else\nint safe;\n#endif\n")
            source = root / "unit.cpp"
            source.write_text('#include "header.h"\n')
            arguments = [tools["clang++"], "-c", str(source)]
            safe = compiler_require(expanded_arguments([*arguments, "-DMODE=0"], root), root)
            assert "int safe;" in safe
            with pytest.raises(Failure, match="planted active branch defect"):
                compiler_require(expanded_arguments([*arguments, "-DMODE=1"], root), root)
            header.write_text("#if MODE\nint dangerous;\n#else\nint safe;\n#endif\n")
            signatures = []
            for mode in (0, 1):
                output = compiler_require(expanded_arguments([*arguments, f"-DMODE={mode}"], root), root)
                signatures.append(configurations(output, root, {str(header)})[str(header)][0])
            assert signatures[0] != signatures[1]
            entries = [{"file": str(source)}] * 2
            obligations = [{(str(header), signature)} for signature in signatures]
            assert greedy_cover(entries, obligations, set(), [1, 1]) == {0, 1}

    @staticmethod
    def test_real_includers_and_selected_analyzer() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            header = root / "header.h"
            header.write_text(
                "#if MODE\ninline int value() { int* pointer = nullptr; return *pointer; }\n"
                "#else\ninline int value() { return 0; }\n#endif\n",
            )
            entries = []
            obligations = []
            for index, mode in enumerate((0, 0, 1)):
                source = root / f"unit{index}.cpp"
                source.write_text(f'#define UNUSED_{index} 1\n#include "header.h"\nint main() {{ return value(); }}\n')
                arguments = [tools["clang++"], "-c", str(source), f"-DMODE={mode}"]
                entries.append({"file": str(source), "arguments": arguments})
                output = compiler_require(expanded_arguments(arguments, root), root)
                signature = configurations(output, root, {str(header)})[str(header)][0]
                obligations.append({(str(header), signature)})
            selected = greedy_cover(entries, obligations, set(), [1, 1, 1])
            assert selected == {0, 2}
            findings = []
            for index in sorted(selected):
                result = compiler_run(
                    [
                        tools["clang-tidy"],
                        str(entries[index]["file"]),
                        "--checks=-*,clang-analyzer-core.NullDereference",
                        "--header-filter=.*",
                        "--",
                        f"-DMODE={int(index == 2)}",
                    ],
                    root,
                )
                assert result.returncode == 0, result.stderr
                findings.append("Dereference of null pointer" in result.stdout)
            assert findings == [False, True]
