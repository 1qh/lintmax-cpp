from __future__ import annotations

import json
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, Unpack

from .cache import cache_root, context_identity, executable_digest, input_digest
from .dependencies import affected
from .engine import (
    TOOL_LANGUAGE_DOCS,
    Finding,
    applicable_contexts,
    cppcheck,
    database,
    diagnostic_entry,
    failure,
    format_file,
    newest_standard,
    qmllint,
    suppressions,
    tidy,
    upstream_style,
)
from .includes import includes
from .parallel import parallelism
from .process import WORK, Failure
from .qt import generated_mapping
from .scope import CPP, QML, Scope, discover, source_state

if TYPE_CHECKING:
    from collections.abc import Callable

STAGES = ("upstream-style", "policy", "clang-format", "clang-tidy", "cppcheck", "IWYU", "qmllint", "qmlformat")
STAGE_LANGUAGES = {
    "IWYU": CPP,
    "clang-format": CPP,
    "clang-tidy": CPP,
    "cppcheck": CPP,
    "policy": CPP | QML,
    "qmlformat": QML,
    "qmllint": QML,
    "upstream-style": CPP,
}
NATIVE_STAGES = ("clang-tidy", "cppcheck", "IWYU")


class GateOptions(TypedDict):
    fix: bool
    coverage: NotRequired[dict[str, Any] | None]


def attempt(tool: str, action: Callable[[], list[Finding]]) -> list[Finding]:
    try:
        return action()
    except (Failure, OSError, ValueError, KeyError, TypeError) as error:
        return [failure(tool, error)]


@dataclass
class Analysis:
    scope: Scope
    tools: dict[str, str]
    build: Path
    fix: bool
    coverage: dict[str, Any] | None
    artifacts: Path = field(default_factory=lambda: Path(tempfile.mkdtemp(prefix="analysis-", dir=WORK)))
    completed: dict[str, set[int]] = field(default_factory=lambda: {name: set() for name in NATIVE_STAGES})
    applicable: dict[str, set[int]] = field(default_factory=lambda: {name: set() for name in NATIVE_STAGES})
    dependency_rows: list[dict[str, Any]] = field(default_factory=list)
    style_files: set[str] = field(default_factory=set)
    findings: list[Finding] = field(default_factory=list)
    capability_failures: dict[str, Finding] = field(default_factory=dict)
    entries: list[dict[str, Any]] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)

    def initialize_coverage(self) -> None:
        if self.coverage is None:
            return
        self.coverage.update({
            name: {
                "artifacts": str(self.artifacts),
                "context_indices": [],
                "eligible": self.scope.files(STAGE_LANGUAGES[name], include_deletions=name == "upstream-style"),
                "judged": [],
                "translation_units": [],
                "unsupported": [],
            }
            for name in STAGES
        })

    def refresh_scope(self) -> None:
        if self.fix and self.scope.base is not None:
            self.scope = discover(self.scope.root, self.scope.base, None)

    def format_sources(self) -> None:
        for name in self.scope.files(CPP | QML):
            tool = "clang-format" if Path(name).suffix.lower() in CPP else "qmlformat"
            self.findings.extend(
                attempt(
                    tool,
                    lambda name=name: format_file(
                        self.scope,
                        name,
                        self.tools,
                        fix=self.fix,
                        upstream_files=self.style_files,
                    ),
                ),
            )

    def upstream(self) -> None:
        self.findings.extend(
            attempt(
                "upstream-style",
                lambda: upstream_style(self.scope, self.tools, fix=self.fix, files=self.style_files),
            ),
        )
        self.refresh_scope()

    def prepare_native(self) -> None:
        entries = database(self.scope, self.build)
        (self.artifacts / "compilation-coverage.json").write_text(
            json.dumps(
                {"sources": self.scope.files({".c", ".cc", ".cpp", ".cxx", ".m", ".mm"}), "entries": entries},
                indent=2,
            )
            + "\n",
        )
        compilers = {entry["arguments"][0]: Path(entry["directory"]) for entry in entries}
        standards = {compiler: newest_standard(compiler, directory) for compiler, directory in compilers.items()}
        diagnostic_entries = [diagnostic_entry(entry, standards[entry["arguments"][0]]) for entry in entries]
        self.entries, _covered = affected(self.scope, diagnostic_entries, self.tools, self.artifacts)
        self.dependency_rows = json.loads((self.artifacts / "dependency-coverage.json").read_text())
        self.languages = [row["language"] for row in self.dependency_rows]
        self.prepare_cache()
        self.applicable["clang-tidy"] = set(range(len(self.entries)))
        self.resolve_capabilities()
        self.native_coverage()

    def prepare_cache(self) -> None:
        generated_mapping.cache_clear()
        root = cache_root(self.scope.root)
        paths = {
            path: input_digest(Path(path))
            for path in {dependency for row in self.dependency_rows for dependency in row["dependencies"]}
        }
        for entry, row in zip(self.entries, self.dependency_rows, strict=True):
            identity = context_identity(
                {
                    **entry,
                    "scope": {
                        name: spans
                        for name, spans in self.scope.lines.items()
                        if str(self.scope.root / name) in row["dependencies"]
                    },
                    "base": self.scope.base,
                    "compiler": executable_digest(entry["arguments"][0], Path(entry["directory"])),
                    "resolved-command": row["command"],
                    "volatile": time.time_ns()
                    if any(paths[path][1] for path in row["dependencies"])
                    or any(token in str(entry["arguments"]) for token in ("__DATE__", "__TIME__", "__TIMESTAMP__"))
                    else None,
                },
                {path: paths[path][0] for path in row["dependencies"]},
            )
            entry["lintmax-cache"] = {
                "identity": identity,
                "root": str(root),
                "dependencies": row["dependencies"],
                "digests": {path: paths[path][0] for path in row["dependencies"]},
            }

    def resolve_capabilities(self) -> None:
        for name, binary in (("cppcheck", "cppcheck"), ("IWYU", "include-what-you-use")):
            try:
                self.applicable[name] = applicable_contexts(name, self.tools[binary], self.languages)
            except (Failure, OSError, ValueError, KeyError) as error:
                self.capability_failures[name] = failure(name, error)
                self.findings.append(self.capability_failures[name])

    def unsupported(self, name: str, supported: set[str]) -> None:
        if self.coverage is None or name not in TOOL_LANGUAGE_DOCS or name in self.capability_failures:
            return
        row = self.coverage[name]
        unsupported = [path for path in row["eligible"] if str(self.scope.root / path) not in supported]
        row["unsupported"] = [
            {
                "documentation": TOOL_LANGUAGE_DOCS[name],
                "file": path,
                "languages": sorted({
                    item["language"] for item in self.dependency_rows if str(self.scope.root / path) in item["judged"]
                }),
            }
            for path in unsupported
        ]
        row["eligible"] = [path for path in row["eligible"] if path not in unsupported]

    def native_coverage(self) -> None:
        if self.coverage is None:
            return
        for name in NATIVE_STAGES:
            indices = sorted(self.applicable[name])
            supported = {
                path for row in self.dependency_rows if row["context"] in self.applicable[name] for path in row["judged"]
            }
            self.coverage[name]["context_indices"] = indices
            self.coverage[name]["translation_units"] = [self.entries[index]["file"] for index in indices]
            self.coverage[name]["dependencies"] = sorted(supported)
            self.unsupported(name, supported)

    def tidy_action(self) -> list[Finding]:
        return tidy(
            self.scope,
            self.entries,
            self.tools,
            self.artifacts,
            fix=self.fix,
            completed=self.completed["clang-tidy"] if not self.fix else None,
            languages=self.languages,
        )

    def cppcheck_action(self) -> list[Finding]:
        if "cppcheck" in self.capability_failures:
            return [self.capability_failures["cppcheck"]]
        return cppcheck(
            self.scope,
            self.entries,
            self.tools,
            self.artifacts,
            completed=self.completed["cppcheck"],
            applicable=self.applicable["cppcheck"],
        )

    def includes_action(self) -> list[Finding]:
        if "IWYU" in self.capability_failures:
            return [self.capability_failures["IWYU"]]
        return includes(
            self.scope,
            self.entries,
            self.tools["include-what-you-use"],
            fix=self.fix,
            completed=self.completed["IWYU"] if not self.fix else None,
            artifacts=self.artifacts / "IWYU",
            applicable=self.applicable["IWYU"],
        )

    def fix_native(self) -> None:
        self.findings.extend(attempt("clang-tidy", self.tidy_action))
        self.refresh_scope()
        if "IWYU" not in self.capability_failures:
            self.findings.extend(attempt("IWYU", self.includes_action))
        self.refresh_scope()

    def check_native(self) -> None:
        actions = {"clang-tidy": self.tidy_action, "cppcheck": self.cppcheck_action, "IWYU": self.includes_action}
        with ThreadPoolExecutor(max_workers=parallelism().stages) as workers:
            tasks = {workers.submit(attempt, name, action): name for name, action in actions.items()}
            for task in as_completed(tasks):
                name = tasks[task]
                result = task.result()
                (self.artifacts / f"stage-{name}.json").write_text(
                    json.dumps(
                        {
                            "completed_contexts": sorted(self.completed[name]),
                            "findings": [finding.__dict__ for finding in result],
                        },
                        indent=2,
                    )
                    + "\n",
                )
                self.findings.extend(result)

    def native(self) -> None:
        try:
            self.prepare_native()
            self.fix_native() if self.fix else self.check_native()
        except (Failure, OSError, ValueError, KeyError) as error:
            self.findings.extend(failure(tool, error) for tool in NATIVE_STAGES)

    def retained_sources(self, name: str, row: dict[str, Any]) -> dict[int, set[str]]:
        retained: dict[int, set[str]] = {}
        if name == "cppcheck":
            for index in self.completed[name]:
                manifest = json.loads((self.artifacts / f"cppcheck-source-{index}/sources.json").read_text())
                retained[index] = set(manifest["retained"])
            row["retained_sources"] = {str(index): sorted(paths) for index, paths in retained.items()}
        return retained

    def judged_native(self, name: str, row: dict[str, Any]) -> None:
        contexts: dict[str, set[int]] = {str(self.scope.root / path): set() for path in row["eligible"]}
        retained = self.retained_sources(name, row)
        for dependency in self.dependency_rows:
            if dependency["context"] in self.applicable[name]:
                for path in dependency["judged"]:
                    contexts[path].add(dependency["context"])
        row["judged"] = [
            path
            for path in row["eligible"]
            if contexts[str(self.scope.root / path)]
            and contexts[str(self.scope.root / path)] <= self.completed[name]
            and (
                name != "cppcheck"
                or all(str(self.scope.root / path) in retained[index] for index in contexts[str(self.scope.root / path)])
            )
        ]
        row["completed_contexts"] = sorted(self.completed[name])
        cached = set()
        for index in self.completed[name]:
            path = (
                self.artifacts / "IWYU" / f"context-{index}.json"
                if name == "IWYU"
                else self.artifacts
                / (f"tidy-unit-{index}" if name == "clang-tidy" else f"cppcheck-source-{index}")
                / "cache.json"
            )
            if path.is_file():
                payload = json.loads(path.read_text())
                if payload.get("cached" if name == "IWYU" else "hit"):
                    cached.add(index)
        row["cached_context_indices"] = sorted(cached)
        row["cached_context_count"] = len(cached)
        row["executed_context_count"] = len(self.completed[name] - cached)
        if len(row["judged"]) != len(row["eligible"]) and not row["failures"]:
            finding = failure(
                name,
                "incomplete analysis coverage: " + ", ".join(sorted(set(row["eligible"]) - set(row["judged"]))),
            )
            self.findings.append(finding)
            row["failures"].append(finding.message)

    def finish_coverage(self) -> None:
        if self.coverage is None:
            return
        for name, row in self.coverage.items():
            if name == "upstream-style":
                row["eligible"] = sorted(self.style_files)
            if name in {"clang-format", "qmlformat"}:
                row["yielded"] = sorted(set(row["eligible"]) & self.style_files)
                row["layout_owner"] = "upstream-style" if row["yielded"] else None
                row["eligible"] = sorted(set(row["eligible"]) - self.style_files)
            row["failures"] = [
                finding.message for finding in self.findings if finding.tool == name and finding.rule == "failure"
            ]
            if name in self.completed:
                self.judged_native(name, row)
            elif not row["failures"]:
                row["judged"] = row["eligible"]
            row["touched"] = self.scope.files(STAGE_LANGUAGES[name], include_deletions=True)
            row["touched_count"] = len(row["touched"])
            row["completed_context_count"] = len(self.completed[name]) if name in self.completed else 0
            for singular, plural in (
                ("judged", "judged"),
                ("eligible", "eligible"),
                ("translation_unit", "translation_units"),
                ("unsupported", "unsupported"),
            ):
                row[singular + "_count"] = len(row[plural])

    def run(self) -> list[Finding]:
        self.initialize_coverage()
        self.upstream()
        self.findings.extend(attempt("policy", lambda: suppressions(self.scope)))
        if self.fix:
            self.format_sources()
            self.refresh_scope()
        if self.scope.files(CPP):
            self.native()
        if self.scope.files(QML):
            self.findings.extend(
                attempt(
                    "qmllint",
                    lambda: qmllint(self.scope, self.tools, fix=self.fix, build=self.build),
                ),
            )
            self.refresh_scope()
        if self.fix:
            self.upstream()
        self.format_sources()
        self.finish_coverage()
        return list(dict.fromkeys(self.findings))


def analyze(
    scope: Scope,
    tools: dict[str, str],
    build: Path,
    *,
    fix: bool,
    coverage: dict[str, Any] | None = None,
) -> list[Finding]:
    return Analysis(scope, tools, build, fix, coverage).run()


def gate(
    root: Path,
    base: str | None,
    head: str | None,
    build: Path,
    tools: dict[str, str],
    **options: Unpack[GateOptions],
) -> tuple[list[Finding], dict[str, int | None]]:
    fix = options["fix"]
    coverage = options.get("coverage")
    if coverage is None:
        coverage = {}
    initial_state = source_state(root)
    check_state = initial_state
    scope = discover(root, base, head)
    failures: list[Finding] = []
    if fix:
        failures = [finding for finding in analyze(scope, tools, build, fix=True) if finding.rule == "failure"]
        check_state = source_state(root)
        scope = discover(root, base, head)
    findings = list(dict.fromkeys([*failures, *analyze(scope, tools, build, fix=False, coverage=coverage)]))
    final_state = source_state(root)
    stable = initial_state[0] == final_state[0] and check_state == final_state
    if not stable:
        findings = [
            failure(name, "source changed during analysis; discard this run and retry a stable source version")
            for name in STAGES
        ]
    for name, row in coverage.items():
        row["source_stable"] = stable
        row["source_version"] = check_state[0]
        row["source_digest"] = check_state[1]
        row["failures"] = list(
            dict.fromkeys(finding.message for finding in findings if finding.tool == name and finding.rule == "failure"),
        )
    counts = Counter(finding.tool for finding in findings if finding.rule != "failure")
    result: dict[str, int | None] = {
        name: counts[name]
        if coverage[name]["judged_count"] == coverage[name]["eligible_count"] and not coverage[name]["failures"]
        else None
        for name in STAGES
    }
    return findings, result
