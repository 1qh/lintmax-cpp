from __future__ import annotations

import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import pytest

from lintmax_cpp.process import WORK, Failure, require


class ProcessTests(unittest.TestCase):
    @staticmethod
    def test_timeout_retains_partial_output() -> None:
        with tempfile.TemporaryDirectory(prefix="lintmax-deadline-") as folder:
            root = Path(folder)
            child = root / "child.py"
            saved = root / "child.saved"
            program = (
                'import sys, time\nprint("ready" * 10000, flush=True)\nprint("deadline evid'
                'ence", file=sys.stderr, flush=True)\n'
            )
            child.write_text(program)
            shutil.copyfile(child, saved)
            assert require([sys.executable, str(child)], root) == "ready" * 10000 + "\n"
            child.write_text(program + "time.sleep(60)\n")
            try:
                with pytest.raises(Failure) as caught:
                    require([sys.executable, str(child)], root, timeout=1)
                message = str(caught.value)
                assert "timeout after 1s" in message
                artifact = Path(message.split("log: ", 1)[1])
                assert artifact.is_relative_to(WORK)
                assert "ready" * 10000 in artifact.read_text(encoding="utf-8")
                assert "deadline evidence" in artifact.read_text(encoding="utf-8")
                artifact.unlink()
            finally:
                shutil.copyfile(saved, child)
            assert require([sys.executable, str(child)], root) == "ready" * 10000 + "\n"
            sys.stdout.write("deadline: stalled child red; full partial output retained; copy restore green" + "\n")
            sys.stdout.flush()

    @staticmethod
    def test_artifacts_stay_in_work() -> None:
        with tempfile.TemporaryDirectory(prefix="lintmax-work-") as folder:
            assert Path(folder).is_relative_to(WORK)
            child = require([sys.executable, "-c", "import tempfile; print(tempfile.gettempdir())"], Path(folder))
            assert Path(child.strip()).is_relative_to(WORK)
            message = str(Failure("retained output\n" * 1000))
            match = re.search(r"full output: (.+)$", message)
            assert match is not None
            assert match is not None
            artifact = Path(match[1])
            assert artifact.is_relative_to(WORK)
            assert artifact.read_text(encoding="utf-8") == "retained output\n" * 1000
            artifact.unlink()

    @staticmethod
    def test_failure_output_bounded() -> None:
        with tempfile.TemporaryDirectory(prefix="lintmax-process-") as folder:
            with pytest.raises(Failure) as caught:
                require([sys.executable, "-c", 'import sys; print("x" * 20000); sys.exit(1)', "y" * 20000], Path(folder))
            message = str(caught.value)
            assert len(message) < 1500
            match = re.search(r"log: (.+)\n", message)
            assert match is not None
            assert match is not None
            artifact = Path(match[1])
            content = artifact.read_text(encoding="utf-8")
            assert "x" * 20000 in content
            assert "y" * 20000 in content
            artifact.unlink()


if __name__ == "__main__":
    unittest.main(verbosity=2)
