from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from typing_extensions import override

import lintmax_cpp
from lintmax_cpp.dependencies import scanner_entries
from lintmax_cpp.engine import cppcheck_entry, cppcheck_execute, cppcheck_report, diagnostic_entry, tidy
from lintmax_cpp.gate import Analysis
from lintmax_cpp.headercheck import removal_required, syntax_arguments
from lintmax_cpp.includes import (
    compiler_args,
    includes,
    parse_reports,
    report_edits,
    suggestions,
    validate_report_uses,
    verified_reports,
    verify_consumers,
)
from lintmax_cpp.preprocess import PreprocessPolicy, cppcheck_source, modeled_roots, preprocess_arguments
from lintmax_cpp.process import WORK, compiler_require
from lintmax_cpp.qt import discover_cores, qt_mapping
from lintmax_cpp.scope import Scope
from lintmax_cpp.standard import standard_mapping
from lintmax_cpp.toolchain import ensure_latest


class IncludeAdviceTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="include-advice-", dir=WORK)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tools = ensure_latest()
        self.source = self.root / "probe.cpp"
        self.entry: dict[str, Any] = {
            "directory": str(self.root),
            "file": str(self.source),
            "arguments": [self.tools["clang++"], "-std=c++17", str(self.source)],
        }

    def test_associated_header_has_one_owner(self) -> None:
        (self.root / "public.hpp").write_text("#pragma once\nstruct Public {};\n")
        (self.root / "probe.hpp").write_text('#pragma once\n#include "public.hpp"\nPublic value();\n')
        self.source.write_text('#include "probe.hpp"\nPublic value() { return {}; }\n')
        scope = Scope(self.root, {self.source.name: [(2, 2)]}, "base")
        analysis = Analysis(scope, self.tools, self.root, fix=False, coverage=None, artifacts=self.root)
        analysis.entries = [diagnostic_entry(self.entry, "c++2c")]
        analysis.languages = ["c++"]
        analysis.applicable["clang-tidy"] = {0}
        assert any(item.rule == "misc-include-cleaner" for item in analysis.tidy_action())
        analysis.applicable["IWYU"] = {0}
        assert not any(item.rule == "misc-include-cleaner" for item in analysis.tidy_action())
        assert analysis.includes_action() == []
        (self.root / "unused.hpp").write_text("#pragma once\n")
        self.source.write_text('#include "probe.hpp"\n#include "unused.hpp"\nPublic value() { return {}; }\n')
        scope.lines[self.source.name] = [(2, 3)]
        assert not any(item.rule == "misc-include-cleaner" for item in analysis.tidy_action())
        advice = analysis.includes_action()
        assert [(item.rule, item.line) for item in advice] == [("remove", 2)], advice

    def check_shared_header(self, name: str) -> None:
        header = self.root / name
        (self.root / "provider.hpp").write_text("#pragma once\nstruct Public {};\n")
        body = "#ifdef CLIENT\nPublic* value();\n#endif\n"
        header.write_text("struct Public;\n" + body)
        self.source.write_text(f'#include "{name}"\n')
        other = self.root / ("client.cpp" if name == "probe.hpp" else "viewer.cpp")
        other.write_text(f'#include "provider.hpp"\n#define CLIENT\n#include "{name}"\n')
        client = {**self.entry, "file": str(other), "arguments": [self.tools["clang++"], str(other)]}
        scope = Scope(self.root, {name: None}, None)
        executable = self.tools["include-what-you-use"]
        assert includes(scope, [client, self.entry], executable, fix=True) == []
        assert header.read_text() == body
        advice = includes(scope, [self.entry, client], executable, fix=False)
        assert advice == [], advice

    def test_shared_associated_header_converges(self) -> None:
        self.check_shared_header("probe.hpp")

    def test_shared_standalone_header_converges(self) -> None:
        self.check_shared_header("shared.hpp")

    def test_namespace_removal_preserves_adjacent_lines(self) -> None:
        header = self.root / "probe.hpp"
        header.write_text("namespace outer::inner {\nclass Public;\nclass Keep;\n}\n")
        self.source.write_text('#include "probe.hpp"\n')
        scope = Scope(self.root, {header.name: [(2, 2)]}, "base")
        executable = self.tools["include-what-you-use"]
        assert includes(scope, [self.entry], executable, fix=True) == []
        assert header.read_text() == "namespace outer::inner {\nclass Keep;\n}\n"

    def test_header_removal_requires_every_consumer(self) -> None:
        header = self.root / "model.hpp"
        (self.root / "interface.hpp").write_text("#pragma once\nstruct Interface { void play(); };\n")
        header.write_text('#include "interface.hpp"\nstruct Interface;\nInterface* controller();\n')
        self.source.write_text('#include "model.hpp"\nvoid play() { controller()->play(); }\n')
        other = self.root / "other.cpp"
        other.write_text('#include "model.hpp"\n')
        entries = [
            {**self.entry, "file": str(other), "arguments": [self.tools["clang++"], str(other)]},
            self.entry,
        ]
        edits = {str(header): {("remove", 1, '#include "interface.hpp"')}}
        verify_consumers(edits, entries, {0: {str(header)}})
        assert edits[str(header)]
        verify_consumers(edits, entries, {key: {str(header)} for key in (0, 1)})
        assert not edits[str(header)]

    def test_unlocated_suggestions_use_changed_include_lines(self) -> None:
        self.source.write_text('#include "provider.hpp"\nint feature;\n')
        output = (
            f"{self.source} should add these lines:\n"
            "class Public;\n"
            f"{self.source} should remove these lines:\n"
            '- #include "provider.hpp"  // lines 1-1\n'
            f"The full include-list for {self.source}:\n---\n"
        )
        scope = Scope(self.root, {self.source.name: [(2, 2)]}, "base")
        reports = parse_reports(output, self.root)
        validate_report_uses(scope, reports)
        assert report_edits(scope, reports, {}, self.root / "base") == {}
        scope.lines[self.source.name] = [(1, 1)]
        validate_report_uses(scope, reports)
        edits = report_edits(scope, reports, {}, self.root / "base")
        assert ("add", 1, "class Public;") in edits[str(self.source)]
        assert ("remove", 1, '#include "provider.hpp"') in edits[str(self.source)]

    def test_private_qt_paths_share_installation_root(self) -> None:
        for layout in ("include/QtCore", "lib/QtCore.framework/Versions/A/Headers"):
            core = self.root / layout
            core.mkdir(parents=True)
            (core / "qtcoreversion.h").write_text('#define QTCORE_VERSION_STR "6.10.2"\n')
            private = core / "6.10.2/QtCore/private/qobject_p.h"
            private.parent.mkdir(parents=True)
            private.write_text("struct Private {};\n")
            (core / "qobject.h").write_text('#include "6.10.2/QtCore/private/qobject_p.h"\n')
            self.source.write_text('#include "qobject.h"\n')
            assert discover_cores([self.tools["clang++"], "-I", str(core), str(self.source)], self.root) == {core}
            paths = [str(core / "qobject.h"), str(core / "6.10.2/QtCore/private/qobject_p.h")]
            with patch("lintmax_cpp.qt.generated_mapping", return_value=self.root / "qt.imp") as generate:
                assert qt_mapping([], self.root, self.tools["include-what-you-use"], paths)
            assert generate.call_args.args[0] == core

    def test_standard_mapping_preserves_public_headers(self) -> None:
        (self.root / "alias.hpp").write_text(
            "#pragma once\n#include <unordered_set>\nusing Values = std::unordered_set<int>;\n",
        )
        (self.root / "bridge.hpp").write_text("#pragma once\n#include <vector>\ninline int marker() { return 1; }\n")
        self.source.write_text(
            '#include <cstdlib>\n#include <memory>\n#include "alias.hpp"\n#include "bridge.hpp"\n'
            "void stop() { std::_Exit(1); }\n"
            "auto count(const Values& values) { return values.size(); }\n"
            "auto size(const std::vector<int>& values) { return values.size() + marker(); }\n",
        )
        reports = suggestions(self.entry, self.tools["include-what-you-use"], [])
        edits = reports.get(str(self.source), [])
        assert not any(kind == "add" and any(token in text for token in ("<_", "<bits/")) for kind, _, text in edits)
        assert not any(kind == "remove" and text == "#include <cstdlib>" for kind, _, text in edits)
        assert any(kind == "remove" and text == "#include <memory>" for kind, _, text in edits)
        assert any(kind == "add" and text == "#include <vector>" for kind, _, text in edits)

    def test_apple_sdk_discovery_does_not_require_stdlib_dependency(self) -> None:
        headers = self.root / "sdk/usr/include"
        headers.mkdir(parents=True)
        for name in ("Availability.h", "TargetConditionals.h", "_stdio.h"):
            (headers / name).write_text("")
        dependencies = [str(headers / "_stdio.h"), str(self.root / "include/c++/16/vector")]
        mapping = self.root / "apple.imp"
        with patch("lintmax_cpp.standard.apple_mapping", return_value=mapping) as generate:
            flags = standard_mapping(dependencies, self.tools["include-what-you-use"])
        assert flags == ["-Xiwyu", f"--mapping_file={mapping}"]
        assert generate.call_args.args[0] == headers
        assert generate.call_args.kwargs == {"cxx": True}
        other = self.root / "other/usr/include/private.h"
        with patch("lintmax_cpp.standard.apple_mapping", side_effect=AssertionError("not an Apple SDK")):
            assert standard_mapping([str(other)], self.tools["include-what-you-use"]) == []

    def test_required_shared_pointer_include_survives_cleaner(self) -> None:
        (self.root / "interface.hpp").write_text("#pragma once\nstruct Interface { void play(); };\n")
        (self.root / "owner.hpp").write_text(
            "#pragma once\n#include <memory>\nstruct Interface;\nstd::shared_ptr<Interface> owner();\n",
        )
        self.source.write_text('#include "interface.hpp"\n#include "owner.hpp"\nvoid play() { owner()->play(); }\n')
        scope = Scope(self.root, {self.source.name: None}, None)
        entry = diagnostic_entry(self.entry, "c++2c")
        compiler_require([*self.entry["arguments"], "-fsyntax-only"], self.root)
        findings = tidy(scope, [entry], self.tools, self.root, fix=False)
        assert not any(
            finding.rule == "misc-include-cleaner" and "interface.hpp" in finding.message for finding in findings
        )
        saved = self.root / "probe.saved"
        shutil.copyfile(self.source, saved)
        self.source.write_text('#include "interface.hpp"\n#include "owner.hpp"\nint value;\n')
        findings = tidy(scope, [entry], self.tools, self.root, fix=False)
        assert any(finding.rule == "misc-include-cleaner" and "interface.hpp" in finding.message for finding in findings)
        shutil.copyfile(saved, self.source)
        findings = tidy(scope, [entry], self.tools, self.root, fix=False)
        assert not any(
            finding.rule == "misc-include-cleaner" and "interface.hpp" in finding.message for finding in findings
        )

    def test_iwyu_required_removals_need_compiler_proof(self) -> None:
        (self.root / "interface.hpp").write_text("#pragma once\nstruct Interface { void play(); };\n")
        (self.root / "owner.hpp").write_text(
            "#pragma once\n#include <memory>\nstruct Interface;\nstd::shared_ptr<Interface> owner();\n",
        )
        (self.root / "unused.hpp").write_text("#pragma once\nstruct Unused {};\n")
        self.source.write_text(
            '#include "interface.hpp"\n#include "owner.hpp"\n#include "unused.hpp"\nvoid play() { owner()->play(); }\n',
        )
        output = (
            f"{self.source} should add these lines:\n"
            f"{self.source} should remove these lines:\n"
            '- #include "interface.hpp"  // lines 1-1\n'
            '- #include "unused.hpp"  // lines 3-3\n'
            f"The full include-list for {self.source}:\n---\n"
        )
        items = verified_reports(self.entry, output, self.root)[str(self.source)]
        assert ("remove", 1, '#include "interface.hpp"') not in items
        assert ("remove", 3, '#include "unused.hpp"') in items

    def test_include_removals_preserve_a_shared_definition(self) -> None:
        (self.root / "interface.hpp").write_text("#pragma once\nstruct Interface { void play(); };\n")
        (self.root / "bridge.hpp").write_text('#pragma once\n#include "interface.hpp"\n')
        (self.root / "owner.hpp").write_text(
            "#pragma once\n#include <memory>\nstruct Interface;\nstd::shared_ptr<Interface> owner();\n",
        )
        self.source.write_text(
            '#include "interface.hpp"\n#include "bridge.hpp"\n#include "owner.hpp"\nvoid play() { owner()->play(); }\n',
        )
        output = (
            f"{self.source} should add these lines:\n"
            f"{self.source} should remove these lines:\n"
            '- #include "interface.hpp"  // lines 1-1\n'
            '- #include "bridge.hpp"  // lines 2-2\n'
            f"The full include-list for {self.source}:\n---\n"
        )
        items = verified_reports(self.entry, output, self.root)[str(self.source)]
        assert sum(kind == "remove" for kind, _, _ in items) == 1
        scope = Scope(self.root, {self.source.name: None}, None)
        findings = tidy(scope, [diagnostic_entry(self.entry, "c++2c")], self.tools, self.root, fix=True)
        assert not any(finding.rule == "failure" for finding in findings), findings
        compiler_require([*self.entry["arguments"], "-fsyntax-only"], self.root)

    def test_scoped_removal_cannot_depend_on_untouched_addition(self) -> None:
        (self.root / "public.hpp").write_text("#pragma once\nstruct Public {};\n")
        (self.root / "provider.hpp").write_text('#pragma once\n#include "public.hpp"\n')
        self.source.write_text('#include "provider.hpp"\nPublic legacy;\n')
        scope = Scope(self.root, {self.source.name: [(1, 1)]}, "base")
        findings = includes(scope, [self.entry], self.tools["include-what-you-use"], fix=False)
        assert findings == [], findings
        assert includes(scope, [self.entry], self.tools["include-what-you-use"], fix=True) == []
        compiler_require([*self.entry["arguments"], "-fsyntax-only"], self.root)

    def test_compiler_trials_preserve_argument_terminators(self) -> None:
        (self.root / "unused.hpp").write_text("#pragma once\nstruct Unused {};\n")
        self.source.write_text('#include "unused.hpp"\nint main() { return 0; }\n')
        self.entry["arguments"].insert(-1, "--")
        compiler_require([self.tools["clang++"], "-fsyntax-only", *self.entry["arguments"][1:]], self.root)
        assert not removal_required(self.entry, self.source, 1)
        strict = diagnostic_entry(self.entry, "c++2c")
        assert strict["arguments"].index("-Weverything") < strict["arguments"].index("--")
        for index, name in enumerate(("-o", "-include-pch", "-w", "-std=c++11", "-I", "-Werror")):
            self.source = self.root / name
            self.source.write_text('#include "unused.hpp"\nint main() { return 0; }\n')
            self.entry["file"] = str(self.source)
            self.entry["arguments"] = [self.tools["clang++"], "-x", "c++", "--", name]
            assert compiler_args(self.entry) == ["-x", "c++", "--", name]
            assert preprocess_arguments(self.entry["arguments"], Path(self.entry["directory"]))[-2:] == ["--", name]
            assert syntax_arguments(self.entry)[-2:] == ["--", name]
            assert diagnostic_entry(self.entry, "c++2c")["arguments"][-2:] == ["--", name]
            assert scanner_entries([self.entry], self.tools)[0]["arguments"][-2:] == ["--", name]
            assert cppcheck_entry(self.entry)["arguments"][-2:] == ["--", name]
            assert modeled_roots(self.entry) == frozenset()
            native = {**self.entry, "arguments": [self.tools["clang++"], "-x", "c++", "--", "./" + name]}
            policy = PreprocessPolicy(frozenset(), frozenset({str(self.source)}))
            prepared = cppcheck_source(self.root, native, self.root / f"preprocessed-{index}", policy=policy)
            assert prepared["arguments"] == [self.tools["clang++"], "-c", prepared["file"]]
            assert not removal_required(native, self.source, 1)

    def test_nested_google_test_arguments_expand_before_pasting(self) -> None:
        for macro in ("TEST", "TEST_F", "TEST_P", "TYPED_TEST", "TYPED_TEST_P"):
            folder = self.root / macro
            folder.mkdir()
            self.source.write_text(
                "#define JOIN_IMPL(a,b) a ## b\n#define JOIN(a,b) JOIN_IMPL(a,b)\n"
                f"{macro}(JOIN(Music,Xml), note) {{ int values[1] = {{}}; values[0] = 1; }}\n",
            )
            saved = folder / "probe.saved"
            shutil.copyfile(self.source, saved)
            for phase in ("green", "red", "restored"):
                if phase == "red":
                    self.source.write_text(saved.read_text().replace("values[0]", "values[3]"))
                elif phase == "restored":
                    shutil.copyfile(saved, self.source)
                errors = cppcheck_report(cppcheck_execute([self.entry], self.tools, folder))
                identifiers = {error.attrib["id"] for error in errors}
                assert "syntaxError" not in identifiers, (macro, identifiers)
                assert ("arrayIndexOutOfBounds" in identifiers) == (phase == "red"), (macro, phase, identifiers)


class IncludeAdviceMutationTests(unittest.TestCase):
    @staticmethod
    def test_advice_guards_reject_source_mutations() -> None:
        cases = {
            "unlocated": (
                "includes.py",
                'items.extend(("use", number, text) for number in anchors)',
                'raise Failure("IWYU missing symbol use location")',
                "test_unlocated_suggestions_use_changed_include_lines",
            ),
            "qt-dependency-roots": (
                "qt.py",
                'r"(.+?/(?:QtCore/',
                'r"(.+/(?:QtCore/',
                "test_private_qt_paths_share_installation_root",
            ),
            "qt-preprocessor-roots": (
                "qt.py",
                "r'^# \\d+ \"(.+?/(?:QtCore/",
                "r'^# \\d+ \"(.+/(?:QtCore/",
                "test_private_qt_paths_share_installation_root",
            ),
            "standard-mappings": (
                "includes.py",
                "*standard_mapping(dependencies, executable)",
                "*[]",
                "test_standard_mapping_preserves_public_headers",
            ),
            "sdk-discovery": (
                "standard.py",
                "root = apple_include_root(path)",
                "root = None",
                "test_apple_sdk_discovery_does_not_require_stdlib_dependency",
            ),
            "removal-plan": (
                "headercheck.py",
                "accepted.update(plan)",
                "accepted.clear()",
                "test_include_removals_preserve_a_shared_definition",
            ),
            "scoped-removal": (
                "includes.py",
                "safe = verified_edits(entry, {name: list(items) for name, items in scoped.items()})",
                "safe = scoped",
                "test_scoped_removal_cannot_depend_on_untouched_addition",
            ),
            "iwyu-removals": (
                "includes.py",
                'kind != "remove" or not removal_required(entry, path, number, additions, accepted=accepted)',
                "True",
                "test_iwyu_required_removals_need_compiler_proof",
            ),
            "cleaner-removals": (
                "engine.py",
                "and removal_required(entry, path, line, accepted=accepted)",
                "and False",
                "test_required_shared_pointer_include_survives_cleaner",
            ),
            "macro-expansion": (
                "preprocess.py",
                "expanded_model(files[2])",
                "files[2]",
                "test_nested_google_test_arguments_expand_before_pasting",
            ),
            "trial-action-order": (
                "headercheck.py",
                'return [result[0], "-fsyntax-only", *result[1:]]',
                'return [*result, "-fsyntax-only"]',
                "test_compiler_trials_preserve_argument_terminators",
            ),
            "trial-overlay-order": (
                "headercheck.py",
                '[arguments[0], "-ivfsoverlay", str(overlay), *arguments[1:]]',
                '[*arguments, "-ivfsoverlay", str(overlay)]',
                "test_compiler_trials_preserve_argument_terminators",
            ),
            "diagnostic-action-order": (
                "engine.py",
                "args[position:position] = diagnostics",
                "args.extend(diagnostics)",
                "test_compiler_trials_preserve_argument_terminators",
            ),
            "trial-terminator": (
                "headercheck.py",
                'if argument == "--":',
                "if False:",
                "test_compiler_trials_preserve_argument_terminators",
            ),
            "iwyu-terminator": (
                "includes.py",
                "return original[1:]",
                'return [argument for argument in original[1:] if argument != "--"]',
                "test_compiler_trials_preserve_argument_terminators",
            ),
            "preprocess-terminator": (
                "preprocess.py",
                'return [original[0], "-E", "-fdirectives-only", *original[1:]]',
                (
                    'return [original[0], "-E", "-fdirectives-only", '
                    '*[argument for argument in original[1:] if argument != "--"]]'
                ),
                "test_compiler_trials_preserve_argument_terminators",
            ),
            "diagnostic-terminator": (
                "engine.py",
                'if arg == "--":',
                "if False:",
                "test_compiler_trials_preserve_argument_terminators",
            ),
            "pch-terminator": (
                "engine.py",
                'if original[index] == "--":',
                "if False:",
                "test_compiler_trials_preserve_argument_terminators",
            ),
            "scanner-terminator": (
                "dependencies.py",
                'original = read_arguments(entry["arguments"], Path(entry["directory"]))',
                (
                    'original = [argument for argument in read_arguments(entry["arguments"], '
                    'Path(entry["directory"])) if argument != "--"]'
                ),
                "test_compiler_trials_preserve_argument_terminators",
            ),
            "preamble": (
                "includes.py",
                "if position < 0:",
                "if False:",
                "test_iwyu_addition_stays_in_preamble",
            ),
        }
        artifacts = Path(tempfile.mkdtemp(prefix="include-advice-controls-", dir=WORK))
        verdict = []
        for name, (module, before, after, test) in cases.items():
            with tempfile.TemporaryDirectory(prefix="include-advice-source-", dir=WORK) as temporary:
                source = Path(temporary) / "lintmax_cpp"
                shutil.copytree(Path(lintmax_cpp.__file__).parent, source, ignore=shutil.ignore_patterns("__pycache__"))
                path = source / module
                original = path.read_text()
                assert before in original
                saved = Path(temporary) / "source.saved"
                shutil.copyfile(path, saved)
                path.write_text(original.replace(before, after))
                statuses = []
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
                                "test_*.py",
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
                    statuses.append(result.returncode)
                    text = log.read_text()
                    assert "Ran 1 test in " in text, str(log)
                    assert "skipped" not in text.lower(), str(log)
                    if phase == "red":
                        assert "AssertionError" in text or "FailureError" in text, str(log)
                    else:
                        assert text.endswith("\nOK\n"), str(log)
                verdict.append({"control": name, "exits": statuses})
                (artifacts / "verdict.json").write_text(json.dumps(verdict))
                assert statuses == [1, 0], str(artifacts)
