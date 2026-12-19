from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from queue import Queue
from unittest.mock import patch

from lintmax_cpp.gate import Analysis
from lintmax_cpp.progress import REPORT_INTERVAL
from lintmax_cpp.scope import Scope


class PhaseTests(unittest.TestCase):
    @staticmethod
    def test_slow_tool_reports_finished_contexts() -> None:
        assert REPORT_INTERVAL == 60
        lines: Queue[str] = Queue()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            analysis = Analysis(Scope(root, {}, None), {}, root, fix=False, coverage=None, artifacts=root)
            analysis.applicable["clang-tidy"] = {1, 3, 5}

            def slow_tool() -> list[object]:
                for count, index in enumerate((1, 3), start=1):
                    analysis.completed["clang-tidy"].add(index)
                    line = lines.get(timeout=2)
                    assert line == f"lintmax-cpp: clang-tidy {count}/3 contexts, 0 s\n"
                return []

            with (
                patch("lintmax_cpp.progress.REPORT_INTERVAL", 0.1),
                patch("lintmax_cpp.progress.sys.stderr") as stream,
                patch.object(analysis, "tidy_action", slow_tool),
                patch.object(analysis, "cppcheck_action", return_value=[]),
                patch.object(analysis, "includes_action", return_value=[]),
            ):
                stream.write.side_effect = lines.put
                analysis.check_native()
                assert not analysis.findings

    @staticmethod
    def test_fast_tools_stay_quiet() -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            analysis = Analysis(Scope(root, {}, None), {}, root, fix=True, coverage=None, artifacts=root)
            analysis.applicable["clang-tidy"] = {0}
            with (
                redirect_stderr(io.StringIO()) as stream,
                patch.object(analysis, "tidy_action", return_value=[]) as tool,
                patch.object(analysis, "includes_action", return_value=[]),
            ):
                analysis.fix_native()
                tool.assert_called_once()
                assert not stream.getvalue()
