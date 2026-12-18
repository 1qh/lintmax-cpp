from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from lintmax_cpp import cache
from lintmax_cpp.process import WORK, Failure

if TYPE_CHECKING:
    from typing import TextIO


class SourceContractTests(unittest.TestCase):
    @staticmethod
    def run_private(test: str) -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            shutil.copytree(
                Path(cache.__file__).parent,
                root / "lintmax_cpp",
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            shutil.copyfile(__file__, root / "test_source_contract.py")
            script = (
                "import unittest; from test_source_contract import SourceContractTests; "
                "result=unittest.TextTestRunner().run(unittest.TestSuite([SourceContractTests(" + repr(test) + ")])); "
                "raise SystemExit(not result.wasSuccessful())"
            )
            result = subprocess.run(
                [sys.executable, "-c", script],
                cwd=root,
                env={
                    **os.environ,
                    "PYTHONPATH": str(root),
                    "LINTMAX_SOURCE_CONTRACT_PRIVATE": "1",
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
                check=False,
                capture_output=True,
                text=True,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            assert result.stderr.endswith("\nOK\n"), result.stderr

    @staticmethod
    def test_physical_source_drift_blocks_keys_and_publication() -> None:
        if os.environ.get("LINTMAX_SOURCE_CONTRACT_PRIVATE") != "1":
            SourceContractTests.run_private("test_physical_source_drift_blocks_keys_and_publication")
            return
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            entry = {"directory": temporary, "lintmax-cache": {"identity": "probe", "root": temporary}}
            directory = cache.context_directory(entry, "clang-tidy", sys.executable, {})
            assert directory is not None
            target = Path(cache.__file__).parent / "gate.py"
            saved = root / "gate.saved"
            shutil.copyfile(target, saved)
            try:
                target.write_bytes(saved.read_bytes() + b"\nSOURCE_DRIFT_PROBE = True\n")
                with pytest.raises(Failure, match=r"restart required: gate\.py"):
                    cache.context_directory(entry, "clang-tidy", sys.executable, {})
                with pytest.raises(Failure, match=r"restart required: gate\.py"):
                    cache.write_result(directory, {"raw": "must not publish"})
                assert not (directory / "result.json").exists()
            finally:
                shutil.copyfile(saved, target)
            assert cache.context_directory(entry, "clang-tidy", sys.executable, {}) == directory
            cache.write_result(directory, {"raw": "restored"})
            assert cache.read_result(directory) == {"raw": "restored"}

    @staticmethod
    def test_drift_during_key_is_detected() -> None:
        if os.environ.get("LINTMAX_SOURCE_CONTRACT_PRIVATE") != "1":
            SourceContractTests.run_private("test_drift_during_key_is_detected")
            return
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            entry = {"directory": temporary, "lintmax-cache": {"identity": "probe", "root": temporary}}
            target = Path(cache.__file__).parent / "gate.py"
            saved = root / "gate.saved"
            shutil.copyfile(target, saved)
            original = cache.executable_digest

            def drift(executable: str, directory: Path) -> str:
                target.write_bytes(saved.read_bytes() + b"\nSOURCE_DRIFT_PROBE = True\n")
                return original(executable, directory)

            try:
                with (
                    patch.object(cache, "executable_digest", side_effect=drift),
                    pytest.raises(Failure, match="restart required"),
                ):
                    cache.context_directory(entry, "clang-tidy", sys.executable, {})
            finally:
                shutil.copyfile(saved, target)
            directory = cache.context_directory(entry, "clang-tidy", sys.executable, {})
            assert directory is not None
            original_dump = cache.json.dump

            def publish_drift(value: object, output: TextIO) -> None:
                original_dump(value, output)
                target.write_bytes(saved.read_bytes() + b"\nSOURCE_DRIFT_PROBE = True\n")

            try:
                with (
                    patch.object(cache.json, "dump", side_effect=publish_drift),
                    pytest.raises(Failure, match="restart required"),
                ):
                    cache.write_result(directory, {"raw": "must not publish"})
                assert list(directory.iterdir()) == []
            finally:
                shutil.copyfile(saved, target)

    @staticmethod
    def test_fresh_reporting_edit_reuses_raw_key() -> None:
        if os.environ.get("LINTMAX_SOURCE_CONTRACT_PRIVATE") != "1":
            SourceContractTests.run_private("test_fresh_reporting_edit_reuses_raw_key")
            return
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            entry = {"directory": temporary, "lintmax-cache": {"identity": "probe", "root": temporary}}
            directory = cache.context_directory(entry, "clang-tidy", sys.executable, {})
            assert directory is not None
            cache.write_result(directory, {"raw": "retained"})
            target = Path(cache.__file__).parent / "gate.py"
            saved = root / "gate.saved"
            shutil.copyfile(target, saved)
            script = (
                "import json,sys; from lintmax_cpp.cache import context_directory,read_result; "
                "path=context_directory(json.loads(sys.argv[1]),'clang-tidy',sys.executable,{}); "
                "assert str(path)==sys.argv[2]; assert read_result(path)=={'raw':'retained'}"
            )
            try:
                target.write_bytes(saved.read_bytes() + b"\nSOURCE_DRIFT_PROBE = True\n")
                result = subprocess.run(
                    [sys.executable, "-c", script, json.dumps(entry), str(directory)],
                    cwd=Path(cache.__file__).parent.parent,
                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                    check=False,
                    capture_output=True,
                    text=True,
                )
                assert result.returncode == 0, result.stdout + result.stderr
            finally:
                shutil.copyfile(saved, target)
