from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .engine import QML_COMPILER_EXCEPTIONS, STYLE, TIDY_CONFIG, TIDY_LANGUAGE_EXCEPTIONS, TOOL_LANGUAGE_LIMITS
from .gate import gate
from .process import Failure, WORK, require
from .toolchain import ensure_latest, qml_categories
from .update import self_update


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lintmax-cpp")
    parser.add_argument("command", nargs="?", default="fix", choices=("fix", "check", "version", "rules"))
    parser.add_argument("path", nargs="?", default=".")
    parser.add_argument("--base")
    parser.add_argument("--head")
    parser.add_argument("--build", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--cmake-include", action="store_true")
    args = parser.parse_args(argv)
    if args.cmake_include and args.command != "rules":
        parser.error("--cmake-include requires rules")
    if args.command == "version":
        print(__version__)
        return 0
    root = Path(args.path).resolve()
    try:
        if args.report and not args.report.resolve().is_relative_to(WORK):
            raise Failure(f'report must stay inside {WORK}: {args.report}')
        self_update()
        tools = ensure_latest()
        if args.command == "rules":
            if args.cmake_include:
                print(Path(__file__).with_name("musescore.cmake"))
                return 0
            print(require([tools["clang-tidy"], "--list-checks", f"--config={TIDY_CONFIG}"], root).rstrip())
            print("clang-format: " + STYLE)
            print("cppcheck: --enable=all --inconclusive --check-level=exhaustive --force")
            print("IWYU: all include and declaration suggestions")
            print('native language limits: ' + json.dumps({name: {version: sorted(languages) for version, languages in versions.items()} for name, versions in TOOL_LANGUAGE_LIMITS.items()}, sort_keys=True))
            print('clang-tidy language exceptions: ' + json.dumps({version: {language: sorted(checks) for language, checks in languages.items()} for version, languages in TIDY_LANGUAGE_EXCEPTIONS.items()}, sort_keys=True))
            print("qmllint: " + ", ".join(f"{name}=error" for name in qml_categories(tools["qmllint"], root)))
            print("compiler: -Weverything -Werror; C++98 compatibility exceptions: docs/strictness.md")
            print("qmllint compiler exceptions: " + json.dumps({version: sorted(names) for version, names in QML_COMPILER_EXCEPTIONS.items()}, sort_keys=True))
            print("upstream-style, clang-format, qmlformat, source suppression policy: enabled; upstream style owns layout on its judged files; exceptions: docs/strictness.md")
            return 0
        coverage: dict[str, Any] = {}
        findings, counts = gate(root, args.base, args.head, (args.build or root / "build.release").resolve(), tools, args.command == "fix", coverage)
        if args.report:
            args.report.write_text(json.dumps({"coverage": coverage, "counts": counts, "findings": [finding.__dict__ for finding in findings], "policy": {"clang_tidy": json.loads(TIDY_CONFIG), 'clang_tidy_language_exceptions': {version: {language: sorted(checks) for language, checks in languages.items()} for version, languages in TIDY_LANGUAGE_EXCEPTIONS.items()}, "layout_owner": "upstream-style on its judged files; clang-format and qmlformat elsewhere", 'native_language_limits': {name: {version: sorted(languages) for version, languages in versions.items()} for name, versions in TOOL_LANGUAGE_LIMITS.items()}, "qml_compiler_exceptions": {version: sorted(names) for version, names in QML_COMPILER_EXCEPTIONS.items()}}, "version": __version__}, indent=2) + "\n")
        if findings:
            for finding in findings:
                print(finding.text(), file=sys.stderr)
            return 1
        print("ok")
        return 0
    except (Failure, OSError, ValueError, KeyError, TypeError) as error:
        print(f"lintmax-cpp: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
