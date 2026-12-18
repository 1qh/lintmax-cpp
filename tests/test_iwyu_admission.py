from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, override
from unittest.mock import patch

import test_cache

from lintmax_cpp import includes
from lintmax_cpp.parallel import ordered_map
from lintmax_cpp.process import WORK
from lintmax_cpp.scope import Scope

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable
    from concurrent.futures import ThreadPoolExecutor

type Job = tuple[int, dict[str, Any]]
type Report = dict[str, list[tuple[str, int, str]]]


class IwyuAdmissionTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(dir=WORK)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.entries: list[dict[str, Any]] = []
        for index in range(3):
            source = self.root / f"unit{index}.cpp"
            source.write_text("int value;\n")
            self.entries.append({"file": str(source), "directory": str(self.root), "arguments": ["c++", str(source)]})
        self.scope = Scope(self.root, {Path(entry["file"]).name: None for entry in self.entries}, None)

    @staticmethod
    def reports(
        _scope: Scope,
        entry: dict[str, Any],
        _executable: str,
        _headers: list[str],
        _baseline: Path,
    ) -> tuple[Report, Report]:
        entry["lintmax-iwyu-judged-dependencies"] = [entry["file"]]
        return {}, {}

    def check(self, applicable: set[int]) -> None:
        submitted = []
        completed: set[int] = set()
        dependencies: dict[int, set[str]] = {}

        def observe[Result](
            action: Callable[[Job], Result],
            jobs: Iterable[Job],
            factory: Callable[[int], ThreadPoolExecutor],
            capacity: Callable[[], int],
        ) -> Generator[Result]:
            selected = list(jobs)
            submitted.append([index for index, _ in selected])
            return ordered_map(action, selected, factory, capacity)

        with (
            patch.object(includes, "context_reports", side_effect=self.reports) as report,
            patch.object(includes, "ordered_map", side_effect=observe),
            patch.object(includes, "parallelism", return_value=SimpleNamespace(contexts=3)) as capacity,
        ):
            findings = includes.includes(
                self.scope,
                self.entries,
                "include-what-you-use",
                fix=False,
                applicable=applicable,
                completed=completed,
                dependencies=dependencies,
                artifacts=self.root / "artifacts",
            )
        assert findings == []
        assert submitted == [sorted(applicable)], "IWYU admitted contexts outside the selected covering set"
        assert completed == applicable
        assert set(dependencies) == applicable
        assert report.call_count == len(applicable)
        assert capacity.call_count == int(bool(applicable))
        for index in range(len(self.entries)):
            artifact = json.loads((self.root / f"artifacts/context-{index}.json").read_text())
            assert artifact["file"] == self.entries[index]["file"]
            assert artifact["applicable"] == (index in applicable)
            assert artifact["completed"] == (index in applicable)
        if applicable:
            assert 2 in completed
            assert dependencies[2] == {self.entries[2]["file"]}

    def test_selected_noncontiguous_contexts_keep_original_indices(self) -> None:
        self.check({0, 2})

    def test_empty_selection_does_not_sample_native_capacity(self) -> None:
        self.check(set())


class IwyuAdmissionMutationTests(unittest.TestCase):
    @staticmethod
    def test_unselected_context_admission_guard() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "includes.py",
                "if applicable is None or job[0] in applicable:",
                "if True:",
                "test_selected_noncontiguous_contexts_keep_original_indices",
                "IWYU admitted contexts outside the selected covering set",
            ),
            pattern="test_iwyu_admission.py",
        )
