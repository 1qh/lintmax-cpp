from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from typing_extensions import override

from lintmax_cpp.gate import gate
from lintmax_cpp.process import WORK, require


class ScratchTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=WORK)))
        self.enterContext(patch("lintmax_cpp.gate.WORK", self.work))
        self.root = self.work / "project"
        self.root.mkdir()
        require(["git", "init", "--quiet"], self.root)

    def test_clean(self) -> None:
        findings, _ = gate(self.root, None, None, self.root, {}, fix=True)
        assert not findings
        assert not list(self.work.glob("analysis-*"))
        assert not list(self.work.glob("failures/*"))
        assert (self.root / ".work/lintmax-cpp/cache").is_dir()

    def test_failed(self) -> None:
        command = [sys.executable, "-c", "print(42 * 43); raise SystemExit(2)"]
        coverage: dict[str, Any] = {}
        with patch("lintmax_cpp.gate.suppressions", side_effect=lambda _: require(command, self.root)):
            findings, _ = gate(self.root, None, None, self.root, {}, fix=False, coverage=coverage)
        assert len(findings) == 1
        assert not list(self.work.glob("analysis-*"))
        record = Path(coverage["policy"]["artifacts"])
        assert record.parent == self.work / "failures"
        assert json.loads((record / "failures.json").read_text()) == [findings[0].__dict__]
        (log,) = record.glob("*.log")
        assert str(log) in findings[0].message
        assert repr(command) in log.read_text()
        assert "1806" in log.read_text()

    def test_interrupted(self) -> None:
        pid = require([sys.executable, "-c", "import os; print(os.getpid())"], self.root).strip()
        dead = self.work / f"analysis-{pid}-abcdefgh"
        live = self.work / f"analysis-{os.getpid()}-abcdefgh"
        dead.mkdir()
        live.mkdir()
        (dead / "leftover").touch()
        findings, _ = gate(self.root, None, None, self.root, {}, fix=False)
        assert not findings
        assert not dead.exists()
        assert live.is_dir()
