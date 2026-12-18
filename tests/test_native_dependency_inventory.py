from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import test_cache
from test_engines import installed

from lintmax_cpp import dependencies, native_kind, read_mode
from lintmax_cpp.cache import tool_implementation
from lintmax_cpp.dependencies import native_inventories, native_inventory
from lintmax_cpp.includes import iwyu_arguments
from lintmax_cpp.preprocess import preprocess_arguments
from lintmax_cpp.process import WORK, Failure


def native_adapter_identity_control(adapter: Path, before: str, after: str) -> None:
    original = adapter.read_text(encoding="utf-8")
    changed = original.replace(before, after)
    assert changed != original
    reader = Path.read_text
    tools = ("cover", "IWYU", "preprocess", "cppcheck", "clang-tidy")
    first = {tool: tool_implementation(tool) for tool in tools}

    def contents(
        path: Path,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> str:
        return changed if path == adapter else reader(path, encoding=encoding, errors=errors, newline=newline)

    with patch.object(Path, "read_text", contents):
        for tool in tools:
            assert tool_implementation(tool) != first[tool]


class NativeDependencyInventoryTests(unittest.TestCase):
    @staticmethod
    def test_read_mode_implementation_invalidates_native_adapters() -> None:
        native_adapter_identity_control(Path(read_mode.__file__).resolve(), "OPT_Action_Group", "OPT_Action_Group_changed")

    @staticmethod
    def test_compiler_kind_implementation_invalidates_native_adapters() -> None:
        native_adapter_identity_control(Path(native_kind.__file__).resolve(), 'return "gcc"', 'return "gcc-changed"')

    @staticmethod
    def test_native_metadata_does_not_invalidate_cover_signature() -> None:
        adapter = Path(dependencies.__file__).resolve()
        original = adapter.read_text()
        reader = Path.read_text
        first = tool_implementation("cover")
        for before, after, same in (
            ("def native_inventories(", "def metadata_changed(", True),
            ("def native_dependency_record(", "def evidence_changed(", True),
            ('"-ccc-install-dir"', '"-ccc-install-dir-changed"', False),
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
                assert (tool_implementation("cover") == first) is same

    @staticmethod
    def test_native_dependencies_keep_every_preprocessor_language() -> None:
        tools = installed()
        languages = ("c++", "c++-header", "c-header", "objective-c++")
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            shared = root / "shared.h"
            shared.write_text("#define VALUE 1\n")
            objective = root / "objective.h"
            objective.write_text("#define OBJC_VALUE 1\n")
            entries: list[dict[str, Any]] = []
            for index, language in enumerate(languages):
                source = root / f"unit{index}.h"
                source.write_text(
                    '#include "shared.h"\n#if defined(__OBJC__)\n#include "objective.h"\n#endif\nint value;\n',
                )
                entries.append({
                    "file": str(source),
                    "directory": str(root),
                    "arguments": [tools["clang++"], "--no-default-config", "-x", language, "-c", str(source)],
                })
            executable = tools["include-what-you-use"]
            commands = {
                "IWYU": [[executable, "-E", "-fdirectives-only", *iwyu_arguments(entry, executable)] for entry in entries],
                "cppcheck": [preprocess_arguments(entry["arguments"], Path(entry["directory"])) for entry in entries],
            }
            paths = native_inventories(entries, commands, root)
            assert len(paths) == len(languages)
            for path, language in zip(paths, languages, strict=True):
                records = native_inventory(path)["tools"]
                assert set(records) == set(commands)
                for record in records.values():
                    assert str(shared) in record["dependencies"]
                    assert record["dependency-command"][1:6] == ["-M", "-MT", "lintmax", "-MF", "-"]
                    assert (str(objective) in record["dependencies"]) == (language == "objective-c++")

    @staticmethod
    def test_dependency_evidence_records_normalized_child_command() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "unit.cpp"
            source.write_text("int value;\n")
            arguments = [tools["clang++"], "--no-default-config", "-Xclang", "-emit-pch", "-c", str(source)]
            entry = {"file": str(source), "directory": str(root), "arguments": arguments}
            commands = {"cppcheck": [[arguments[0], "-E", "-fdirectives-only", *arguments[1:]]]}
            record = native_inventory(native_inventories([entry], commands, root)[0])["tools"]["cppcheck"]
            assert record["arguments"] == commands["cppcheck"][0]
            assert "-emit-pch" not in record["dependency-command"]
            assert "-c" not in record["dependency-command"]
            assert str(source) in record["dependency-command"]
            assert str(source) in record["dependencies"]

    @staticmethod
    def test_native_dependency_failures_preserve_every_context() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            entries = [{"file": str(root / name), "directory": str(root)} for name in ("first.cpp", "second.cpp")]
            commands = {tool: [[tool, "-E", "-fdirectives-only"] for _ in entries] for tool in ("IWYU", "cppcheck")}

            def fail(entry: dict[str, str], arguments: list[str], *, details: dict[str, Any]) -> list[str]:
                details["dependency-command"] = arguments
                if Path(entry["file"]).name == "first.cpp" and arguments[0] == "IWYU":
                    msg = "first native failure class"
                    raise Failure(msg)
                if Path(entry["file"]).name == "second.cpp" and arguments[0] == "cppcheck":
                    msg = "second native failure class"
                    raise Failure(msg)
                return [entry["file"]]

            with (
                patch("lintmax_cpp.dependencies.compiler_dependencies", side_effect=fail) as probe,
                pytest.raises(Failure) as failure,
            ):
                native_inventories(entries, commands, root)
            assert probe.call_count == 4
            assert "first native failure class" in str(failure.value)
            assert "second native failure class" in str(failure.value)
            records = [native_inventory(path)["tools"] for path in sorted((root / "native-dependencies").glob("*.gz"))]
            assert len(records) == len(entries)
            assert "error" in records[0]["IWYU"]
            assert "dependencies" in records[0]["cppcheck"]
            assert "dependencies" in records[1]["IWYU"]
            assert "error" in records[1]["cppcheck"]

    @staticmethod
    def test_native_inventory_refreshes_new_shadow_header() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            early = root / "early"
            late = root / "late"
            early.mkdir()
            late.mkdir()
            (late / "selected.h").write_text("#define VALUE 1\n")
            source = root / "unit.cpp"
            source.write_text("#include <selected.h>\n")
            entry = {
                "file": str(source),
                "directory": str(root),
                "arguments": [
                    tools["clang++"],
                    "--no-default-config",
                    "-I",
                    str(early),
                    "-I",
                    str(late),
                    "-c",
                    str(source),
                ],
            }
            commands = {"cppcheck": [preprocess_arguments(entry["arguments"], Path(entry["directory"]))]}
            first = native_inventory(native_inventories([entry], commands, root)[0])
            assert str(late / "selected.h") in first["tools"]["cppcheck"]["dependencies"]
            (early / "selected.h").write_text("#define VALUE 2\n")
            second = native_inventory(native_inventories([entry], commands, root)[0])
            assert str(early / "selected.h") in second["tools"]["cppcheck"]["dependencies"]
            assert str(late / "selected.h") not in second["tools"]["cppcheck"]["dependencies"]


class NativeDependencyMutationTests(unittest.TestCase):
    @staticmethod
    def test_native_dependency_controls() -> None:
        cases = (
            (
                "cache.py",
                '"cover": {\n            "native_kind": None,',
                '"cover": {',
                "test_compiler_kind_implementation_invalidates_native_adapters",
                "AssertionError",
            ),
            (
                "dependencies.py",
                'details["dependency-command"] = command\n    if resolved is None:',
                'details["dependency-command"] = arguments\n    if resolved is None:',
                "test_dependency_evidence_records_normalized_child_command",
                "AssertionError",
            ),
            (
                "cache.py",
                '"read_mode": None,\n            "context_cover": {',
                '"context_cover": {',
                "test_read_mode_implementation_invalidates_native_adapters",
                "AssertionError",
            ),
            (
                "cache.py",
                '"dependencies": {"clang_arguments"},',
                '"dependencies": None,',
                "test_native_metadata_does_not_invalidate_cover_signature",
                "AssertionError",
            ),
            (
                "dependencies.py",
                'record["dependencies"] = compiler_dependencies(entry, arguments, details=record)',
                (
                    'record["dependencies"] = [] if "-header" in " ".join(arguments) or "objective-c++" in arguments '
                    "else compiler_dependencies(entry, arguments, details=record)"
                ),
                "test_native_dependencies_keep_every_preprocessor_language",
                "AssertionError",
            ),
            (
                "dependencies.py",
                "for tool, arguments in commands.items():\n        record:",
                "for tool, arguments in commands.items():\n        if failures:\n            break\n        record:",
                "test_native_dependency_failures_preserve_every_context",
                "AssertionError",
            ),
            (
                "dependencies.py",
                "directory.mkdir(exist_ok=True)",
                (
                    'directory.mkdir(exist_ok=True)\n    if any(directory.glob("*.gz")):\n'
                    '        return sorted(directory.glob("*.gz"))'
                ),
                "test_native_inventory_refreshes_new_shadow_header",
                "AssertionError",
            ),
        )
        for case in cases:
            test_cache.CacheMutationTests.assert_cache_mutation(case, pattern="test_native_dependency_inventory.py")
