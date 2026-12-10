from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .engine import TIDY_CONFIG
from .gate import gate
from .process import Failure, require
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
    args = parser.parse_args(argv)
    if args.command == "version":
        print(__version__)
        return 0
    root = Path(args.path).resolve()
    try:
        self_update()
        tools = ensure_latest()
        if args.command == "rules":
            print(require([tools["clang-tidy"], "--list-checks", f"--config={TIDY_CONFIG}"], root).rstrip())
            print("cppcheck: --enable=all --inconclusive --check-level=exhaustive --force")
            print("IWYU: all include and declaration suggestions")
            print("qmllint: " + ", ".join(f"{name}=error" for name in qml_categories(tools["qmllint"], root)))
            print("compiler: -Weverything -Werror; C++98 compatibility exceptions: docs/strictness.md")
            print("upstream-style, clang-format, qmlformat, source suppression policy: enabled; codebase policy exclusions: docs/strictness.md")
            return 0
        findings, counts = gate(root, args.base, args.head, (args.build or root / "build.release").resolve(), tools, args.command == "fix")
        if args.report:
            args.report.write_text(json.dumps({"counts": counts, "findings": [finding.__dict__ for finding in findings], "policy": {"clang_tidy": json.loads(TIDY_CONFIG)}, "version": __version__}, indent=2) + "\n")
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
