from __future__ import annotations

import ast
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

import lintmax_cpp
from lintmax_cpp.parallel import parallelism
from lintmax_cpp.process import Failure


class ParallelTests(unittest.TestCase):
    def test_combined_native_budget(self) -> None:
        for cpus in (1, 2, 3, 4, 8, 10, 16, 24, 128):
            with (
                self.subTest(cpus=cpus),
                patch("lintmax_cpp.parallel.os.cpu_count", return_value=cpus),
                patch("lintmax_cpp.parallel.psutil.cpu_percent", return_value=0),
            ):
                budget = parallelism()
                assert budget.stages >= 1
                assert budget.stages == 1
                assert budget.contexts >= 1
                assert budget.contexts == max(1, cpus - 1)
                assert budget.stages * budget.contexts <= cpus
                assert budget.scanner >= 1
                assert budget.scanner == max(1, cpus - 1)

    @staticmethod
    def test_busy_cores_reduce_admission() -> None:
        with (
            patch("lintmax_cpp.parallel.os.cpu_count", return_value=10),
            patch("lintmax_cpp.parallel.psutil.cpu_percent", return_value=20),
        ):
            budget = parallelism()
            assert budget.contexts == 7
            assert budget.scanner == 7

    def test_missing_cpu_budget_fails(self) -> None:
        for cpus in (None, 0, -1):
            with (
                self.subTest(cpus=cpus),
                patch("lintmax_cpp.parallel.os.cpu_count", return_value=cpus),
                pytest.raises(Failure, match="native CPU budget"),
            ):
                parallelism()

    @staticmethod
    def test_native_pools_cannot_use_fixed_or_default_counts() -> None:
        package = Path(lintmax_cpp.__file__).parent
        found = 0
        for path in sorted(package.glob("*.py")):
            tree = ast.parse(path.read_text())
            aliases = {
                alias.asname or alias.name
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) and node.module == "concurrent.futures"
                for alias in node.names
                if alias.name == "ThreadPoolExecutor"
            }
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                pool = (isinstance(node.func, ast.Name) and node.func.id in aliases) or (
                    isinstance(node.func, ast.Attribute) and node.func.attr == "ThreadPoolExecutor"
                )
                if not pool:
                    continue
                found += 1
                values = [keyword.value for keyword in node.keywords if keyword.arg == "max_workers"]
                if node.args:
                    values.insert(0, node.args[0])
                assert len(values) == 1, f"{path}:{node.lineno}: explicit shared worker budget required"
                assert not isinstance(values[0], ast.Constant), (
                    f"{path}:{node.lineno}: fixed worker count bypasses shared budget"
                )
        assert found >= 5
