from __future__ import annotations

import ast
import json
import re
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from .process import Failure, run


def canonical_path(directory: str, filename: str) -> Path:
    return (Path(directory) / filename).resolve()


@lru_cache(maxsize=None)
def cppcheck_models(executable: str) -> tuple[frozenset[str], tuple[Path, ...]]:
    directory = Path(executable).resolve().parents[1] / 'share/cppcheck/cfg'
    files = tuple(directory / name for name in ('std.cfg', 'qt.cfg', 'googletest.cfg'))
    try:
        macros = frozenset(node.attrib['name'].split('(', 1)[0] for file in files for node in ET.parse(file).getroot().findall('define'))
    except (ET.ParseError, KeyError) as error:
        raise Failure(f'invalid shipped Cppcheck models in {directory}: {error}') from error
    return macros, files[1:]


@lru_cache(maxsize=None)
def modeled_include(directory: str, include: str) -> frozenset[Path]:
    root = (Path(directory) / include).resolve()
    return frozenset((root / header).parent for header in ('gtest/gtest.h', 'gmock/gmock.h') if (root / header).is_file())


def modeled_roots(entry: dict[str, Any]) -> frozenset[Path]:
    roots: set[Path] = set()
    arguments = entry['arguments']
    for index, argument in enumerate(arguments):
        for flag in ('-isystem', '-idirafter', '-iquote', '-I'):
            if argument == flag:
                if index + 1 == len(arguments):
                    raise Failure(f'missing include directory: {entry["file"]}: {flag}')
                roots.update(modeled_include(entry['directory'], arguments[index + 1]))
                break
            if argument.startswith(flag) and len(argument) > len(flag):
                roots.update(modeled_include(entry['directory'], argument[len(flag):]))
                break
    return frozenset(roots)


def cppcheck_source(root: Path, entry: dict[str, Any], folder: Path, canonical: Callable[[str, str], Path] = canonical_path, *, modeled_macros: frozenset[str], changed: frozenset[str]) -> dict[str, Any]:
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
    command = [original[0], '-E', '-fdirectives-only', *arguments]
    result = run(command, Path(entry['directory']))
    (folder / 'compiler.stderr.log').write_text(result.stderr)
    if result.returncode:
        raise Failure(f'{entry["file"]}: preprocessing exit {result.returncode}: {result.stderr}')
    source = folder / ('unit.c' if Path(entry['file']).suffix in {'.c', '.m'} else 'unit.cpp')
    retained = set()
    external = set()
    excluded = True
    keep_macro = False
    vendor_roots = modeled_roots(entry)
    with source.open('w') as output:
        for line in result.stdout.splitlines(keepends=True):
            marker = re.fullmatch(r'#\s+(\d+)\s+("(?:[^"\\]|\\.)*")(.*)\n?', line)
            if marker:
                filename = ast.literal_eval(marker[2])
                path = canonical(entry['directory'], filename)
                vendor = str(path) not in changed and any(path.is_relative_to(vendor_root) for vendor_root in vendor_roots)
                excluded = filename.startswith('<') or not path.is_relative_to(root) or vendor
                (external if excluded else retained).add(str(path))
                output.write(f'#line {marker[1]} {marker[2]}\n')
            else:
                directive = re.match(r'^#\s*(define|undef)\s+([A-Za-z_]\w*)', line)
                if directive:
                    keep_macro = not excluded or directive[2] not in modeled_macros
                    if keep_macro:
                        output.write(line)
                    keep_macro = keep_macro and line.rstrip().endswith('\\')
                elif not excluded or keep_macro:
                    output.write(line)
                    keep_macro = keep_macro and line.rstrip().endswith('\\')
    if str(Path(entry['file']).resolve()) not in retained:
        raise Failure(f'compiler preprocessing omitted source: {entry["file"]}')
    (folder / 'sources.json').write_text(json.dumps({'source': entry['file'], 'command': command, 'retained': sorted(retained), 'external': sorted(external), 'modeled_roots': sorted(map(str, vendor_roots)), 'modeled_macros': sorted(modeled_macros)}, indent=2) + '\n')
    standards = [argument for argument in original if argument.startswith('-std=')]
    return {'directory': entry['directory'], 'file': str(source), 'arguments': [original[0], *standards, '-c', str(source)]}
