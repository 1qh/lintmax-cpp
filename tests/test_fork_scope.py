from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import test_qt
import yaml
from test_engines import _EngineFixture, installed

import lintmax_cpp
from lintmax_cpp.engine import TidyAnalysis, cppcheck, format_file, qmllint, scoped_format, tidy, upstream_style
from lintmax_cpp.includes import apply_edits, includes
from lintmax_cpp.process import WORK, require
from lintmax_cpp.scope import Scope


class ForkScopeTests(unittest.TestCase):
    @staticmethod
    def test_qml_join_requires_both_lines() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            path = root / "PaletteTree.qml"
            original = "Item {\n    width: parent.width\n        + 1\n}\n"
            normalized = "Item {\n    width: parent.width + 1\n}\n"
            path.write_text(original)
            scope = Scope(root, {path.name: [(3, 3)]}, "base")
            assert scoped_format(scope, path.name, normalized, "qmlformat", fix=False) == []
            assert scoped_format(scope, path.name, normalized, "qmlformat", fix=True) == []
            assert path.read_text() == original
            scope.lines[path.name] = [(2, 3)]
            assert scoped_format(scope, path.name, normalized, "qmlformat", fix=False)
            assert scoped_format(scope, path.name, normalized, "qmlformat", fix=True) == []
            assert path.read_text() == normalized

    @staticmethod
    def test_moved_upstream_binding() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            path = root / "NotationPage.qml"
            original = 'Item {\n    name: "Panel"\n    enabled: root.visible\n    function f() { run(); }\n}\n'
            normalized = (
                'Item {\n    enabled: root.visible\n    name: "Panel"\n    function f() {\n        run();\n    }\n}\n'
            )
            path.write_text(original)
            scope = Scope(root, {path.name: [(2, 2)]}, "base")
            assert scoped_format(scope, path.name, normalized, "qmlformat", fix=False) == []
            assert scoped_format(scope, path.name, normalized, "qmlformat", fix=True) == []
            assert path.read_text() == original

    @staticmethod
    def test_misformatted_feature_binding() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            path = root / "NotationPage.qml"
            original = 'Item {\n name:"Panel"\n    enabled: root.visible\n    function f() { run(); }\n}\n'
            normalized = (
                'Item {\n    enabled: root.visible\n    name: "Panel"\n    function f() {\n        run();\n    }\n}\n'
            )
            path.write_text(original)
            scope = Scope(root, {path.name: [(2, 2)]}, "base")
            findings = scoped_format(scope, path.name, normalized, "qmlformat", fix=False)
            assert [item.line for item in findings] == [2]
            assert scoped_format(scope, path.name, normalized, "qmlformat", fix=True) == []
            assert path.read_text() == original.replace(' name:"Panel"', '    name: "Panel"')

    @staticmethod
    def test_feature_wrap_before_upstream_brace() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            path = root / "PalettesPanel.qml"
            path.write_text("Item {\n    Binding {\n        value: a + b\n}\n}\n")
            normalized = "Item {\n    Binding {\n        value: a\n               + b\n    }\n}\n"
            scope = Scope(root, {path.name: [(3, 4)]}, "base")
            assert scoped_format(scope, path.name, normalized, "qmlformat", fix=True) == []
            assert path.read_text() == normalized

    @staticmethod
    def test_locationless_lifetime_notes() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            header = root / "engravingitem.h"
            header.write_text("legacy\nfeature\n")
            entry = {"directory": str(root), "file": "videowriter.cpp"}
            scope = Scope(root, {entry["file"]: [(1, 1)]}, "base")
            message = "implicit this in intra-TU function should be marked [[clang::lifetimebound]]"
            rule = "clang-diagnostic-lifetime-safety-intra-tu-suggestions"
            diagnostic = {
                "DiagnosticMessage": {"FileOffset": 0, "FilePath": "", "Message": message},
                "DiagnosticName": rule,
                "Level": "Error",
                "Notes": [
                    {"FileOffset": 0, "FilePath": header.name, "Message": "param returned here"},
                    {"FileOffset": 0, "FilePath": header.name, "Message": "expanded from macro 'CONVERT'"},
                    {"FileOffset": 0, "FilePath": "", "Message": "expanded from here"},
                    {"FileOffset": 7, "FilePath": header.name, "Message": "param returned here"},
                ],
            }
            exported = root / "598.yaml"
            exported.write_text(yaml.safe_dump({"Diagnostics": [diagnostic]}))
            result = CompletedProcess([], 1, f"error: {message} [{rule},-warnings-as-errors]\n", "")
            analysis = TidyAnalysis(scope, fix=False)
            assert analysis.consume(entry, exported, result)
            assert analysis.findings == []
            scope.lines[header.name] = [(2, 2)]
            assert analysis.consume(entry, exported, result)
            assert [(item.path, item.line) for item in analysis.findings] == [(header.name, 2)]
            del scope.lines[header.name]
            result.stdout += (
                "videowriter.cpp:962:39: error: invalid bitwise operation [clang-diagnostic-enum-enum-conversion]"
            )
            result.stderr = "Error while processing videowriter.cpp.\n"
            blocked = TidyAnalysis(scope, fix=False)
            assert not blocked.consume(entry, exported, result)
            assert len(blocked.findings) == 1
            assert "invalid bitwise operation" in blocked.findings[0].message
            assert message not in blocked.findings[0].message

    @staticmethod
    def test_cpp_include_sorting_cannot_drop_changed_header() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            path = root / "probe.cpp"
            original = '#include "z.hpp"\n#include "a.hpp"\n'
            path.write_text(original)
            scope = Scope(root, {path.name: [(2, 2)]}, "base")
            findings = format_file(scope, path.name, tools, fix=True)
            assert findings, path.read_text()
            assert path.read_text() == original
            scope.lines[path.name] = None
            assert format_file(scope, path.name, tools, fix=True) == []
            assert path.read_text() == '#include "a.hpp"\n#include "z.hpp"\n'
            assert format_file(scope, path.name, tools, fix=False) == []

    @staticmethod
    def test_iwyu_additions_deduplicate_across_context_locations() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            path = root / "probe.cpp"
            path.write_text('#include "anchor.hpp"\nint first;\nint second;\n')
            scope = Scope(root, {path.name: [(1, 3)]}, None)
            edits = {str(path): {("add", 2, '#include "public.hpp"'), ("add", 3, '#include "public.hpp"')}}
            assert apply_edits(scope, edits) == []
            assert path.read_text().count('#include "public.hpp"') == 1

    @staticmethod
    def test_qt_mapping_retains_changed_public_provider_location() -> None:
        fixture = test_qt.QtTests("test_generated_mapping_replaces_private_headers_without_hiding_missing_public_include")
        fixture.setUp()
        try:
            scope = Scope(fixture.root, {"probe.cpp": [(10, 10)]}, None)
            findings = includes(scope, [fixture.entry], fixture.tools["include-what-you-use"], fix=False)
            assert any(finding.rule == "add" and finding.message == "#include <QtMinMax>" for finding in findings), str(
                findings,
            )
            assert all(finding.line == 10 for finding in findings), str(findings)
        finally:
            fixture.doCleanups()

    @staticmethod
    def test_iwyu_removal_cannot_move_insertion_into_upstream() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            path = root / "probe.cpp"
            original = '#include "removed.hpp"\nint legacy;\nint other;\nPublic feature;\n#include "upstream.hpp"\n'
            path.write_text(original)
            scope = Scope(root, {path.name: [(1, 1), (4, 4)]}, None)
            edits = {str(path): {("remove", 1, '#include "removed.hpp"'), ("add", 4, '#include "public.hpp"')}}
            assert apply_edits(scope, edits)
            assert path.read_text() == original

    @staticmethod
    def test_added_qml_receives_complete_normalization() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            path = root / "Added.qml"
            path.write_text("import QtQuick\nItem {\n property int zzz:1\n property int aaa:2\n}\n")
            scope = Scope(root, {path.name: None}, None)
            assert format_file(scope, path.name, tools, fix=False)
            assert format_file(scope, path.name, tools, fix=True) == []
            assert path.read_text().index("aaa") < path.read_text().index("zzz")
            assert format_file(scope, path.name, tools, fix=False) == []

    @staticmethod
    def test_cpp_formatter_changes_only_requested_lines() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            path = root / "probe.cpp"
            path.write_text("int legacy=1;\nint feature=2;\n")
            scope = Scope(root, {path.name: [(2, 2)]}, "base")
            assert format_file(scope, path.name, tools, fix=False)
            assert format_file(scope, path.name, tools, fix=True) == []
            assert path.read_text() == "int legacy=1;\nint feature = 2;\n"
            assert format_file(scope, path.name, tools, fix=False) == []

    @staticmethod
    def test_qml_feature_ranges_preserve_upstream_layout() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            for name in ("BasicTableView.qml", "FlatButton.qml", "StyledMenu.qml"):
                path = root / name
                path.write_text("import QtQuick\nItem {\n property int legacy: 1\n property int feature: 2\n}\n")
                saved = root / (name + ".saved")
                shutil.copyfile(path, saved)
                scope = Scope(root, {name: [(4, 4)]}, "base")
                assert format_file(scope, name, tools, fix=False)
                assert format_file(scope, name, tools, fix=True) == []
                assert path.read_text().splitlines()[2] == " property int legacy: 1"
                assert path.read_text().splitlines()[3] == "    property int feature: 2"
                assert format_file(scope, name, tools, fix=False) == []
                shutil.copyfile(saved, path)
                assert format_file(scope, name, tools, fix=False)

    @staticmethod
    def test_upstream_checks_only_changed_lines() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            script = root / "buildscripts/ci/checkcodestyle/checkcodestyle.cmake"
            script.parent.mkdir(parents=True)
            script.write_text('execute_process(COMMAND "${CMAKE_COMMAND}" -E true)\n')
            path = root / "probe.cpp"
            path.write_text("int legacy;\nint feature;\n")
            require(["git", "init", "--quiet"], root)
            require(["git", "add", "--", "."], root)
            require(
                ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@localhost", "commit", "-qm", "base"],
                root,
            )
            scope = Scope(root, {"probe.cpp": [(2, 2)]}, "HEAD")

            def style(_tools: dict[str, str], _clone: Path, _script: str, scan: Path) -> CompletedProcess[str]:
                target = scan / "probe.cpp"
                target.write_text("  int legacy;\nint feature;\n")
                return CompletedProcess([], 1, "Code style is incorrect", "")

            with patch("lintmax_cpp.engine.style_run", side_effect=style):
                assert upstream_style(scope, {}) == []
            assert path.read_text() == "int legacy;\nint feature;\n"
            assert scoped_format(scope, "probe.cpp", "  int legacy;\n  int feature;\n", "upstream-style", fix=False)
            assert scoped_format(scope, "probe.cpp", "  int legacy;\n  int feature;\n", "upstream-style", fix=True) == []
            assert path.read_text() == "int legacy;\n  int feature;\n"

    @staticmethod
    def test_iwyu_additions_require_changed_symbol_use() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            (root / "public.hpp").write_text("struct Public {};\n")
            (root / "provider.hpp").write_text('#include "public.hpp"\n')
            path = root / "probe.cpp"
            path.write_text('#include "provider.hpp"\nPublic legacy;\nint feature;\n')
            entry = {"directory": str(root), "file": str(path), "arguments": [tools["clang++"], "-std=c++17", str(path)]}
            scope = Scope(root, {"probe.cpp": [(3, 3)]}, None)
            assert includes(scope, [entry], tools["include-what-you-use"], fix=False) == []
            saved = root / "probe.saved"
            shutil.copyfile(path, saved)
            path.write_text(path.read_text().replace("int feature;", "Public feature;"))
            try:
                findings = includes(scope, [entry], tools["include-what-you-use"], fix=False)
                assert any(finding.rule == "add" and '"public.hpp"' in finding.message for finding in findings)
                assert includes(scope, [entry], tools["include-what-you-use"], fix=True)
                assert path.read_text().startswith('#include "provider.hpp"\n')
            finally:
                shutil.copyfile(saved, path)
            assert includes(scope, [entry], tools["include-what-you-use"], fix=False) == []

    @staticmethod
    def test_iwyu_forward_declaration_uses_changed_location() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            (root / "public.hpp").write_text("struct Public {};\n")
            (root / "provider.hpp").write_text('#include "public.hpp"\n')
            path = root / "probe.cpp"
            path.write_text('#include "provider.hpp"\nPublic* legacy;\nPublic* feature;\n')
            entry = {"directory": str(root), "file": str(path), "arguments": [tools["clang++"], "-std=c++17", str(path)]}
            scope = Scope(root, {path.name: [(3, 3)]}, None)
            findings = includes(scope, [entry], tools["include-what-you-use"], fix=False)
            assert any(finding.rule == "add" and finding.message == "struct Public;" for finding in findings), str(
                findings,
            )
            assert all(finding.line == 3 for finding in findings), str(findings)
            scope.lines[path.name] = []
            assert includes(scope, [entry], tools["include-what-you-use"], fix=False) == []


class ForkAnalyzerTests(_EngineFixture):
    def test_native_findings_land_on_changed_lines(self) -> None:
        self.source.write_text("int legacy() { int* p = nullptr; return *p; }\nint feature() { return 1; }\n")
        scope = Scope(self.root, {"main.cpp": [(2, 2)]}, "base")
        checks = {
            "clang-tidy": lambda: tidy(scope, self.entries, self.tools, self.build, fix=False),
            "cppcheck": lambda: cppcheck(scope, self.entries, self.tools, self.build),
        }
        saved = self.root / "main.saved"
        shutil.copyfile(self.source, saved)
        for tool, check in checks.items():
            assert all(finding.line == 2 for finding in check()), tool
            self.source.write_text(
                "int legacy() { int* p = nullptr; return *p; }\nint feature() { int* p = nullptr; return *p; }\n",
            )
            try:
                findings = check()
                assert any("null" in finding.rule.lower() for finding in findings), str(findings)
                assert all(finding.line == 2 for finding in findings), str(findings)
            finally:
                shutil.copyfile(saved, self.source)
            assert all(finding.line == 2 for finding in check()), tool

    def test_qml_findings_land_on_changed_lines(self) -> None:
        self.qml.write_text("import QtQuick\nItem {\nproperty int legacy: absent\nproperty int feature: 1\n}\n")
        scope = Scope(self.root, {"Probe.qml": [(4, 4)]}, "base")
        assert qmllint(scope, self.tools, fix=False) == []
        saved = self.root / "qml.saved"
        shutil.copyfile(self.qml, saved)
        self.qml.write_text(self.qml.read_text().replace("feature: 1", "feature: missing"))
        try:
            findings = qmllint(scope, self.tools, fix=False)
            assert findings, str(findings)
            assert all(finding.line == 4 for finding in findings), str(findings)
        finally:
            shutil.copyfile(saved, self.qml)
        assert qmllint(scope, self.tools, fix=False) == []


class ForkMutationTests(unittest.TestCase):
    @staticmethod
    def test_scope_guards_reject_source_mutations() -> None:
        cases = {
            "wrap": (
                "engine.py",
                'aligned[start:end] = ["".join(new[left:right]), *([""] * (end - start - 1))]',
                "aligned[start:end] = new[left:right]",
                "test_feature_wrap_before_upstream_brace",
            ),
            "move": (
                "engine.py",
                "return qml_partial_layout(old, new, old_keys, new_keys, owned)",
                "return new, []",
                "test_moved_upstream_binding",
            ),
            "binding": (
                "engine.py",
                "return qml_partial_layout(old, new, old_keys, new_keys, owned)",
                "return old, []",
                "test_misformatted_feature_binding",
            ),
            "notes": (
                "engine.py",
                "tidy_note_location(sources, entry, scope)",
                "tidy_note_location(sources, entry, None)",
                "test_locationless_lifetime_notes",
            ),
            "abort": (
                "engine.py",
                'detail = "\\n".join(errors) or result.stderr',
                "detail = result.stdout + result.stderr",
                "test_locationless_lifetime_notes",
            ),
            "inventory": (
                "engine.py",
                "and format_token_inventory(old, tool) != format_token_inventory(candidate, tool)",
                "and False",
                "test_cpp_include_sorting_cannot_drop_changed_header",
            ),
            "atomic": (
                "includes.py",
                "if unplaced:\n                continue",
                "if False:\n                continue",
                "test_iwyu_removal_cannot_move_insertion_into_upstream",
            ),
            "additions": (
                "includes.py",
                'additions = sorted({text + "\\n" for kind, _, text in items if kind == "add"})',
                'additions = sorted(text + "\\n" for kind, _, text in items if kind == "add")',
                "test_iwyu_additions_deduplicate_across_context_locations",
            ),
            "insertion": (
                "includes.py",
                "scope.contains(path, line_numbers[index])",
                "scope.contains(path, index + 1)",
                "test_iwyu_removal_cannot_move_insertion_into_upstream",
            ),
            "qml": (
                "engine.py",
                'if tool == "qmlformat" and scope.lines[name] is not None:',
                'if tool == "unused" and scope.lines[name] is not None:',
                "test_qml_feature_ranges_preserve_upstream_layout",
            ),
            "upstream": (
                "engine.py",
                'findings.extend(scoped_format(scope, name, target.read_text(), "upstream-style", fix=False))',
                'findings.append(Finding("upstream-style", name, 1, "format", "whole file"))',
                "test_upstream_checks_only_changed_lines",
            ),
            "iwyu": (
                "includes.py",
                'if kind == "add" and scope.lines[relative_name] is not None and text not in used:',
                (
                    'if kind == "add" and scope.lines[relative_name] is not None and text not in used:\n'
                    "                edits.setdefault(name, []).append((kind, line, text))"
                ),
                "test_iwyu_additions_require_changed_symbol_use",
            ),
        }
        artifacts = Path(tempfile.mkdtemp(prefix="run10-controls-", dir=WORK))
        for name, (module, before, after, test) in cases.items():
            with tempfile.TemporaryDirectory(dir=WORK) as temporary:
                source = Path(temporary) / "lintmax_cpp"
                shutil.copytree(Path(lintmax_cpp.__file__).parent, source, ignore=shutil.ignore_patterns("__pycache__"))
                path = source / module
                original = path.read_text()
                assert original.count(before) == 1
                saved = Path(temporary) / "source.saved"
                shutil.copyfile(path, saved)
                path.write_text(original.replace(before, after))
                for phase in ("red", "restored"):
                    if phase == "restored":
                        shutil.copyfile(saved, path)
                        shutil.rmtree(source / "__pycache__", ignore_errors=True)
                    log = artifacts / f"{name}-{phase}.log"
                    with log.open("w") as output:
                        result = subprocess.run(
                            [
                                sys.executable,
                                "-m",
                                "unittest",
                                "discover",
                                "-s",
                                "tests",
                                "-p",
                                "test_fork_scope.py",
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
                        )
                    text = log.read_text()
                    assert "Ran 1 test in " in text, str(log)
                    assert "skipped" not in text.lower(), str(log)
                    assert result.returncode == (1 if phase == "red" else 0), str(log)
                    assert "AssertionError" in text if phase == "red" else text.endswith("\nOK\n"), str(log)
            sys.stdout.write(f"scope guard {name}: planted source red; copy restore green; evidence: {artifacts}\n")
            sys.stdout.flush()
