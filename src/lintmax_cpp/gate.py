from __future__ import annotations

import contextlib
import json
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from .dependencies import affected
from .engine import TOOL_LANGUAGE_DOCS, Finding, applicable_contexts, cppcheck, database, diagnostic_entry, failure, format_file, newest_standard, qmllint, suppressions, tidy, upstream_style
from .includes import includes
from .process import Failure, WORK
from .parallel import parallelism
from .scope import CPP, QML, Scope, discover, source_state

STAGES = ("upstream-style", "policy", "clang-format", "clang-tidy", "cppcheck", "IWYU", "qmllint", "qmlformat")
STAGE_LANGUAGES = {'IWYU': CPP, 'clang-format': CPP, 'clang-tidy': CPP, 'cppcheck': CPP, 'policy': CPP | QML, 'qmlformat': QML, 'qmllint': QML, 'upstream-style': CPP}


def attempt(tool: str, action: Callable[[], list[Finding]]) -> list[Finding]:
    try:
        return action()
    except (Failure, OSError, ValueError, KeyError, TypeError) as error:
        return [failure(tool, error)]


def analyze(scope: Scope, tools: dict[str, str], build: Path, fix: bool, coverage: dict[str, Any] | None = None) -> list[Finding]:
    artifact_root = Path(tempfile.mkdtemp(prefix='analysis-', dir=WORK))
    completed: dict[str, set[int]] = {name: set() for name in ('clang-tidy', 'cppcheck', 'IWYU')}
    applicable: dict[str, set[int]] = {name: set() for name in completed}
    dependency_rows: list[dict[str, Any]] = []
    if coverage is not None:
        coverage.update({name: {'artifacts': str(artifact_root), 'context_indices': [], 'eligible': scope.files(STAGE_LANGUAGES[name], include_deletions=name == 'upstream-style'), 'judged': [], 'translation_units': [], 'unsupported': []} for name in STAGES})
    style_files: set[str] = set()
    findings = attempt("upstream-style", lambda: upstream_style(scope, tools, fix, style_files))
    if fix and scope.base:
        scope = discover(scope.root, scope.base, None)
    findings.extend(attempt("policy", lambda: suppressions(scope)))
    if fix:
        for name in scope.files(CPP | QML):
            findings.extend(attempt("clang-format" if Path(name).suffix.lower() in CPP else "qmlformat", lambda name=name: format_file(scope, name, tools, True, style_files)))
        if scope.base:
            scope = discover(scope.root, scope.base, None)
    with contextlib.nullcontext(str(artifact_root)) as folder:
        if scope.files(CPP):
            try:
                entries = database(scope, build)
                (artifact_root / 'compilation-coverage.json').write_text(json.dumps({'sources': scope.files({'.c', '.cc', '.cpp', '.cxx', '.m', '.mm'}), 'entries': entries}, indent=2) + '\n')
                compilers = {entry["arguments"][0]: Path(entry["directory"]) for entry in entries}
                standards = {compiler: newest_standard(compiler, directory) for compiler, directory in compilers.items()}
                entries = [diagnostic_entry(entry, standards[entry["arguments"][0]]) for entry in entries]
                entries, covered = affected(scope, entries, tools, Path(folder))
                dependency_rows = json.loads((Path(folder) / 'dependency-coverage.json').read_text())
                (artifact_root / 'dependency-coverage.json').write_bytes((Path(folder) / 'dependency-coverage.json').read_bytes())
                languages = [row['language'] for row in dependency_rows]
                applicable['clang-tidy'] = set(range(len(entries)))
                capability_failures: dict[str, Finding] = {}
                for name, binary in (('cppcheck', 'cppcheck'), ('IWYU', 'include-what-you-use')):
                    try:
                        applicable[name] = applicable_contexts(name, tools[binary], languages)
                    except (Failure, OSError, ValueError, KeyError) as error:
                        capability_failures[name] = failure(name, error)
                        findings.append(capability_failures[name])
                if coverage is not None:
                    for name in ('clang-tidy', 'cppcheck', 'IWYU'):
                        indices = sorted(applicable[name])
                        supported = {path for row in dependency_rows if row['context'] in applicable[name] for path in row['judged']}
                        coverage[name]['context_indices'] = indices
                        coverage[name]['translation_units'] = [entries[index]['file'] for index in indices]
                        coverage[name]['dependencies'] = sorted(supported)
                        if name in TOOL_LANGUAGE_DOCS and name not in capability_failures:
                            unsupported = [path for path in coverage[name]['eligible'] if str(scope.root / path) not in supported]
                            coverage[name]['unsupported'] = [{'documentation': TOOL_LANGUAGE_DOCS[name], 'file': path, 'languages': sorted({row['language'] for row in dependency_rows if str(scope.root / path) in row['judged']})} for path in unsupported]
                            coverage[name]['eligible'] = [path for path in coverage[name]['eligible'] if path not in unsupported]
                if fix:
                    findings.extend(attempt("clang-tidy", lambda: tidy(scope, entries, tools, Path(folder), True, languages=languages)))
                    if scope.base:
                        scope = discover(scope.root, scope.base, None)
                    if 'IWYU' not in capability_failures:
                        findings.extend(attempt("IWYU", lambda: includes(scope, entries, tools["include-what-you-use"], True, artifacts=artifact_root / 'IWYU', applicable=applicable['IWYU'])))
                    if scope.base:
                        scope = discover(scope.root, scope.base, None)
                else:
                    actions = {
                        "clang-tidy": lambda: tidy(scope, entries, tools, Path(folder), False, completed['clang-tidy'], languages),
                        "cppcheck": lambda: [capability_failures['cppcheck']] if 'cppcheck' in capability_failures else cppcheck(scope, entries, tools, Path(folder), completed['cppcheck'], applicable['cppcheck']),
                        "IWYU": lambda: [capability_failures['IWYU']] if 'IWYU' in capability_failures else includes(scope, entries, tools["include-what-you-use"], False, completed['IWYU'], artifact_root / 'IWYU', applicable['IWYU']),
                    }
                    with ThreadPoolExecutor(max_workers=parallelism().stages) as workers:
                        tasks = {workers.submit(attempt, name, action): name for name, action in actions.items()}
                        for task in as_completed(tasks):
                            name = tasks[task]
                            result = task.result()
                            (artifact_root / f'stage-{name}.json').write_text(json.dumps({'completed_contexts': sorted(completed[name]), 'findings': [finding.__dict__ for finding in result]}, indent=2) + '\n')
                            findings.extend(result)
            except (Failure, OSError, ValueError, KeyError) as error:
                findings.extend(failure(tool, error) for tool in ("clang-tidy", "cppcheck", "IWYU"))
    if scope.files(QML):
        findings.extend(attempt("qmllint", lambda: qmllint(scope, tools, fix, build)))
        if fix and scope.base:
            scope = discover(scope.root, scope.base, None)
    if fix:
        findings.extend(attempt("upstream-style", lambda: upstream_style(scope, tools, True, style_files)))
        if scope.base:
            scope = discover(scope.root, scope.base, None)
    for name in scope.files(CPP | QML):
        findings.extend(attempt("clang-format" if Path(name).suffix.lower() in CPP else "qmlformat", lambda name=name: format_file(scope, name, tools, fix, style_files)))
    if coverage is not None:
        for name, row in coverage.items():
            if name == 'upstream-style':
                row['eligible'] = sorted(style_files)
            if name in ('clang-format', 'qmlformat'):
                row['yielded'] = sorted(set(row['eligible']) & style_files)
                row['layout_owner'] = 'upstream-style' if row['yielded'] else None
                row['eligible'] = sorted(set(row['eligible']) - style_files)
            row['failures'] = [finding.message for finding in findings if finding.tool == name and finding.rule == 'failure']
            if name in completed:
                contexts: dict[str, set[int]] = {str(scope.root / path): set() for path in row['eligible']}
                retained: dict[int, set[str]] = {}
                if name == 'cppcheck':
                    for index in completed[name]:
                        manifest = json.loads((artifact_root / f'cppcheck-source-{index}/sources.json').read_text())
                        retained[index] = set(manifest['retained'])
                    row['retained_sources'] = {str(index): sorted(paths) for index, paths in retained.items()}
                for dependency in dependency_rows:
                    if dependency['context'] not in applicable[name]:
                        continue
                    for path in dependency['judged']:
                        contexts[path].add(dependency['context'])
                row['judged'] = [path for path in row['eligible'] if contexts[str(scope.root / path)] and contexts[str(scope.root / path)] <= completed[name] and (name != 'cppcheck' or all(str(scope.root / path) in retained[index] for index in contexts[str(scope.root / path)]))]
                row['completed_contexts'] = sorted(completed[name])
                if len(row['judged']) != len(row['eligible']) and not row['failures']:
                    finding = failure(name, 'incomplete analysis coverage: ' + ', '.join(sorted(set(row['eligible']) - set(row['judged']))))
                    findings.append(finding)
                    row['failures'].append(finding.message)
            elif not row['failures']:
                row['judged'] = row['eligible']
            row['touched'] = scope.files(STAGE_LANGUAGES[name], include_deletions=True)
            row['touched_count'] = len(row['touched'])
            row['completed_context_count'] = len(completed[name]) if name in completed else 0
            row['judged_count'] = len(row['judged'])
            row['eligible_count'] = len(row['eligible'])
            row['translation_unit_count'] = len(row['translation_units'])
            row['unsupported_count'] = len(row['unsupported'])
    return list(dict.fromkeys(findings))


def gate(root: Path, base: str | None, head: str | None, build: Path, tools: dict[str, str], fix: bool, coverage: dict[str, Any] | None = None) -> tuple[list[Finding], dict[str, int | None]]:
    if coverage is None:
        coverage = {}
    initial_state = source_state(root)
    check_state = initial_state
    scope = discover(root, base, head)
    failures = []
    if fix:
        failures = [finding for finding in analyze(scope, tools, build, True) if finding.rule == "failure"]
        check_state = source_state(root)
        scope = discover(root, base, head)
    findings = list(dict.fromkeys([*failures, *analyze(scope, tools, build, False, coverage)]))
    final_state = source_state(root)
    stable = initial_state[0] == final_state[0] and check_state == final_state
    if not stable:
        findings = [failure(name, 'source changed during analysis; discard this run and retry a stable source version') for name in STAGES]
    for name, row in coverage.items():
        row['source_stable'] = stable
        row['source_version'] = check_state[0]
        row['source_digest'] = check_state[1]
        row['failures'] = list(dict.fromkeys(finding.message for finding in findings if finding.tool == name and finding.rule == 'failure'))
    counts = Counter(finding.tool for finding in findings if finding.rule != 'failure')
    return findings, {name: counts[name] if coverage[name]['judged_count'] == coverage[name]['eligible_count'] and not coverage[name]['failures'] else None for name in STAGES}
