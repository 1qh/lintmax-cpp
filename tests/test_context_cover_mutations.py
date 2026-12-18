from __future__ import annotations

import unittest

import test_cache


class ContextCoverMutationTests(unittest.TestCase):
    @staticmethod
    def test_tool_context_totals_exclude_unsupported_languages() -> None:
        test_cache.CacheMutationTests.assert_cache_mutation(
            (
                "gate.py",
                '"before": self.context_totals[name]',
                '"before": len(self.entries)',
                "test_native_language_applicability_and_dispatch_exception",
                "AssertionError",
            ),
            pattern="test_engines.py",
        )

    @staticmethod
    def test_cover_mutations_use_private_package() -> None:
        cases = (
            (
                "context_cover.py",
                "for line in source:",
                "for line in list(source):",
                "test_trace_stream_yields_before_reading_remaining_records",
                "AssertionError",
            ),
            (
                "context_cover.py",
                'elif callback != "MacroExpands" or line.startswith("  Range:"):',
                "elif True:",
                "test_empty_macro_argument_metadata_is_ignored",
                "invalid preprocessing trace record",
            ),
            (
                "context_cover.py",
                "json.dumps((expanded_signatures[name][0], traced[name][0])).encode()",
                "json.dumps(expanded_signatures[name][0]).encode()",
                "test_active_directive_configurations_remain_distinct",
                "AssertionError",
            ),
            (
                "context_cover.py",
                'if location == "(nonfile)" and self.cursor.macro_anchor is not None:',
                "if False:",
                "test_trace_uses_outermost_macro_expansion",
                "unattributable preprocessing pragma",
            ),
            (
                "context_cover.py",
                "if not contained:",
                "if True:",
                "test_trace_uses_outermost_macro_expansion",
                "AssertionError",
            ),
            (
                "context_cover.py",
                'stems[name] == paths[index].with_suffix("")',
                "stems[name].name == paths[index].stem",
                "test_association_requires_same_directory",
                "AssertionError",
            ),
            (
                "cache.py",
                "adapter_fragments(tree, selected_names)",
                'adapter_fragments(tree, None if module == "context_cover" else selected_names)',
                "test_cover_cache_ignores_selection_and_report_edits",
                "AssertionError",
            ),
            (
                "context_cover.py",
                "@lru_cache(maxsize=MARKER_PATH_LIMIT)\ndef canonical",
                "@lru_cache(maxsize=0)\ndef canonical",
                "test_marker_paths_share_resolution_and_preserve_identity",
                "AssertionError",
            ),
            (
                "context_cover.py",
                'options.get("original_diagnostics") is True and "lintmax-cache" in entry',
                "False",
                "test_original_standard_header_invalidates_cover_cache",
                "AssertionError",
            ),
            (
                "cache.py",
                '"cover":',
                '"cover-disabled":',
                "test_preprocessor_bytes_are_preserved",
                "KeyError: 'cover'",
            ),
            (
                "context_cover.py",
                'errors="surrogateescape"',
                'errors="strict"',
                "test_preprocessor_bytes_are_preserved",
                "UnicodeDecodeError",
            ),
            (
                "context_cover.py",
                "if not valid:",
                "if False:",
                "test_invalid_cached_cover_fails",
                "DID NOT RAISE FailureError",
            ),
            (
                "context_cover.py",
                "remaining.difference_update(obligations[chosen])\n    return selected",
                "remaining.difference_update(obligations[chosen])\n    return set(range(len(entries)))",
                "test_identical_includers_keep_one",
                "AssertionError",
            ),
            (
                "context_cover.py",
                "name: (hashlib.sha256(json.dumps(records[name], sort_keys=True).encode()).hexdigest(), active[name])",
                'name: ("same", active[name])',
                "test_real_includers_and_selected_analyzer",
                "AssertionError",
            ),
        )
        for case in cases:
            test_cache.CacheMutationTests.assert_cache_mutation(case, pattern="test_context_cover.py")
