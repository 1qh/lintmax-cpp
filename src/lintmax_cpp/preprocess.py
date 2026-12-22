from __future__ import annotations

import ast
import json
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .cache import (
    context_directory,
    context_identity,
    digest,
    executable_digest,
    file_digest,
    input_digest,
    locked,
    read_result,
    validate_inputs,
    write_result,
)
from .dependencies import compiler_dependencies, needs_native_command
from .process import EVIDENCE, WORK, Failure, command_log
from .process import compiler_run as run
from .read_mode import parser_identity, read_arguments

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import TextIO


@dataclass(frozen=True)
class PreprocessPolicy:
    modeled_macros: frozenset[str]
    changed: frozenset[str]
    fingerprint: Callable[[Path], tuple[str, bool]] = input_digest


def canonical_path(directory: str, filename: str) -> Path:
    return (Path(directory) / filename).resolve()


@cache
def cppcheck_models(executable: str) -> tuple[frozenset[str], tuple[Path, ...]]:
    directory = Path(executable).resolve().parents[1] / "share/cppcheck/cfg"
    files = tuple(directory / name for name in ("std.cfg", "qt.cfg", "googletest.cfg"))
    try:
        macros = frozenset(
            node.attrib["name"].split("(", 1)[0] for file in files for node in ET.parse(file).getroot().findall("define")
        )
    except (ET.ParseError, KeyError) as error:
        msg = f"invalid shipped Cppcheck models in {directory}: {error}"
        raise Failure(msg) from error
    return macros, (files[1], expanded_model(files[2]))


def expanded_model(original: Path) -> Path:
    tree = ET.parse(original)
    for node in list(tree.getroot().findall("define")):
        if "##" not in node.attrib["value"]:
            continue
        name, parameters = node.attrib["name"].split("(", 1)
        helper = "LINTMAX_MODEL_" + name
        ET.SubElement(tree.getroot(), "define", {"name": helper + "(" + parameters, "value": node.attrib["value"]})
        node.set("value", helper + "(" + parameters)
    content = ET.tostring(tree.getroot(), encoding="unicode")
    directory = WORK / "cache" / "cppcheck-models" / digest(content)
    directory.mkdir(parents=True, exist_ok=True)
    with locked(directory):
        path = directory / original.name
        if not path.is_file():
            path.write_text(content, encoding="utf-8")
    return path


@cache
def modeled_include(directory: str, include: str) -> frozenset[Path]:
    root = (Path(directory) / include).resolve()
    return frozenset((root / header).parent for header in ("gtest/gtest.h", "gmock/gmock.h") if (root / header).is_file())


def modeled_roots(entry: dict[str, Any]) -> frozenset[Path]:
    roots: set[Path] = set()
    arguments = entry["arguments"]
    for index, argument in enumerate(arguments):
        if argument == "--":
            break
        for flag in ("-isystem", "-idirafter", "-iquote", "-I"):
            if argument == flag:
                if index + 1 == len(arguments):
                    msg = f"missing include directory: {entry['file']}: {flag}"
                    raise Failure(msg)
                roots.update(modeled_include(entry["directory"], arguments[index + 1]))
                break
            if argument.startswith(flag) and len(argument) > len(flag):
                roots.update(modeled_include(entry["directory"], argument[len(flag) :]))
                break
    return frozenset(roots)


def preprocess_arguments(original: list[str], directory: Path) -> list[str]:
    original = read_arguments(original, directory, relaxed=True)
    return [original[0], "-E", "-fdirectives-only", *original[1:]]


def retain_source(
    output: TextIO,
    lines: list[str],
    context: tuple[Path, dict[str, Any], Callable[[str, str], Path]],
    policy: PreprocessPolicy,
) -> tuple[set[str], set[str], frozenset[Path]]:
    root, entry, canonical = context
    retained = set()
    external = set()
    excluded = True
    keep_macro = False
    vendor_roots = modeled_roots(entry)
    for line in lines:
        marker = re.fullmatch(r'#\s+(\d+)\s+("(?:[^"\\]|\\.)*")(.*)\n?', line)
        if marker:
            filename = ast.literal_eval(marker[2])
            path = canonical(entry["directory"], filename)
            vendor = str(path) not in policy.changed and any(
                path.is_relative_to(vendor_root) for vendor_root in vendor_roots
            )
            excluded = filename.startswith("<") or not path.is_relative_to(root) or vendor
            (external if excluded else retained).add(str(path))
            output.write(f"#\n#line {marker[1]} {marker[2]}\n")
        else:
            directive = re.match(r"^#\s*(define|undef)\s+([A-Za-z_]\w*)", line)
            if directive:
                keep_macro = not excluded or directive[2] not in policy.modeled_macros
                if keep_macro:
                    output.write(line)
                keep_macro = keep_macro and line.rstrip().endswith("\\")
            elif not excluded or keep_macro:
                output.write(line)
                keep_macro = keep_macro and line.rstrip().endswith("\\")
    return retained, external, vendor_roots


def cppcheck_source(
    root: Path,
    entry: dict[str, Any],
    folder: Path,
    canonical: Callable[[str, str], Path] = canonical_path,
    *,
    policy: PreprocessPolicy,
) -> dict[str, Any]:
    folder.mkdir(exist_ok=True)
    command = preprocess_arguments(entry["arguments"], Path(entry["directory"]))
    result = run(command, Path(entry["directory"]))
    (folder / "compiler.stderr.log").write_text(result.stderr)
    if result.returncode:
        if EVIDENCE.get() is not None:
            command_log(result, Path(entry["directory"]))
        msg = f"{entry['file']}: preprocessing exit {result.returncode}: {result.stderr}"
        raise Failure(msg)
    command_identity = {key: value for key, value in entry.items() if not key.startswith("lintmax-")}
    stem = "unit-" + digest(command_identity) if "lintmax-cache" in entry else "unit"
    source = folder / (stem + (".c" if Path(entry["file"]).suffix in {".c", ".m"} else ".cpp"))
    with source.open("w") as output:
        retained, external, vendor_roots = retain_source(
            output,
            result.stdout.splitlines(keepends=True),
            (root, entry, canonical),
            policy,
        )
    if str(Path(entry["file"]).resolve()) not in retained:
        msg = f"compiler preprocessing omitted source: {entry['file']}"
        raise Failure(msg)
    (folder / "sources.json").write_text(
        json.dumps(
            {
                "source": entry["file"],
                "command": command,
                "retained": sorted(retained),
                "external": sorted(external),
                "modeled_roots": sorted(map(str, vendor_roots)),
                "modeled_macros": sorted(policy.modeled_macros),
            },
            indent=2,
        )
        + "\n",
    )
    original = entry["arguments"]
    end = original.index("--") if "--" in original else len(original)
    standards = [argument for argument in original[:end] if argument.startswith("-std=")]
    return {
        "directory": entry["directory"],
        "file": str(source),
        "arguments": [entry["arguments"][0], *standards, "-c", str(source)],
    }


def cached_source(
    root: Path,
    entry: dict[str, Any],
    folder: Path,
    canonical: Callable[[str, str], Path],
    policy: PreprocessPolicy,
) -> dict[str, Any]:
    arguments = preprocess_arguments(entry["arguments"], Path(entry["directory"]))
    if "lintmax-cache" in entry:
        resolved: dict[str, Any] = {}
        dependencies = (
            compiler_dependencies(entry, arguments, resolved=resolved)
            if needs_native_command(arguments)
            else compiler_dependencies(entry, arguments)
        )
        fingerprints = {path: policy.fingerprint(Path(path)) for path in dependencies}
        metadata = entry["lintmax-cache"]
        entry = {
            **entry,
            "lintmax-cache": {
                **metadata,
                "identity": context_identity(
                    {
                        "file": entry["file"],
                        "directory": entry["directory"],
                        "compiler": executable_digest(arguments[0], Path(entry["directory"])),
                        "arguments": arguments,
                        **({"resolved-command": resolved} if needs_native_command(arguments) else {}),
                        "volatile": time.time_ns()
                        if any(value[1] for value in fingerprints.values())
                        or any(token in str([arguments, resolved]) for token in ("__DATE__", "__TIME__", "__TIMESTAMP__"))
                        else None,
                    },
                    {path: value[0] for path, value in fingerprints.items()},
                ),
                "dependencies": dependencies,
                "digests": {path: value[0] for path, value in fingerprints.items()},
            },
        }
    retained = policy.changed & frozenset(entry.get("lintmax-cache", {}).get("dependencies", policy.changed))
    cached = context_directory(
        entry,
        "preprocess",
        entry["arguments"][0],
        {
            "root": str(root),
            "modeled_macros": sorted(policy.modeled_macros),
            "changed": sorted(retained),
            "parser": parser_identity(),
        },
    )
    if cached is None:
        return cppcheck_source(root, entry, folder, canonical, policy=policy)
    with locked(cached):
        saved: dict[str, Any] | None = read_result(cached)
        hit = saved is not None
        if saved is None:
            prepared = cppcheck_source(root, entry, cached, canonical, policy=policy)
            validate_inputs(entry)
            saved = {"entry": prepared, "source": file_digest(Path(prepared["file"]))}
            write_result(cached, saved)
        if file_digest(Path(saved["entry"]["file"])) != saved["source"]:
            msg = f"corrupt cached preprocessing: {cached}"
            raise Failure(msg)
        folder.mkdir(exist_ok=True)
        (folder / "sources.json").write_bytes((cached / "sources.json").read_bytes())
        (folder / "cache.json").write_text(json.dumps({"hit": hit}))
        return {**saved["entry"], "lintmax-cache": entry["lintmax-cache"]}
