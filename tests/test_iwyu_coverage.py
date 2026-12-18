from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from test_engines import installed

from lintmax_cpp.dependencies import compiler_dependencies
from lintmax_cpp.engine import diagnostic_entry
from lintmax_cpp.includes import compiler_args, includes, iwyu_arguments
from lintmax_cpp.process import WORK, compiler_require, compiler_run
from lintmax_cpp.scope import Scope


class IwyuCoverageTests(unittest.TestCase):
    @staticmethod
    def test_iwyu_driver_retains_explicit_paths_and_terminator_operands() -> None:
        entry = {
            "directory": str(WORK),
            "arguments": ["/usr/bin/c++", "-I", "project includes", "-isystem", "system includes", "--", "-o"],
        }
        arguments = iwyu_arguments(entry, "/opt/homebrew/bin/include-what-you-use")
        assert arguments[:2] == ["-ccc-install-dir", "/usr/bin"]
        assert (
            arguments[2:]
            == compiler_args(entry)
            == [
                "-I",
                "project includes",
                "-isystem",
                "system includes",
                "--",
                "-o",
            ]
        )
        assert entry["arguments"][0] == "/usr/bin/c++"
        assert "-ccc-install-dir" not in entry["arguments"]

    @staticmethod
    def test_iwyu_driver_preserves_project_standard_library() -> None:
        tools = installed()
        versions = set()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "probe.cpp"
            source.write_text(
                "#include <version>\n#define STRINGIFY_VALUE(x) #x\n#define STRINGIFY(x) STRINGIFY_VALUE(x)\n"
                '#pragma message("lintmax-libcpp=" STRINGIFY(_LIBCPP_VERSION))\nint main() { return 0; }\n',
            )
            for compiler in ("/usr/bin/c++", tools["clang++"]):
                original = [compiler, "--no-default-config", "-std=c++17", "-c", str(source)]
                entry = {"file": str(source), "directory": temporary, "arguments": original}
                project_macros = compiler_require([compiler, "-E", "-dM", *compiler_args(entry)], root)
                version = re.search(r"^#define _LIBCPP_VERSION (\d+)$", project_macros, re.MULTILINE)
                assert version is not None
                versions.add(version[1])
                arguments = iwyu_arguments(entry, tools["include-what-you-use"])
                result = compiler_run([tools["include-what-you-use"], *arguments], root)
                assert result.returncode == 0, result.stdout + result.stderr
                assert f"lintmax-libcpp={version[1]}" in result.stderr, result.stderr
                expected = compiler_dependencies(entry, [compiler, "-E", "-fdirectives-only", *compiler_args(entry)])
                actual = compiler_dependencies(
                    entry,
                    [tools["include-what-you-use"], "-E", "-fdirectives-only", *arguments],
                )
                expected_headers = {name for name in expected if name.endswith("/c++/v1/version")}
                assert expected_headers
                assert {name for name in actual if name.endswith("/c++/v1/version")} == expected_headers
                assert entry["arguments"] == original
                assert "-ccc-install-dir" not in compiler_args(entry)
            assert len(versions) == 2, "fixture requires distinct project standard libraries"

    @staticmethod
    def test_iwyu_frontend_credits_its_own_conditional_header() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source, header = root / "main.cpp", root / "iwyu.h"
            source.write_text('#if __clang_major__ >= 23\n#include "iwyu.h"\n#endif\nint main() { return 0; }\n')
            header.write_text("int iwyuOnlyValue;\n")
            entry = diagnostic_entry(
                {
                    "file": str(source),
                    "directory": temporary,
                    "arguments": ["/usr/bin/c++", "-std=c++17", "-c", str(source)],
                },
                "c++26",
            )
            entry["lintmax-cache"] = {"identity": "strict", "root": str(root / "cache")}
            original = compiler_dependencies(
                entry,
                ["/usr/bin/c++", "-E", "-fdirectives-only", "-std=c++17", str(source)],
            )
            assert str(source) in original
            assert str(header) not in original
            dependencies: dict[int, set[str]] = {}
            findings = includes(
                Scope(root, {"main.cpp": None, "iwyu.h": None}, None),
                [entry],
                tools["include-what-you-use"],
                fix=False,
                dependencies=dependencies,
            )
            assert not any(finding.rule == "failure" for finding in findings), str(findings)
            assert str(source) in dependencies[0]
            assert str(header) in dependencies[0], "IWYU frontend header absent from actual input inventory"

    @staticmethod
    def test_original_standard_does_not_credit_strict_only_header() -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source, header = root / "main.cpp", root / "new.h"
            source.write_text('#if __cplusplus >= 202002L\n#include "new.h"\n#endif\nint main() { return 0; }\n')
            header.write_text("int strictOnlyValue;\n")
            entry = diagnostic_entry(
                {
                    "file": str(source),
                    "directory": temporary,
                    "arguments": [tools["clang++"], "-std=c++17", "-c", str(source)],
                },
                "c++26",
            )
            entry["lintmax-cache"] = {"identity": "strict", "root": str(root / "cache")}
            expected = set(
                compiler_dependencies(
                    entry,
                    [
                        tools["include-what-you-use"],
                        "-E",
                        "-fdirectives-only",
                        "-ccc-install-dir",
                        str(Path(tools["clang++"]).resolve().parent),
                        "--no-default-config",
                        "-std=c++17",
                        str(source),
                    ],
                ),
            )
            assert str(source) in expected
            assert str(header) not in expected
            completed: set[int] = set()
            dependencies: dict[int, set[str]] = {}
            findings = includes(
                Scope(root, {"main.cpp": None, "new.h": None}, None),
                [entry],
                tools["include-what-you-use"],
                fix=False,
                completed=completed,
                dependencies=dependencies,
            )
            assert not any(finding.rule == "failure" for finding in findings), str(findings)
            assert completed == {0}
            assert dependencies == {0: expected}, str(dependencies)
            assert str(header) not in dependencies[0]
            entry.pop("lintmax-cache")
            completed.clear()
            dependencies.clear()
            findings = includes(
                Scope(root, {"main.cpp": None, "new.h": None}, None),
                [entry],
                tools["include-what-you-use"],
                fix=False,
                completed=completed,
                dependencies=dependencies,
            )
            assert not any(finding.rule == "failure" for finding in findings), str(findings)
            assert completed == {0}
            assert dependencies == {0: expected}, "uncached IWYU omitted its dependency inventory"
