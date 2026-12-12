from __future__ import annotations

import contextlib
import io
import unittest
from unittest.mock import patch

from lintmax_cpp.cli import main
from lintmax_cpp.process import WORK


class CliTests(unittest.TestCase):
    @staticmethod
    def test_report_cannot_escape_work() -> None:
        errors = io.StringIO()
        with (
            patch("lintmax_cpp.cli.self_update") as update,
            patch("lintmax_cpp.cli.ensure_latest", return_value={}),
            patch("lintmax_cpp.cli.gate") as run,
            contextlib.redirect_stderr(errors),
        ):
            code = main(["check", ".", "--report", str(WORK.parent / "outside.json")])
        assert code == 1
        assert "report must stay inside" in errors.getvalue()
        update.assert_not_called()
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
