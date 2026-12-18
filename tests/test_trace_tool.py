from __future__ import annotations

import ast
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest
from test_engines import installed

from lintmax_cpp import trace_tool
from lintmax_cpp.cache import write_result
from lintmax_cpp.context_cover import trace_configurations, trace_data
from lintmax_cpp.process import WORK, Failure, compiler_run, require
from lintmax_cpp.process import run as plain_run

FIXTURE_VERSION = "1.2.3"
AMBIENT_BOOTSTRAP = "ambient bootstrap include escaped"


class TraceRecipeTests(unittest.TestCase):
    @staticmethod
    def test_changed_vendor_action_contract_fails() -> None:
        original = "\n".join(before for before, _ in trace_tool.ACTION_PATCHES)
        patched = trace_tool.patched_action(original)
        assert "PreprocessOnlyAction" in patched
        assert all(before not in patched for before, _ in trace_tool.ACTION_PATCHES)
        with pytest.raises(Failure, match="preprocessing recipe changed"):
            trace_tool.patched_action(original.replace("ASTFrontendAction", "UnknownAction"))
        assert trace_tool.patched_action(original) == patched

    @staticmethod
    def test_build_recipe_changes_key_but_reporting_does_not() -> None:
        original = Path.read_text
        module = Path(trace_tool.__file__).resolve()
        baseline = trace_tool.trace_identity({}, {}, "action")

        def mutate(symbol: str) -> str:
            tree = ast.parse(original(module, encoding="utf-8"))
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and node.name == symbol:
                    node.body.append(ast.Expr(value=ast.Constant(value="planted compiler recipe flag")))
            return ast.unparse(tree)

        for symbol, changed in (("build_trace", True), ("preprocessing_trace", False)):
            source = mutate(symbol)

            def edited(
                path: Path,
                encoding: str | None = None,
                errors: str | None = None,
                *,
                snapshot: str = source,
            ) -> str:
                return snapshot if path.resolve() == module else original(path, encoding=encoding, errors=errors)

            with patch.object(Path, "read_text", edited):
                actual = trace_tool.trace_identity({}, {}, "action")
            assert (actual != baseline) == changed, symbol
        assert trace_tool.trace_identity({}, {}, "action") == baseline

    @staticmethod
    def test_cached_source_checksum_requires_copy_restoration() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            directory = root / "sources" / FIXTURE_VERSION
            directory.mkdir(parents=True)
            for name in trace_tool.SOURCE_FILES:
                (directory / name).write_text(name + "\n", encoding="utf-8")
            saved = {"version": FIXTURE_VERSION, "commit": "a" * 40, "sources": trace_tool.source_inventory(directory)}
            write_result(directory, saved)
            assert trace_tool.trace_sources(root, FIXTURE_VERSION) == (directory, saved)
            header = directory / "PPCallbacksTracker.h"
            backup = root / "header.saved"
            shutil.copyfile(header, backup)
            header.write_text("planted source change\n", encoding="utf-8")
            with pytest.raises(Failure, match="source checksum or version mismatch"):
                trace_tool.trace_sources(root, FIXTURE_VERSION)
            shutil.copyfile(backup, header)
            assert trace_tool.trace_sources(root, FIXTURE_VERSION) == (directory, saved)

    @staticmethod
    def test_missing_managed_child_and_mismatched_versions_fail() -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            compiler = root / "clang++"
            compiler.write_text("fixture\n", encoding="utf-8")
            tools = {"clang++": str(compiler), "clangd": str(root / "clangd"), "pp-trace": str(root / "pp-trace")}
            with pytest.raises(Failure, match="missing managed LLVM child tool"):
                trace_tool.trace_toolchain(tools)
            (root / "llvm-config").write_text("fixture\n", encoding="utf-8")
            with (
                patch.object(trace_tool, "tool_version", side_effect=[FIXTURE_VERSION, "9.9.9"]),
                patch.object(trace_tool, "require", return_value=FIXTURE_VERSION),
                pytest.raises(Failure, match="version mismatch"),
            ):
                trace_tool.trace_toolchain(tools)


class NativeTraceTests(unittest.TestCase):
    @staticmethod
    def test_direct_bootstrap_ignores_ambient_compiler_include_paths() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            toolchain = trace_tool.trace_toolchain(tools)
            sources, _ = trace_tool.trace_sources(WORK / "cache/tools/pp-trace", toolchain["version"])
            rogue = root / "rogue"
            rogue.mkdir()
            (rogue / "vector").write_text(f"#error {AMBIENT_BOOTSTRAP}\n", encoding="utf-8")
            directory = root / "build"
            directory.mkdir()
            with patch.dict(os.environ, {"CPATH": str(rogue)}):
                control = plain_run(
                    [
                        tools["clang++"],
                        "--no-default-config",
                        "-fsyntax-only",
                        "-x",
                        "c++",
                        "-",
                    ],
                    root,
                    data="#include <vector>\n",
                )
                assert control.returncode != 0
                assert AMBIENT_BOOTSTRAP in control.stderr
                try:
                    trace_tool.build_trace(tools, toolchain, sources, directory)
                except Failure as error:
                    artifact = re.search(r"log: ([^\n]+)", str(error))
                    if artifact is not None:
                        details = Path(artifact[1]).read_text(encoding="utf-8")
                        if AMBIENT_BOOTSTRAP in details:
                            raise AssertionError(AMBIENT_BOOTSTRAP) from error
                    raise
            assert trace_tool.tool_version("pp-trace", str(directory / "pp-trace")) == toolchain["version"]

    @staticmethod
    def test_default_builtin_headers_and_explicit_resource_override() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "probe.cpp"
            source.write_text("#include <stddef.h>\nint value;\n", encoding="utf-8")
            binary = trace_tool.preprocessing_trace(tools, root / "tool")
            managed = Path(require([tools["clang++"], "-print-resource-dir"], root).strip())
            output = root / "default.yaml"
            arguments = ["--callbacks=InclusionDirective", f"--output={output}", str(source), "--", "--no-default-config"]
            default = compiler_run([binary, *arguments], root)
            assert default.returncode == 0, default.stderr
            assert str(managed / "include/stddef.h") in output.read_text(encoding="utf-8")
            override = root / "resource"
            (override / "include").mkdir(parents=True)
            (override / "include/stddef.h").write_text("typedef unsigned long size_t;\n", encoding="utf-8")
            explicit = compiler_run([binary, *arguments, "-resource-dir", str(override)], root)
            assert explicit.returncode == 0, explicit.stderr
            assert str(override / "include/stddef.h") in output.read_text(encoding="utf-8")

    @staticmethod
    def test_macro_pragmas_use_native_outermost_expansion_locations() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            header, source = root / "macro.h", root / "macro.cpp"
            header.write_text(
                '#define INNER _Pragma("once")\n#define OUTER INNER\n#if MODE\nOUTER\n#endif\n'
                '#define NOTE _Pragma("message(\\"macro note\\")")\nNOTE\n'
                '#define DIAGNOSTIC _Pragma("GCC diagnostic push")\nDIAGNOSTIC\n',
                encoding="utf-8",
            )
            source.write_text(
                '#include "macro.h"\n#define OUTER_SOURCE _Pragma("GCC diagnostic pop")\nOUTER_SOURCE\n',
                encoding="utf-8",
            )
            binary = trace_tool.preprocessing_trace(tools, root / "tool")
            signatures = []
            for mode in (0, 1):
                output = root / f"{mode}.yaml"
                result = compiler_run(
                    [
                        binary,
                        "--callbacks=*,-Macro*",
                        f"--output={output}",
                        str(source),
                        "--",
                        f"-DMODE={mode}",
                    ],
                    root,
                )
                assert result.returncode == 0, result.stderr
                records = list(trace_data(output))
                assert not any(record["Callback"] == "MacroExpands" for record in records)
                pragmas = [record for record in records if record["Callback"].startswith("Pragma")]
                assert pragmas
                assert all(record.get("Loc") != "(nonfile)" for record in pragmas)
                locations = {record.get("Loc") for record in pragmas}
                assert str(header) + ":7:1" in locations
                assert str(header) + ":9:1" in locations
                assert str(source) + ":3:1" in locations
                assert (str(header) + ":4:1" in locations) == bool(mode)
                signatures.append(trace_configurations(records, root, {str(header), str(source)}, str(source)))
            assert signatures[0][str(header)] != signatures[1][str(header)]

    @staticmethod
    def test_semantic_errors_keep_callbacks_but_missing_include_fails() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "probe.cpp"
            source.write_text(
                "".join(f"int broken{index} = ;\n" for index in range(40)) + '#if 1\n#include "late.h"\n#endif\n',
                encoding="utf-8",
            )
            (root / "late.h").write_text("int lateValue;\n", encoding="utf-8")
            binary = trace_tool.preprocessing_trace(tools, root / "first")
            arguments = [
                "--callbacks=If,Endif,InclusionDirective",
                f"--output={root / 'trace.yaml'}",
                str(source),
                "--",
                "--no-default-config",
                "-ccc-install-dir",
                "/usr/bin",
                "-std=c++17",
            ]
            old = compiler_run([tools["pp-trace"], *arguments], root)
            assert old.returncode != 0
            result = compiler_run([binary, *arguments], root)
            assert result.returncode == 0, result.stderr
            output = (root / "trace.yaml").read_text(encoding="utf-8")
            assert "late.h" in output
            assert "InclusionDirective" in output
            saved = root / "probe.saved"
            shutil.copyfile(source, saved)
            source.write_text('#include "missing.h"\n', encoding="utf-8")
            missing = compiler_run([binary, *arguments], root)
            assert missing.returncode != 0
            assert "missing.h" in missing.stderr
            shutil.copyfile(saved, source)
            assert compiler_run([binary, *arguments], root).returncode == 0
            assert trace_tool.preprocessing_trace(tools, root / "second") == binary

    @staticmethod
    def test_binary_and_generated_source_checksums_require_copy_restoration() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            binary = Path(trace_tool.preprocessing_trace(tools, root / "original"))
            cache = root / "isolated/cache/tools/pp-trace"
            version = trace_tool.tool_version("pp-trace", tools["pp-trace"])
            shutil.copytree(binary.parent.parent / "sources" / version, cache / "sources" / version)
            cloned = cache / binary.parent.name
            shutil.copytree(binary.parent, cloned)
            with patch.object(trace_tool, "WORK", root / "isolated"):
                duplicate = trace_tool.preprocessing_trace(tools, root / "isolated/analysis")
                assert Path(duplicate) == cloned / "pp-trace"
                saved = root / "binary.saved"
                shutil.copyfile(duplicate, saved)
                Path(duplicate).write_bytes(Path(duplicate).read_bytes() + b"planted checksum defect")
                with pytest.raises(Failure, match="binary missing or checksum mismatch"):
                    trace_tool.preprocessing_trace(tools, root / "isolated/analysis")
                shutil.copyfile(saved, duplicate)
                assert trace_tool.preprocessing_trace(tools, root / "isolated/analysis") == duplicate
                source = cloned / "PPTrace.cpp"
                shutil.copyfile(source, root / "source.saved")
                source.write_text("planted generated source change\n", encoding="utf-8")
                with pytest.raises(Failure, match="generated source checksum mismatch"):
                    trace_tool.preprocessing_trace(tools, root / "isolated/analysis")
                shutil.copyfile(root / "source.saved", source)
                assert trace_tool.preprocessing_trace(tools, root / "isolated/analysis") == duplicate
