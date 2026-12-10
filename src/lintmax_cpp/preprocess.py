from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any

from .process import Failure, run


def cppcheck_source(root: Path, entry: dict[str, Any], folder: Path) -> dict[str, Any]:
    folder.mkdir(exist_ok=True)
    original = entry['arguments']
    arguments = []
    skip = False
    for argument in original[1:]:
        if skip:
            skip = False
        elif argument in ('-o', '-MF', '-MT', '-MQ'):
            skip = True
        elif argument not in ('-c', '-MD', '-MMD', '-Weverything', '-Werror'):
            arguments.append(argument)
    command = [original[0], '-E', *arguments]
    result = run(command, Path(entry['directory']))
    (folder / 'compiler.stderr.log').write_text(result.stderr)
    if result.returncode:
        raise Failure(f'{entry["file"]}: preprocessing exit {result.returncode}: {result.stderr}')
    source = folder / ('unit.c' if Path(entry['file']).suffix in {'.c', '.m'} else 'unit.cpp')
    retained = set()
    external = set()
    excluded = True
    with source.open('w') as output:
        for line in result.stdout.splitlines(keepends=True):
            marker = re.fullmatch(r'#\s+(\d+)\s+("(?:[^"\\]|\\.)*")(.*)\n?', line)
            if marker:
                filename = ast.literal_eval(marker[2])
                path = (Path(entry['directory']) / filename).resolve()
                excluded = filename.startswith('<') or not path.is_relative_to(root)
                (external if excluded else retained).add(str(path))
                if not excluded:
                    output.write(f'#line {marker[1]} {marker[2]}\n')
            elif not excluded:
                output.write(line)
    if str(Path(entry['file']).resolve()) not in retained:
        raise Failure(f'compiler preprocessing omitted source: {entry["file"]}')
    (folder / 'sources.json').write_text(json.dumps({'source': entry['file'], 'command': command, 'retained': sorted(retained), 'external': sorted(external)}, indent=2) + '\n')
    standards = [argument for argument in original if argument.startswith('-std=')]
    return {'directory': entry['directory'], 'file': str(source), 'arguments': [original[0], *standards, '-c', str(source)]}
