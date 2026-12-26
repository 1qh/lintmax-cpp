from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from typing import Any, override

from lintmax_cpp.gate import Analysis
from lintmax_cpp.process import WORK, require
from lintmax_cpp.scope import Scope


class QmlParseTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory(dir=WORK)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "Menu.qml"
        self.coverage: dict[str, Any] = {}
        require(["git", "init", "-q"], self.root)

    def compare(self, base: str, fork: str) -> Analysis:
        self.path.write_text(base)
        require(["git", "add", "--", self.path.name], self.root)
        tree = require(["git", "write-tree"], self.root).strip()
        self.path.write_text(fork)
        scope = Scope(self.root, {self.path.name: [(3, 3)]}, tree)
        analysis = Analysis(
            scope,
            {"qmlformat": "qmlformat"},
            self.root,
            fix=False,
            coverage=self.coverage,
            artifacts=self.root,
        )
        analysis.initialize_coverage()
        analysis.format_sources()
        analysis.finish_coverage()
        return analysis

    def test_shared_parse_failure(self) -> None:
        base = 'import QtQuick\nItem {\n    property string id: ""\n}\n'
        fork = base.replace('""', '"menu"')
        with redirect_stderr(io.StringIO()) as output:
            analysis = self.compare(base, fork)
        assert analysis.findings == [], analysis.findings
        row = self.coverage["qmlformat"]
        assert row["judged"] == []
        message = row["limitations"][self.path.name]
        assert message == output.getvalue().strip()
        assert self.path.name in message
        assert "property string id" in message
        assert require(["qmlformat", "--version"], self.root).strip() + " tool limitation" in message
        assert self.path.read_text() == fork

    def test_fork_parse_failure(self) -> None:
        base = "import QtQuick\nItem {\n    property string label\n}\n"
        analysis = self.compare(base, base.replace("label", "id"))
        assert len(analysis.findings) == 1
        assert analysis.findings[0].rule == "failure"
        assert f"Failed to parse {self.path}" in analysis.findings[0].message
        assert not self.coverage["qmlformat"]["limitations"]

    def test_parseable_fork_retains_layout_check(self) -> None:
        base = "import QtQuick\nItem {\n    property string id\n}\n"
        analysis = self.compare(base, base.replace("    property string id", "property string label"))
        assert analysis.findings
        assert all(finding.rule != "failure" and finding.line == 3 for finding in analysis.findings)
        assert not self.coverage["qmlformat"]["limitations"]
