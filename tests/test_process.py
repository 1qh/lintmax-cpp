from __future__ import annotations

import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import psutil
import pytest

from lintmax_cpp.process import WORK, Failure, require


class ProcessTests(unittest.TestCase):
    @staticmethod
    def test_starved_child_requeues_after_admission() -> None:
        with tempfile.TemporaryDirectory(prefix="lintmax-starved-") as folder:
            root = Path(folder)
            program = (
                "import os, pathlib, signal, time\n"
                "marker = pathlib.Path('attempts')\n"
                "attempts = int(marker.read_text()) if marker.exists() else 0\n"
                "marker.write_text(str(attempts + 1))\n"
                "if not attempts: os.kill(os.getpid(), signal.SIGSTOP)\n"
                "deadline = time.monotonic() + 2.2\n"
                "while time.monotonic() < deadline: pass\n"
                "print('completed')\n"
            )
            with patch("lintmax_cpp.process.admitted", side_effect=[False, False, True]) as admission:
                assert require([sys.executable, "-c", program], root, timeout=1) == "completed\n"
            assert (root / "attempts").read_text() == "2"
            assert admission.call_count == 3

    @staticmethod
    def test_cpu_progress_outlives_wall_deadline() -> None:
        with (
            tempfile.TemporaryDirectory(prefix="lintmax-progress-") as folder,
            patch("lintmax_cpp.process.admitted", return_value=True),
        ):
            program = (
                "import time\n"
                "deadline = time.monotonic() + 2.2\n"
                "while time.monotonic() < deadline: pass\n"
                "print('completed')\n"
            )
            assert require([sys.executable, "-c", program], Path(folder), timeout=1) == "completed\n"

    @staticmethod
    def test_descendant_cpu_progress_outlives_wall_deadline() -> None:
        with (
            tempfile.TemporaryDirectory(prefix="lintmax-descendant-") as folder,
            patch("lintmax_cpp.process.admitted", return_value=True),
        ):
            child = "import time\ndeadline = time.monotonic() + 2.2\nwhile time.monotonic() < deadline: pass\n"
            program = (
                f"import subprocess, sys\nsubprocess.run([sys.executable, '-c', {child!r}], check=True)\n"
                "print('completed')\n"
            )
            assert require([sys.executable, "-c", program], Path(folder), timeout=1) == "completed\n"

    @staticmethod
    def test_sleep_is_named_hang_after_busy_host_clears() -> None:
        with (
            tempfile.TemporaryDirectory(prefix="lintmax-hang-") as folder,
            patch("lintmax_cpp.progress.psutil.Process.status", return_value=psutil.STATUS_RUNNING),
            patch("lintmax_cpp.process.admitted", side_effect=[False, True, True]) as admission,
            pytest.raises(Failure, match="no CPU progress; timeout after 1s"),
        ):
            require([sys.executable, "-c", "import time; time.sleep(60)"], Path(folder), timeout=1)
        assert admission.call_count == 3

    @staticmethod
    def test_sleeping_descendant_is_killed_with_parent() -> None:
        program = (
            "import subprocess, sys\n"
            "subprocess.run([sys.executable, '-c', "
            "'import time; print(123, flush=True); time.sleep(60)'], check=True)\n"
        )
        with (
            tempfile.TemporaryDirectory(prefix="lintmax-descendant-hang-") as folder,
            patch("lintmax_cpp.process.admitted", return_value=True),
            pytest.raises(Failure, match="no CPU progress; timeout after 1s") as caught,
        ):
            require([sys.executable, "-c", program], Path(folder), timeout=1)
        artifact = Path(str(caught.value).split("log: ", 1)[1])
        assert "123" in artifact.read_text(encoding="utf-8")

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
                with patch("lintmax_cpp.process.admitted", return_value=True), pytest.raises(Failure) as caught:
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
