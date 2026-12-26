from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, Unpack

import psutil

from .cache import cache_root, cache_run, context_identity, executable_digest, input_digest, locked
from .context_cover import covering_indices
from .dependencies import affected, prepare_contexts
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
from .includes import includes, iwyu_arguments
from .parallel import parallelism
from .preprocess import preprocess_arguments
from .process import EVIDENCE, WORK, Failure
from .progress import phase_progress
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
    report: NotRequired[Callable[[list[Finding], dict[str, int | None]], None]]


def attempt(tool: str, action: Callable[[], list[Finding]]) -> list[Finding]:
    try:
        return action()
    except (Failure, OSError, ValueError, KeyError, TypeError) as error:
        return [failure(tool, error)]


def native_commands(entries: list[dict[str, Any]], tools: dict[str, str]) -> dict[str, list[list[str]]]:
    def commands(entry: dict[str, Any]) -> tuple[list[str], list[str]]:
        return (
            [
                tools["include-what-you-use"],
                "-E",
                "-fdirectives-only",
                *iwyu_arguments(entry, tools["include-what-you-use"]),
            ],
            preprocess_arguments(entry["arguments"], Path(entry["directory"])),
        )

    rows = prepare_contexts(entries, commands)
    return {"IWYU": [row[0] for row in rows], "cppcheck": [row[1] for row in rows]}


@dataclass
class Analysis:
    scope: Scope
    tools: dict[str, str]
    build: Path
    fix: bool
    coverage: dict[str, Any] | None
    artifacts: Path
    completed: dict[str, set[int]] = field(default_factory=lambda: {name: set() for name in NATIVE_STAGES})
    applicable: dict[str, set[int]] = field(default_factory=lambda: {name: set() for name in NATIVE_STAGES})
    language_applicable: dict[str, set[int]] = field(default_factory=dict)
    dependency_rows: list[dict[str, Any]] = field(default_factory=list)
    style_files: set[str] = field(default_factory=set)
    format_limitations: dict[str, str] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    capability_failures: dict[str, Finding] = field(default_factory=dict)
    entries: list[dict[str, Any]] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    context_totals: dict[str, int] = field(default_factory=dict)
    iwyu_dependencies: dict[int, set[str]] = field(default_factory=dict)

    def initialize_coverage(self) -> None:
        if self.coverage is None:
            return
        self.coverage.update({
            name: {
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
                        limitations=self.format_limitations,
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
        own_commands = native_commands(diagnostic_entries, self.tools)
        self.entries, _covered = affected(self.scope, diagnostic_entries, self.tools, self.artifacts, own_commands)
        self.dependency_rows = json.loads((self.artifacts / "dependency-coverage.json").read_text())
        self.languages = [row["language"] for row in self.dependency_rows]
        self.prepare_cache()
        selected = covering_indices(
            self.scope,
            self.entries,
            self.dependency_rows,
            self.tools,
            self.artifacts,
            applicable={row["context"] for row in self.dependency_rows if row["judged"]},
        )
        self.applicable["clang-tidy"] = selected
        self.resolve_capabilities()
        self.context_totals = {name: len(indices) for name, indices in self.applicable.items()}
        self.context_totals["clang-tidy"] = sum(bool(row["judged"]) for row in self.dependency_rows)
        self.applicable["IWYU"] = covering_indices(
            self.scope,
            self.entries,
            self.dependency_rows,
            self.tools,
            self.artifacts,
            applicable=self.applicable["IWYU"],
            report_name="context-cover-IWYU.json",
            original_diagnostics=True,
        )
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
                self.language_applicable[name] = self.applicable[name].copy()
                self.applicable[name] &= {row["context"] for row in self.dependency_rows if row["tool-judged"][name]}
            except (Failure, OSError, ValueError, KeyError) as error:
                self.capability_failures[name] = failure(name, error)
                self.findings.append(self.capability_failures[name])

    def unsupported(self, name: str, supported: set[str]) -> None:
        if self.coverage is None or name not in TOOL_LANGUAGE_DOCS or name in self.capability_failures:
            return
        row = self.coverage[name]
        unsupported = []
        languages = {}
        for path in row["eligible"]:
            absolute = str(self.scope.root / path)
            if absolute in supported:
                continue
            contexts = {
                item["context"]
                for item in self.dependency_rows
                if absolute in item["judged"]
                or any(absolute in paths for paths in item["tool-judged"].values())
                or absolute in self.iwyu_dependencies.get(item["context"], set())
            }
            if contexts and not contexts & self.language_applicable[name]:
                unsupported.append(path)
                languages[path] = sorted({self.languages[index] for index in contexts})
        row["unsupported"] = [
            {
                "documentation": TOOL_LANGUAGE_DOCS[name],
                "file": path,
                "languages": languages[path],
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
                path
                for row in self.dependency_rows
                if row["context"] in self.applicable[name]
                for path in (row["judged"] if name == "clang-tidy" else row["tool-judged"][name])
            }
            self.coverage[name]["context_indices"] = indices
            self.coverage[name]["translation_units"] = [self.entries[index]["file"] for index in indices]
            self.coverage[name]["dependencies"] = sorted(supported)
            self.coverage[name]["context_selection"] = {
                "before": self.context_totals[name],
                "after": len(indices),
                "policy": "whole-program" if name == "cppcheck" else "configuration-cover",
            }
            if name != "IWYU":
                self.unsupported(name, supported)

    def tidy_action(self) -> list[Finding]:
        return tidy(
            self.scope,
            self.entries,
            self.tools,
            self.artifacts,
            fix=self.fix,
            completed=self.completed["clang-tidy"],
            languages=self.languages,
            applicable=self.applicable["clang-tidy"],
            iwyu=self.applicable["IWYU"],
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
            completed=self.completed["IWYU"],
            artifacts=self.artifacts / "IWYU",
            applicable=self.applicable["IWYU"],
            dependencies=self.iwyu_dependencies,
        )

    def run_phase(self, name: str, action: Callable[[], list[Finding]]) -> list[Finding]:
        with phase_progress(name, self.completed[name], len(self.applicable[name])):
            return attempt(name, action)

    def fix_native(self) -> None:
        self.findings.extend(self.run_phase("clang-tidy", self.tidy_action))
        self.refresh_scope()
        if "IWYU" not in self.capability_failures:
            self.findings.extend(self.run_phase("IWYU", self.includes_action))
        self.refresh_scope()

    def check_native(self) -> None:
        actions = {"clang-tidy": self.tidy_action, "cppcheck": self.cppcheck_action, "IWYU": self.includes_action}
        with ThreadPoolExecutor(max_workers=parallelism().stages) as workers:
            tasks = {
                workers.submit(copy_context().run, self.run_phase, name, action): name for name, action in actions.items()
            }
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
                paths = (
                    self.iwyu_dependencies.get(dependency["context"], set())
                    if name == "IWYU"
                    else dependency["judged"]
                    if name == "clang-tidy"
                    else dependency["tool-judged"][name]
                )
                for path in paths:
                    if path in contexts:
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
            if name == "qmlformat":
                row["limitations"] = self.format_limitations
                row["eligible"] = sorted(set(row["eligible"]) - self.format_limitations.keys())
            if name in {"clang-format", "qmlformat"}:
                row["yielded"] = sorted(set(row["eligible"]) & self.style_files)
                row["layout_owner"] = "upstream-style" if row["yielded"] else None
                row["eligible"] = sorted(set(row["eligible"]) - self.style_files)
            row["failures"] = [
                finding.message for finding in self.findings if finding.tool == name and finding.rule == "failure"
            ]
            if name == "IWYU":
                supported = {
                    path
                    for dependency in self.dependency_rows
                    if dependency["context"] in self.applicable[name]
                    for path in dependency["tool-judged"][name]
                } | set().union(*self.iwyu_dependencies.values())
                row["dependencies"] = sorted(set().union(*self.iwyu_dependencies.values()))
                self.unsupported(name, supported)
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


def sweep_scratch() -> None:
    with locked(WORK):
        for path in WORK.glob("analysis-*"):
            owner = re.fullmatch(r"analysis-([1-9][0-9]{0,8})-[a-z0-9_]{8}", path.name)
            if owner and path.is_dir(follow_symlinks=False) and not psutil.pid_exists(int(owner[1])):
                shutil.rmtree(path)


def retain_failures(analysis: Analysis, findings: list[Finding], record: Path) -> None:
    failures = [item for item in findings if not analysis.fix or item.rule == "failure"]
    if not failures:
        if record.exists():
            shutil.rmtree(record)
        return
    record.mkdir(parents=True, exist_ok=True)
    (record / "failures.json").write_text(json.dumps([item.__dict__ for item in failures], indent=2) + "\n")
    if analysis.coverage is not None:
        for item in failures:
            analysis.coverage[item.tool]["artifacts"] = str(record)


def analyze(
    scope: Scope,
    tools: dict[str, str],
    build: Path,
    *,
    fix: bool,
    coverage: dict[str, Any] | None = None,
) -> list[Finding]:
    sweep_scratch()
    with tempfile.TemporaryDirectory(prefix=f"analysis-{os.getpid()}-", dir=WORK) as temporary:
        scratch = Path(temporary)
        record = WORK / "failures" / scratch.name.removeprefix("analysis-")
        token = EVIDENCE.set(record)
        try:
            analysis = Analysis(scope, tools, build, fix, coverage, scratch)
            findings = analysis.run()
            retain_failures(analysis, findings, record)
            return findings
        finally:
            EVIDENCE.reset(token)


def _evaluate(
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


def gate(
    root: Path,
    base: str | None,
    head: str | None,
    build: Path,
    tools: dict[str, str],
    **options: Unpack[GateOptions],
) -> tuple[list[Finding], dict[str, int | None]]:
    with cache_run(root) as evict:
        findings, counts = _evaluate(root, base, head, build, tools, **options)
        if "report" in options:
            options["report"](findings, counts)
        if not findings:
            evict()
        return findings, counts
