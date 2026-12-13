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

import pytest
from typing_extensions import override

import lintmax_cpp
from lintmax_cpp.includes import compiler_args, suggestions
from lintmax_cpp.process import WORK, Failure, compiler_run, require
from lintmax_cpp.qt import generated_mapping, generator_input, qt_mapping, qt_modules
from lintmax_cpp.toolchain import ensure_latest


class QtTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="qt-fixture-", dir=WORK)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tools = ensure_latest()
        prefix = Path(require(["brew", "--prefix", "qtbase"], self.root).strip())
        self.source = self.root / "probe.cpp"
        self.source.write_text(
            '#include <QObject>\n#include <QtCore/qobjectdefs.h>\n#include "bridge.hpp"\n'
            "auto connectObjects(QObject* sender, QObject* receiver) -> QMetaObject::Connection {\n"
            "return QObject::connect(sender, &QObject::destroyed, receiver, &QObject::deleteLater);\n}\n"
            "auto valueCount(const std::vector<int>& values) -> std::vector<int>::size_type {\n"
            "return values.size() + marker();\n}\n",
            encoding="utf-8",
        )
        self.source.write_text(self.source.read_text() + "int maximum(int a, int b) { return qMax(a, b); }\n")
        (self.root / "bridge.hpp").write_text("#include <vector>\ninline int marker() { return 0; }\n")
        self.entry: dict[str, Any] = {
            "directory": str(self.root),
            "file": str(self.source),
            "arguments": [self.tools["clang++"], "-std=c++23", "-fPIC"],
        }
        if (prefix / "lib/QtCore.framework").is_dir():
            self.entry["arguments"].extend([
                "-F",
                str(prefix / "lib"),
                "-isystem",
                str(prefix / "lib/QtCore.framework/Headers"),
            ])
        else:
            self.entry["arguments"].extend([
                "-isystem",
                str(prefix / "include"),
                "-isystem",
                str(prefix / "include/QtCore"),
            ])
        self.entry["arguments"].extend(["-c", str(self.source)])

    def test_generated_mapping_replaces_private_headers_without_hiding_missing_public_include(self) -> None:
        executable = self.tools["include-what-you-use"]
        unmapped = compiler_run([executable, "-Xiwyu", "--error=1", *compiler_args(self.entry)], self.root)
        (WORK / "run7-unmapped.log").write_text(unmapped.stdout + unmapped.stderr)
        assert unmapped.returncode == 1
        assert "#include <qminmax.h>" in unmapped.stderr
        (self.root / "unmapped.log").write_text(unmapped.stdout + unmapped.stderr)
        mapped = suggestions(self.entry, executable, [])
        additions = [text for kind, _, text in mapped[str(self.source)] if kind == "add"]
        assert "#include <vector>" in additions
        assert not any("qobjectdefs_impl.h" in text for text in additions)
        assert not any("qminmax.h" in text for text in additions)
        saved = self.root / "probe.saved"
        self.source.write_text(
            "#include <vector>\n#include <QtMinMax>\n"
            + self.source.read_text().replace("<QtCore/qobjectdefs.h>", "<QMetaObject>"),
        )
        shutil.copyfile(self.source, saved)
        assert suggestions(self.entry, executable, []).get(str(self.source), []) == []
        self.source.write_text(saved.read_text().replace("#include <vector>\n", ""))
        assert any(text == "#include <vector>" for _, _, text in suggestions(self.entry, executable, [])[str(self.source)])
        shutil.copyfile(saved, self.source)
        assert suggestions(self.entry, executable, []).get(str(self.source), []) == []
        sys.stdout.write("Qt mapping: unmapped private header red; mapped public include red; copy restoration green\n")

    def test_mapping_uses_entry_qt_and_cache_is_versioned(self) -> None:
        executable = self.tools["include-what-you-use"]
        arguments = [self.entry["arguments"][0], *compiler_args(self.entry)]
        flags = qt_mapping(arguments, self.root, executable)
        mapping = Path(flags[1].split("=", 1)[1])
        assert mapping.is_file()
        assert "qobjectdefs_impl" in mapping.read_text(encoding="utf-8")
        timestamp = mapping.stat().st_mtime_ns
        generated_mapping.cache_clear()
        with patch("lintmax_cpp.qt.require", side_effect=AssertionError("cached mapping regenerated")):
            assert qt_mapping(arguments, self.root, executable) == flags
        assert mapping.stat().st_mtime_ns == timestamp
        with patch("lintmax_cpp.qt.generated_mapping", return_value=mapping) as generate:
            assert qt_mapping(arguments, self.root, executable) == flags
        core, _, version = generate.call_args.args
        assert (core / "qtcoreversion.h").is_file()
        assert version in mapping.parts
        assert str(core).startswith(str(Path(require(["brew", "--prefix", "qtbase"], self.root).strip()).resolve()))
        prelude = self.root / "prelude.hpp"
        prelude.write_text("#include <QObject>\n#include <QMetaObject>\n")
        assert qt_mapping([*arguments, "-include", str(prelude)], self.root, executable) == flags
        self.source.write_text("int value = 0;\n")
        assert qt_mapping(arguments, self.root, executable) == []
        self.source.write_text('#include "missing.hpp"\n')
        with pytest.raises(Failure, match="Qt include discovery failed"):
            qt_mapping(arguments, self.root, executable)

    def test_transitive_ownership_preserves_direct_public_providers(self) -> None:
        core = self.root / "QtCore"
        core.mkdir()
        (core / "QObject").write_text('#include "qobject.h"\n')
        (core / "QMap").write_text('#include "qmap.h"\n')
        (core / "qobject.h").write_text('#include <QtCore/qimpl.h>\n#include "qmap.h"\n')
        (core / "qmap.h").write_text("")
        (core / "qimpl.h").write_text('#include "qobject.h"\n')
        output = self.root / "headers"
        generator_input({"QtCore": core}, output)
        text = (output / "QtCore/QObject").read_text()
        assert '#include "qimpl.h"' in text
        assert '#include "qobject.h"' in text
        assert "qmap.h" not in text
        assert (output / "QtCore/QMap").read_text() == '#include "qmap.h"\n'
        (self.root / "ownership.json").write_text(json.dumps({"QObject": text}))
        framework = self.root / "lib/QtCore.framework/Headers"
        framework.mkdir(parents=True)
        (self.root / "lib/QtRuntimeOnly.framework").mkdir()
        assert qt_modules(framework) == {"QtCore": framework}


class QtMutationTests(unittest.TestCase):
    @staticmethod
    def test_qt_mapping_guards_detect_source_mutations() -> None:
        artifacts = Path(tempfile.mkdtemp(prefix="qt-controls-", dir=WORK))
        cases = {
            "mapping-argument": (
                "includes.py",
                "*mapping, *checks, *arguments",
                "*checks, *arguments",
                "test_generated_mapping_replaces_private_headers_without_hiding_missing_public_include",
            ),
            "transitive-owner": (
                "qt.py",
                "includes = direct | (visited - owned)",
                "includes = direct",
                "test_transitive_ownership_preserves_direct_public_providers",
            ),
            "qt-discovery": (
                "qt.py",
                "for line in lines",
                "for line in ()",
                "test_mapping_uses_entry_qt_and_cache_is_versioned",
            ),
        }
        results = []
        for name, (module, before, after, test) in cases.items():
            with tempfile.TemporaryDirectory(prefix="qt-source-", dir=WORK) as temporary:
                source = Path(temporary) / "lintmax_cpp"
                shutil.copytree(Path(lintmax_cpp.__file__).parent, source, ignore=shutil.ignore_patterns("__pycache__"))
                path = source / module
                original = path.read_text()
                assert original.count(before) == 1
                saved = Path(temporary) / "source.saved"
                shutil.copyfile(path, saved)
                path.write_text(original.replace(before, after, 1))
                statuses = []
                for phase in ("red", "restored"):
                    if phase == "restored":
                        shutil.copyfile(saved, path)
                        shutil.rmtree(source / "__pycache__", ignore_errors=True)
                    log = artifacts / f"{name}-{phase}.log"
                    with log.open("w") as output:
                        status = subprocess.run(
                            [
                                sys.executable,
                                "-m",
                                "unittest",
                                "discover",
                                "-s",
                                "tests",
                                "-p",
                                "test_qt.py",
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
                        ).returncode
                    statuses.append(status)
                    text = log.read_text()
                    assert "Ran 1 test in " in text, str(log)
                    assert "skipped" not in text.lower(), str(log)
                    if phase == "red":
                        assert "FAIL:" in text or "ERROR:" in text, str(log)
                        assert "NameError" not in text, str(log)
                        assert "ImportError" not in text, str(log)
                    else:
                        assert "\nOK\n" in text, str(log)
                results.append({"control": name, "red_exit": statuses[0], "restored_exit": statuses[1]})
                (artifacts / "verdict.json").write_text(json.dumps(results, indent=2) + "\n")
                assert statuses == [1, 0], str(artifacts)
                sys.stdout.write(f"Qt guard {name}: planted source defect red; copy restoration green\n")
                sys.stdout.flush()
