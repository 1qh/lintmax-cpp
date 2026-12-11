from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from .process import Failure, require
from .parallel import parallelism
from .scope import CPP, Scope


def command_language(command: dict[str, Any]) -> str:
    arguments = command['command-line']
    if not isinstance(arguments, list) or any(not isinstance(argument, str) for argument in arguments):
        raise Failure('invalid compiler language report')
    languages = [arguments[index + 1] for index, argument in enumerate(arguments[:-1]) if argument == '-x']
    known = {'c', 'c++', 'c-header', 'c++-header', 'objective-c', 'objective-c++', 'objective-c-header', 'objective-c++-header'}
    if len(languages) != 1 or languages[0] not in known:
        raise Failure(f'unproven compiler language: {languages}')
    return languages[0]


def affected(scope: Scope, entries: list[dict[str, Any]], tools: dict[str, str], folder: Path) -> tuple[list[dict[str, Any]], set[str]]:
    scans = []
    for entry in entries:
        driver = 'clang' if Path(entry['file']).suffix in {'.c', '.m'} else 'clang++'
        scans.append({**entry, 'arguments': [tools[driver], *[arg for arg in entry['arguments'][1:] if not arg.startswith('-W')]]})
    commands = folder / 'dependency-commands.json'
    commands.write_text(json.dumps(scans))
    output = require([tools['clang-scan-deps'], f'-compilation-database={commands}', '-format=experimental-full', '-j', str(parallelism().scanner)], scope.root, timeout=1200)
    (folder / 'dependency-report.json').write_text(output)
    report = json.loads(output)
    units = report['translation-units']
    if len(units) != len(entries):
        raise Failure(f'dependency coverage: {len(units)} reports for {len(entries)} compile contexts')
    changed = {str(scope.root / name) for name in scope.files(CPP)}
    headers = {str(scope.root / name) for name in scope.files({'.h', '.hh', '.hpp', '.hxx'})}
    selected = []
    covered: set[str] = set()
    inventory = []

    @lru_cache(maxsize=None)
    def canonical(directory: str, path: str) -> str:
        return str((Path(directory) / path).resolve())

    for entry, unit in zip(entries, units, strict=True):
        commands = unit['commands']
        if len(commands) != 1 or commands[0]['input-file'] != entry['file']:
            raise Failure(f'dependency report does not match compilation context: {entry["file"]}')
        dependencies = {canonical(entry['directory'], path) for path in commands[0]['file-deps']}
        dependencies.add(entry['file'])
        matched = dependencies & changed
        if matched:
            selected.append(entry)
            covered.update(matched)
            inventory.append({'context': len(selected) - 1, 'file': entry['file'], 'judged': sorted(matched), 'language': command_language(commands[0])})
    (folder / 'dependency-coverage.json').write_text(json.dumps(inventory, indent=2) + '\n')
    cache = canonical.cache_info()
    (folder / 'dependency-paths.json').write_text(json.dumps({'hits': cache.hits, 'requests': cache.hits + cache.misses, 'unique': cache.misses}, indent=2) + '\n')
    missing = headers - covered
    if missing:
        raise Failure('changed headers absent from every CMake compile context: ' + ', '.join(sorted(missing)))
    missing = changed - covered
    if missing:
        raise Failure('changed sources absent from dependency coverage: ' + ', '.join(sorted(missing)))
    return selected, covered
