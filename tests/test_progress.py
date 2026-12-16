from __future__ import annotations

import subprocess
import unittest
from unittest.mock import Mock, patch

import pytest

from lintmax_cpp.process import communicate_progress
from lintmax_cpp.progress import CpuProgress, admitted, idle_capacity


class ProgressTests(unittest.TestCase):
    @staticmethod
    def test_completed_child_wins_timeout_race() -> None:
        child = Mock()
        child.communicate.side_effect = [subprocess.TimeoutExpired(["child"], 1), ("completed\n", "")]
        child.poll.return_value = 0
        child.returncode = 0
        with (
            patch("lintmax_cpp.process.psutil.Process"),
            patch("lintmax_cpp.process.CpuProgress") as monitor,
            patch("lintmax_cpp.process.admitted", return_value=True),
            patch("lintmax_cpp.process.kill_tree") as kill,
        ):
            monitor.return_value.expired.return_value = True
            result = communicate_progress(child, ["child"], None, 1)
        assert result is not None
        assert result.returncode == 0
        assert result.stdout == "completed\n"
        child.kill.assert_not_called()
        kill.assert_not_called()

    @staticmethod
    def test_cpu_progress_renews_deadline() -> None:
        parent = Mock()
        parent.pid = 1
        parent.create_time.return_value = 1
        parent.cpu_times.return_value = Mock(user=1, system=0)
        parent.children.return_value = []
        with patch("lintmax_cpp.progress.monotonic", return_value=0) as clock:
            progress = CpuProgress(parent, 1)
            clock.return_value = 2
            assert progress.expired() is False
            assert progress.deadline == 3
            clock.return_value = 3
            parent.cpu_times.return_value = Mock(user=2, system=0)
            assert progress.expired() is False
            assert progress.deadline == 4

    def test_retry_admission_reserves_one_core(self) -> None:
        for cpus, busy, expected in (
            (10, 0, True),
            (10, 80, True),
            (10, 90, False),
            (10, 100, False),
            (1, 0, True),
            (1, 100, False),
        ):
            with (
                self.subTest(cpus=cpus, busy=busy),
                patch("lintmax_cpp.progress.os.cpu_count", return_value=cpus),
                patch("lintmax_cpp.progress.psutil.cpu_percent", return_value=busy),
            ):
                assert admitted() is expected
        assert idle_capacity(10, 0) == 9
        assert idle_capacity(10, 20) == 7

    def test_retry_admission_rejects_missing_metrics(self) -> None:
        for cpus, busy in ((None, 0), (0, 0), (10, float("nan")), (10, -1), (10, 101)):
            with (
                self.subTest(cpus=cpus, busy=busy),
                patch("lintmax_cpp.progress.os.cpu_count", return_value=cpus),
                patch("lintmax_cpp.progress.psutil.cpu_percent", return_value=busy),
                pytest.raises(ValueError, match="cannot determine CPU admission"),
            ):
                admitted()

    @staticmethod
    def test_exited_descendant_cpu_is_retained() -> None:
        parent = Mock()
        child = Mock()
        parent.pid = 1
        child.pid = 2
        parent.create_time.return_value = 1
        child.create_time.return_value = 2
        parent.cpu_times.return_value = Mock(user=1, system=0)
        child.cpu_times.return_value = Mock(user=5, system=0)
        parent.children.side_effect = [[child], [], []]
        with patch("lintmax_cpp.progress.monotonic", return_value=0) as clock:
            progress = CpuProgress(parent, 1)
            assert progress.expired() is False
            assert progress.total == 6
            clock.return_value = 0.5
            assert progress.expired() is False
            assert progress.total == 6
            clock.return_value = 1.1
            assert progress.expired() is True


if __name__ == "__main__":
    unittest.main(verbosity=2)
