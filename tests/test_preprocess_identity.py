from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import test_cache
from test_engines import installed

from lintmax_cpp.preprocess import PreprocessPolicy, cached_source, canonical_path, cppcheck_source
from lintmax_cpp.process import WORK


class PreprocessIdentityTests(unittest.TestCase):
    @staticmethod
    def test_original_inputs_ignore_strict_parent_and_track_own_header() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source, header = root / "probe.cpp", root / "own.hpp"
            source.write_text('#include "own.hpp"\nint main() { return ownValue; }\n')
            header.write_text("int ownValue = 0;\n")
            entry = {
                "file": str(source),
                "directory": temporary,
                "arguments": [tools["clang++"], "-c", str(source)],
                "lintmax-cache": {"root": str(root / "cache"), "identity": "strict-first"},
            }
            policy = PreprocessPolicy(frozenset(), frozenset({str(source), str(header)}))
            first = cached_source(root, entry, root / "first", canonical_path, policy)
            entry["lintmax-cache"]["identity"] = "strict-only-header-changed"
            second = cached_source(root, entry, root / "second", canonical_path, policy)
            assert first["file"] == second["file"], "strict-only inputs invalidated compiler preprocessing"
            assert json.loads((root / "second/cache.json").read_text())["hit"]
            header.write_text("int ownValue = 1;\n")
            third = cached_source(root, entry, root / "third", canonical_path, policy)
            assert third["file"] != first["file"], "own header edit reused stale preprocessing"
            assert not json.loads((root / "third/cache.json").read_text())["hit"]

    @staticmethod
    def test_changed_vendor_header_rebuilds_retained_source() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            vendor = root / "vendor"
            header = vendor / "gtest/gtest.h"
            header.parent.mkdir(parents=True)
            header.write_text("int vendorValue = 0;\n")
            source = root / "probe.cpp"
            source.write_text("#include <gtest/gtest.h>\nint main() { return vendorValue; }\n")
            entry = {
                "file": str(source),
                "directory": temporary,
                "arguments": [tools["clang++"], "-I", str(vendor), "-c", str(source)],
                "lintmax-cache": {"root": str(root / "cache"), "identity": "same-bytes"},
            }
            first = cached_source(
                root,
                entry,
                root / "first",
                canonical_path,
                PreprocessPolicy(frozenset(), frozenset({str(source)})),
            )
            second = cached_source(
                root,
                entry,
                root / "second",
                canonical_path,
                PreprocessPolicy(frozenset(), frozenset({str(source), str(header)})),
            )
            assert first["file"] != second["file"], "changed vendor retention replayed modeled source"
            assert "int vendorValue" not in Path(first["file"]).read_text(encoding="utf-8")
            assert "int vendorValue" in Path(second["file"]).read_text(encoding="utf-8")
            assert not json.loads((root / "second/cache.json").read_text())["hit"]

    @staticmethod
    def test_internal_metadata_keeps_native_identity() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "probe.cpp"
            source.write_text("int value;\n")
            entry = {
                "file": str(source),
                "directory": temporary,
                "arguments": [tools["clang++"], "-c", str(source)],
                "lintmax-cache": {},
            }
            policy = PreprocessPolicy(frozenset(), frozenset({str(source)}))
            first = cppcheck_source(root, entry, root / "first", policy=policy)
            for field in ("lintmax-iwyu-dependency-scan", "lintmax-planted-internal-field"):
                entry[field] = {"report": "coverage metadata"}
                second = cppcheck_source(root, entry, root / "second", policy=policy)
                assert Path(first["file"]).name == Path(second["file"]).name
                assert Path(first["file"]).read_bytes() == Path(second["file"]).read_bytes()


class PreprocessIdentityMutationTests(unittest.TestCase):
    @staticmethod
    def test_metadata_native_key_guard() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "preprocess.py",
                'if not key.startswith("lintmax-")',
                'if key != "lintmax-cache"',
                "test_internal_metadata_keeps_native_identity",
                "AssertionError",
            ),
            pattern="test_preprocess_identity.py",
        )
