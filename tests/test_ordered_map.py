from __future__ import annotations

import json
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest
import test_cache

from lintmax_cpp.parallel import ordered_map
from lintmax_cpp.process import Failure

if TYPE_CHECKING:
    from collections.abc import Generator


class OrderedMapTests(unittest.TestCase):
    @staticmethod
    def test_budget_grows_shrinks_and_preserves_order() -> None:
        capacities = iter((1, 5, 5, 2))
        opened = []
        barrier = threading.Barrier(5, timeout=10)
        lock = threading.Lock()
        activity = {"active": 0, "maximum": 0}

        def factory(width: int) -> ThreadPoolExecutor:
            opened.append(width)
            return ThreadPoolExecutor(max_workers=width)

        def action(value: int) -> str:
            with lock:
                activity["active"] += 1
                activity["maximum"] = max(activity["maximum"], activity["active"])
            try:
                if 0 < value < 11:
                    barrier.wait()
                return str(value)
            except threading.BrokenBarrierError as error:
                msg = "worker budget froze below current idle capacity"
                raise AssertionError(msg) from error
            finally:
                with lock:
                    activity["active"] -= 1

        result = list(ordered_map(action, range(13), factory, lambda: next(capacities)))
        assert result == [str(value) for value in range(13)]
        assert activity["maximum"] == 5
        assert opened == [1, 5, 2], "unchanged idle budget recreated the native pool"
        sys.stdout.write(
            json.dumps({
                "contexts": 13,
                "budgets": [1, 5, 5, 2],
                "opened": opened,
                "observed_concurrency": activity["maximum"],
            })
            + "\n",
        )
        sys.stdout.flush()

    @staticmethod
    def test_empty_work_never_samples_or_opens_pool() -> None:
        def factory(width: int) -> ThreadPoolExecutor:
            msg = f"empty work opened a {width}-worker pool"
            raise AssertionError(msg)

        def capacity() -> int:
            msg = "empty work sampled idle capacity"
            raise AssertionError(msg)

        assert list(ordered_map(str, [], factory, capacity)) == []

    @staticmethod
    def test_results_stream_before_next_wave_is_read() -> None:
        produced = []

        def items() -> Generator[int]:
            for value in range(100):
                produced.append(value)
                yield value

        mapped = ordered_map(str, items(), lambda width: ThreadPoolExecutor(max_workers=width), lambda: 2)
        try:
            assert next(mapped) == "0"
            assert produced == [0, 1], "native mapping queued the entire cohort"
        finally:
            mapped.close()

    @staticmethod
    def test_invalid_capacity_fails_before_pool_creation() -> None:
        def factory(width: int) -> ThreadPoolExecutor:
            msg = f"invalid capacity opened a {width}-worker pool"
            raise AssertionError(msg)

        with pytest.raises(Failure, match="worker capacity must be positive"):
            list(ordered_map(str, [1], factory, lambda: 0))


class OrderedMapMutationTests(unittest.TestCase):
    @staticmethod
    def test_adaptive_worker_controls() -> None:
        cases = (
            (
                "parallel.py",
                "width = capacity()",
                "width = admitted or capacity()",
                "test_budget_grows_shrinks_and_preserves_order",
                "worker budget froze below current idle capacity",
            ),
            (
                "parallel.py",
                "width = capacity()",
                "width = max(admitted, capacity())",
                "test_budget_grows_shrinks_and_preserves_order",
                "AssertionError",
            ),
            (
                "parallel.py",
                "if workers is None or width != admitted:",
                "if workers is None or width != admitted or admitted:",
                "test_budget_grows_shrinks_and_preserves_order",
                "unchanged idle budget recreated the native pool",
            ),
            (
                "parallel.py",
                "batch = [*pending, *islice(iterator, width - 1)]",
                "batch = [*pending, *iterator]",
                "test_results_stream_before_next_wave_is_read",
                "native mapping queued the entire cohort",
            ),
        )
        for case in cases:
            test_cache.CacheMutationTests.assert_cache_mutation(case, pattern="test_ordered_map.py")
