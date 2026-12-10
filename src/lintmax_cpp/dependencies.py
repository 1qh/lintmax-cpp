from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .process import Failure, require
from .scope import CPP, Scope


def affected(scope: Scope, entries: list[dict[str, Any]], tools: dict[str, str], folder: Path) -> tuple[list[dict[str, Any]], set[str]]:
    scans = []
    for entry in entries:
        driver = 'clang' if Path(entry['file']).suffix in {'.c', '.m'} else 'clang++'
        scans.append({**entry, 'arguments': [tools[driver], *[arg for arg in entry['arguments'][1:] if not arg.startswith('-W')]]})
    commands = folder / 'dependency-commands.json'
    commands.write_text(json.dumps(scans))
    output = require([tools['clang-scan-deps'], f'-compilation-database={commands}', '-format=experimental-full', '-j', str(min(8, os.cpu_count() or 1))], scope.root, timeout=1200)
    report = json.loads(output)
    units = report['translation-units']
    if len(units) != len(entries):
        raise Failure(f'dependency coverage: {len(units)} reports for {len(entries)} compile contexts')
    changed = {str(scope.root / name) for name in scope.files(CPP)}
    headers = {str(scope.root / name) for name in scope.files({'.h', '.hh', '.hpp', '.hxx'})}
    selected = []
    covered: set[str] = set()
    inventory = []
    for entry, unit in zip(entries, units, strict=True):
        commands = unit['commands']
        if len(commands) != 1 or commands[0]['input-file'] != entry['file']:
            raise Failure(f'dependency report does not match compilation context: {entry["file"]}')
        dependencies = {str((Path(entry['directory']) / path).resolve()) for path in commands[0]['file-deps']}
        dependencies.add(entry['file'])
        matched = dependencies & changed
        if matched:
            selected.append(entry)
            covered.update(matched)
            inventory.append({'context': len(selected) - 1, 'file': entry['file'], 'judged': sorted(matched)})
    (folder / 'dependency-coverage.json').write_text(json.dumps(inventory, indent=2) + '\n')
    missing = headers - covered
    if missing:
        raise Failure('changed headers absent from every CMake compile context: ' + ', '.join(sorted(missing)))
    missing = changed - covered
    if missing:
        raise Failure('changed sources absent from dependency coverage: ' + ', '.join(sorted(missing)))
    return selected, covered
