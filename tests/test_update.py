from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from lintmax_cpp.process import Failure
from lintmax_cpp.update import self_update


class UpdateTests(unittest.TestCase):
    @staticmethod
    def test_dependencies_upgrade_without_gate_revision_change() -> None:
        metadata = Mock()
        metadata.read_text.return_value = json.dumps({
            "url": "https://github.com/1qh/lintmax-cpp",
            "vcs_info": {"commit_id": "same"},
        })
        with (
            tempfile.TemporaryDirectory(prefix="lintmax-dependency-update-") as folder,
            patch("lintmax_cpp.update.WORK", Path(folder)),
            patch("lintmax_cpp.update.importlib.metadata.distribution", return_value=metadata),
            patch("lintmax_cpp.update.shutil.which", return_value="/bin/uv"),
            patch("lintmax_cpp.update.require") as run,
            patch("lintmax_cpp.update.run") as restart,
        ):
            self_update()
            run.assert_called_once_with(
                ["/bin/uv", "tool", "install", "--force", "--upgrade", "git+https://github.com/1qh/lintmax-cpp"],
                Path(folder) / "cache",
                timeout=600,
            )
            assert (Path(folder) / "cache/self-update").read_text() == "same\n"
            restart.assert_not_called()

    @staticmethod
    def test_pinned_source_floats_and_restarts() -> None:
        before = {
            "url": "https://github.com/1qh/lintmax-cpp",
            "vcs_info": {"commit_id": "old", "requested_revision": "old"},
        }
        after = {"url": before["url"], "vcs_info": {"commit_id": "new"}}
        old = Mock()
        old.read_text.return_value = json.dumps(before)
        new = Mock()
        new.read_text.return_value = json.dumps(after)
        with (
            tempfile.TemporaryDirectory(prefix="lintmax-update-") as folder,
            patch("lintmax_cpp.update.WORK", Path(folder)),
            patch("lintmax_cpp.update.importlib.metadata.distribution", side_effect=[old, new]),
            patch("lintmax_cpp.update.shutil.which", return_value="/bin/uv"),
            patch("lintmax_cpp.update.require") as run,
            patch("lintmax_cpp.update.run", return_value=Mock(returncode=0, stdout="ok\n", stderr="info\n")) as restart,
            patch("lintmax_cpp.update.sys.stdout.write") as stdout,
            patch("lintmax_cpp.update.sys.stderr.write") as stderr,
        ):
            with pytest.raises(SystemExit) as exited:
                self_update()
            assert exited.value.code == 0
            run.assert_called_once_with(
                ["/bin/uv", "tool", "install", "--force", "--upgrade", "git+https://github.com/1qh/lintmax-cpp"],
                Path(folder) / "cache",
                timeout=600,
            )
            restart.assert_called_once_with(
                [sys.executable, "-m", "lintmax_cpp.cli", *sys.argv[1:]],
                Path.cwd(),
                timeout=600,
            )
            stdout.assert_called_once_with("ok\n")
            stderr.assert_called_once_with("info\n")
            assert (Path(folder) / "cache/self-update").read_text() == "new\n"

    @staticmethod
    def test_failed_upgrade_never_stamps_or_restarts() -> None:
        origin = Mock()
        origin.read_text.return_value = json.dumps({
            "url": "https://github.com/1qh/lintmax-cpp",
            "vcs_info": {"commit_id": "old"},
        })
        with (
            tempfile.TemporaryDirectory(prefix="lintmax-update-") as folder,
            patch("lintmax_cpp.update.WORK", Path(folder)),
            patch("lintmax_cpp.update.importlib.metadata.distribution", return_value=origin),
            patch("lintmax_cpp.update.shutil.which", return_value="/bin/uv"),
            patch("lintmax_cpp.update.require", side_effect=Failure("upgrade failed")),
            patch("lintmax_cpp.update.run") as restart,
        ):
            with pytest.raises(Failure):
                self_update()
            restart.assert_not_called()
            assert not (Path(folder) / "cache/self-update").exists()


if __name__ == "__main__":
    unittest.main(verbosity=2)
