from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

import test_cache

from lintmax_cpp.context_cover import greedy_cover
from lintmax_cpp.process import WORK


class ContextSelectionTests(unittest.TestCase):
    @staticmethod
    def test_source_alias_keeps_its_own_context() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            (root / "nested").mkdir()
            source = str(root / "unit.cpp")
            obligations = [{(source, "same")}] * 2
            entries = [{"file": source}, {"file": str(root / "unity.cpp")}]
            assert greedy_cover(entries, obligations, {source}, [2, 1]) == {0}
            entries[0]["file"] = str(root / "nested/../unit.cpp")
            assert greedy_cover(entries, obligations, {source}, [2, 1]) == {0}

    @staticmethod
    def test_header_association_resolves_source_alias() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            (root / "nested").mkdir()
            header = str(root / "header.h")
            entries = [{"file": str(root / "other.cpp")}, {"file": str(root / "nested/../header.cpp")}]
            assert greedy_cover(entries, [{(header, "same")}] * 2, set(), [1, 10]) == {1}
            header = str(root / "nested/../header.h")
            assert greedy_cover(entries, [{(header, "same")}] * 2, set(), [1, 10]) == {1}

    @staticmethod
    def test_internal_gate_metadata_cannot_change_selection() -> None:
        entries: list[dict[str, Any]] = [
            {"file": "header.cpp", "output": "a.o", "lintmax-cache": {"identity": "a"}},
            {"file": "header.cpp", "output": "b.o", "lintmax-cache": {"identity": "b"}},
        ]
        obligations = [{("header.h", "same")}] * 2
        assert greedy_cover(entries, obligations, set(), [1, 1]) == {0}
        for key in ("lintmax-cache", "lintmax-iwyu-dependency-scan"):
            entries[0][key] = {"identity": "z"}
            assert greedy_cover(entries, obligations, set(), [1, 1]) == {0}


class ContextSelectionMutationTests(unittest.TestCase):
    @staticmethod
    def test_selection_controls() -> None:
        cases = (
            (
                "context_cover.py",
                'paths = [Path(entry["file"]).resolve() for entry in entries]',
                'paths = [Path(entry["file"]) for entry in entries]',
                "test_source_alias_keeps_its_own_context",
                "AssertionError",
            ),
            (
                "context_cover.py",
                'name: Path(name).resolve().with_suffix("")',
                'name: Path(name).with_suffix("")',
                "test_header_association_resolves_source_alias",
                "AssertionError",
            ),
            (
                "context_cover.py",
                'if not key.startswith("lintmax-")',
                "if True",
                "test_internal_gate_metadata_cannot_change_selection",
                "AssertionError",
            ),
        )
        for case in cases:
            test_cache.CacheMutationTests.assert_cache_mutation(case, pattern="test_context_selection.py")
