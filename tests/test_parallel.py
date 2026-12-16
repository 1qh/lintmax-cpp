from __future__ import annotations

import ast
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

import lintmax_cpp
from lintmax_cpp.parallel import parallelism
from lintmax_cpp.process import Failure


def rounded_ratio(node: ast.AST) -> bool:
    if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Sub):
        return False
    return (
        isinstance(node.left, ast.Constant)
        and node.left.value == 1
        and isinstance(node.right, ast.BinOp)
        and isinstance(node.right.op, ast.Div)
    )


def floor_call(node: ast.Call) -> bool:
    if isinstance(node.func, ast.Attribute):
        return node.func.attr == "floor"
    return isinstance(node.func, ast.Name) and node.func.id == "floor"


class ParallelTests(unittest.TestCase):
    @staticmethod
    def test_native_capacity_rejects_rounded_products() -> None:
        package = Path(lintmax_cpp.__file__).parent
        found = 0
        for path in sorted(package.rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if not isinstance(node, ast.Call) or not floor_call(node) or not node.args:
                    continue
                found += 1
                product = node.args[0]
                if not isinstance(product, ast.BinOp) or not isinstance(product.op, ast.Mult):
                    continue
                assert not any(rounded_ratio(value) for value in (product.left, product.right)), (
                    f"{path}:{node.lineno}: rounded ratio loses whole idle cores"
                )
        assert found >= 1

    @staticmethod
    def test_idle_capacity_preserves_whole_core_boundaries() -> None:
        with (
            patch("lintmax_cpp.parallel.os.cpu_count", return_value=20),
            patch("lintmax_cpp.parallel.psutil.cpu_percent", return_value=80),
        ):
            budget = parallelism()
        assert budget.contexts == 3
        assert budget.scanner == 3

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
