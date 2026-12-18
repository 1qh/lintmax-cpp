from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from lintmax_cpp.dependencies import clang_arguments, scanner_entries
from lintmax_cpp.process import WORK, compiler_run
from lintmax_cpp.toolchain import ensure_latest


class DriverAlignmentTests(unittest.TestCase):
    @staticmethod
    def test_driver_preserves_standard_library() -> None:
        tools = ensure_latest()
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            source = root / "probe.cpp"
            source.write_text(
                "#include <version>\n#define STR_I(x) #x\n#define STR(x) STR_I(x)\n"
                '#pragma message("LIBCPP_VALUE=" STR(_LIBCPP_VERSION))\nint value;\n',
            )
            original = ["/usr/bin/c++", "-fsyntax-only", str(source)]
            entry: dict[str, Any] = {"directory": str(root), "file": str(source), "arguments": original}

            def version(command: list[str]) -> str:
                result = compiler_run(command, root)
                output = result.stdout + result.stderr
                assert result.returncode == 0, output
                match = re.search(r"LIBCPP_VALUE=(\d+)", output)
                assert match is not None, output
                return str(match[1])

            expected = version(original)
            unadapted = version([tools["clang++"], *original[1:]])
            adapted = version(clang_arguments(entry, tools["clang++"], original))
            assert adapted == expected, (expected, unadapted, adapted)
            scan = scanner_entries([entry], tools)[0]
            assert version(scan["arguments"]) == expected
            (root / "compile_commands.json").write_text(json.dumps([entry]))
            source.write_text(source.read_text() + f"static_assert(_LIBCPP_VERSION == {expected});\n")
            result = compiler_run(
                [
                    tools["clang-tidy"],
                    str(source),
                    f"-p={root}",
                    "--checks=-*,clang-diagnostic-*,misc-unused-parameters",
                    "--quiet",
                ],
                root,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            trailing = [original[0], "-I", "explicit", "--", "-source.cpp"]
            assert clang_arguments(entry, tools["clang++"], trailing)[3:] == trailing[1:]
            sys.stdout.write(f"original={expected}; managed={unadapted}; adapted={adapted}; tidy={expected}\n")
            sys.stdout.flush()
