from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import __version__
from .engine import QML_COMPILER_EXCEPTIONS, STYLE, TIDY_CONFIG, TIDY_LANGUAGE_EXCEPTIONS, TOOL_LANGUAGE_LIMITS
from .gate import gate
from .process import WORK, Failure, require
from .toolchain import ensure_latest, qml_categories
from .update import self_update

if TYPE_CHECKING:
    from .engine import Finding


def _policy() -> dict[str, Any]:
    return {
        "clang_tidy": json.loads(TIDY_CONFIG),
        "clang_tidy_language_exceptions": {
            version: {language: sorted(checks) for language, checks in languages.items()}
            for version, languages in TIDY_LANGUAGE_EXCEPTIONS.items()
        },
        "layout_owner": "upstream-style on its judged files; clang-format and qmlformat elsewhere",
        "native_language_limits": {
            name: {version: sorted(languages) for version, languages in versions.items()}
            for name, versions in TOOL_LANGUAGE_LIMITS.items()
        },
        "qml_compiler_exceptions": {version: sorted(names) for version, names in QML_COMPILER_EXCEPTIONS.items()},
    }


def _rules(args: argparse.Namespace, tools: dict[str, str]) -> None:
    if args.cmake_include:
        sys.stdout.write(str(Path(__file__).with_name("musescore.cmake")) + "\n")
        return
    policy = _policy()
    lines = [
        require([tools["clang-tidy"], "--list-checks", f"--config={TIDY_CONFIG}"], Path(args.path).resolve()).rstrip(),
        "clang-format: " + STYLE,
        "cppcheck: --enable=all --inconclusive --check-level=exhaustive --force",
        "IWYU: all include and declaration suggestions",
        "native language limits: " + json.dumps(policy["native_language_limits"], sort_keys=True),
        "clang-tidy language exceptions: " + json.dumps(policy["clang_tidy_language_exceptions"], sort_keys=True),
        "qmllint: " + ", ".join(f"{name}=error" for name in qml_categories(tools["qmllint"], Path(args.path).resolve())),
        "compiler: -Weverything -Werror; C++98 compatibility exceptions: docs/strictness.md",
        "qmllint compiler exceptions: " + json.dumps(policy["qml_compiler_exceptions"], sort_keys=True),
        (
            "upstream-style, clang-format, qmlformat, source suppression policy: enabled; "
            "upstream style owns layout on its judged files; exceptions: docs/strictness.md"
        ),
    ]
    sys.stdout.write("\n".join(lines) + "\n")


def _execute(args: argparse.Namespace) -> int:
    if args.report and not args.report.resolve().is_relative_to(WORK):
        msg = f"report must stay inside {WORK}: {args.report}"
        raise Failure(msg)
    self_update()
    tools = ensure_latest()
    if args.command == "rules":
        _rules(args, tools)
        return 0
    root = Path(args.path).resolve()
    coverage: dict[str, Any] = {}

    def report(findings: list[Finding], counts: dict[str, int | None]) -> None:
        if not args.report:
            return
        args.report.write_text(
            json.dumps(
                {
                    "coverage": coverage,
                    "counts": counts,
                    "findings": [finding.__dict__ for finding in findings],
                    "policy": _policy(),
                    "version": __version__,
                },
                indent=2,
            )
            + "\n",
        )

    findings, _ = gate(
        root,
        args.base,
        args.head,
        (args.build or root / "build.release").resolve(),
        tools,
        fix=args.command == "fix",
        coverage=coverage,
        report=report,
    )
    if findings:
        for finding in findings:
            sys.stderr.write(finding.text() + "\n")
        return 1
    sys.stdout.write("ok\n")
    return 0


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
        sys.stdout.write(__version__ + "\n")
        return 0
    try:
        return _execute(args)
    except (Failure, OSError, ValueError, KeyError, TypeError) as error:
        sys.stderr.write(f"lintmax-cpp: {error}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
