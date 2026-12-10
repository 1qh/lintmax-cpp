from __future__ import annotations

import tempfile
from collections import Counter
from pathlib import Path
from typing import Callable

from .engine import Finding, cppcheck, database, diagnostic_entry, failure, format_file, newest_standard, qmllint, suppressions, tidy, upstream_style
from .includes import includes
from .process import Failure
from .scope import CPP, QML, Scope, discover

STAGES = ("upstream-style", "policy", "clang-format", "clang-tidy", "cppcheck", "IWYU", "qmllint", "qmlformat")


def attempt(tool: str, action: Callable[[], list[Finding]]) -> list[Finding]:
    try:
        return action()
    except (Failure, OSError, ValueError, KeyError, TypeError) as error:
        return [failure(tool, error)]


def analyze(scope: Scope, tools: dict[str, str], build: Path, fix: bool) -> list[Finding]:
    findings = attempt("upstream-style", lambda: upstream_style(scope, tools, fix))
    findings.extend(attempt("policy", lambda: suppressions(scope)))
    if fix:
        for name in scope.files(CPP | QML):
            findings.extend(attempt("clang-format" if Path(name).suffix.lower() in CPP else "qmlformat", lambda name=name: format_file(scope, name, tools, True)))
    with tempfile.TemporaryDirectory(prefix="lintmax-cpp-") as folder:
        if scope.files(CPP):
            try:
                entries = database(scope, build)
                compilers = {entry["arguments"][0]: Path(entry["directory"]) for entry in entries}
                standards = {compiler: newest_standard(compiler, directory) for compiler, directory in compilers.items()}
                entries = [diagnostic_entry(entry, standards[entry["arguments"][0]]) for entry in entries]
                findings.extend(attempt("clang-tidy", lambda: tidy(scope, entries, tools, Path(folder), fix)))
                findings.extend(attempt("cppcheck", lambda: cppcheck(scope, entries, tools, Path(folder))))
                findings.extend(attempt("IWYU", lambda: includes(scope, entries, tools["include-what-you-use"], fix)))
            except (Failure, OSError, ValueError, KeyError) as error:
                findings.extend(failure(tool, error) for tool in ("clang-tidy", "cppcheck", "IWYU"))
    if scope.files(QML):
        findings.extend(attempt("qmllint", lambda: qmllint(scope, tools, fix, build)))
    for name in scope.files(CPP | QML):
        findings.extend(attempt("clang-format" if Path(name).suffix.lower() in CPP else "qmlformat", lambda name=name: format_file(scope, name, tools, False)))
    return list(dict.fromkeys(findings))


def gate(root: Path, base: str | None, head: str | None, build: Path, tools: dict[str, str], fix: bool) -> tuple[list[Finding], dict[str, int]]:
    scope = discover(root, base, head)
    failures = []
    if fix:
        failures = [finding for finding in analyze(scope, tools, build, True) if finding.rule == "failure"]
        scope = discover(root, base, head)
    findings = list(dict.fromkeys([*failures, *analyze(scope, tools, build, False)]))
    counts = Counter(finding.tool for finding in findings)
    return findings, {name: counts[name] for name in STAGES}
