from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from .cache import file_digest, locked, read_result, write_result
from .process import Failure
from .toolchain import fetch
from .trace_tool import source_commit

if TYPE_CHECKING:
    from pathlib import Path

SOURCE_FILES = ("Driver.cpp", "LICENSE.TXT")
ANCHORS = (
    "static void appendOneArg(",
    "\nbool Driver::readConfigFile(",
    "Compilation *Driver::BuildCompilation(",
    "  // Check for working directory option before accessing any files",
)


def source_inventory(directory: Path) -> dict[str, str]:
    try:
        return {name: file_digest(directory / name) for name in SOURCE_FILES}
    except OSError as error:
        msg = f"LLVM config reader source missing: {error}"
        raise Failure(msg) from error


def driver_sources(root: Path, version: str) -> tuple[Path, dict[str, Any]]:
    directory = root / "sources" / version
    directory.mkdir(parents=True, exist_ok=True)
    with locked(directory):
        saved = read_result(directory)
        if saved is None:
            commit = source_commit(version)
            for name in SOURCE_FILES:
                relative = "clang/lib/Driver/Driver.cpp" if name == "Driver.cpp" else name
                text = fetch(f"https://raw.githubusercontent.com/llvm/llvm-project/{commit}/{relative}", as_text=True)
                if not isinstance(text, str) or not text:
                    msg = f"invalid LLVM config reader source: {relative}"
                    raise Failure(msg)
                (directory / name).write_text(text, encoding="utf-8")
            saved = {"version": version, "commit": commit, "sources": source_inventory(directory)}
            write_result(directory, saved)
        if saved.get("version") != version or saved.get("sources") != source_inventory(directory):
            msg = "LLVM config reader source checksum or version mismatch"
            raise Failure(msg)
        commit = saved.get("commit")
        if not isinstance(commit, str) or re.fullmatch(r"[0-9a-f]{40}", commit) is None:
            msg = "LLVM config reader cached source commit invalid"
            raise Failure(msg)
    return directory, saved


def driver_prefix(source: str) -> str:
    if any(source.count(anchor) != 1 for anchor in ANCHORS):
        msg = "LLVM config reader prefix recipe changed"
        raise Failure(msg)
    copy_start, copy_end, body_start, body_end = (source.index(anchor) for anchor in ANCHORS)
    if not copy_start < copy_end < body_start < body_end:
        msg = "LLVM config reader source anchors reordered"
        raise Failure(msg)
    return (
        "// Part of the LLVM Project, under the Apache License v2.0 with LLVM Exceptions.\n"
        "// SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception\n"
        "static std::unique_ptr<InputArgList> config_arguments;\n"
        "namespace clang::driver {\n"
        + source[copy_start:copy_end]
        + source[body_start:body_end]
        + "  config_arguments = std::make_unique<InputArgList>(std::move(Args));\n"
        "  return nullptr;\n}\n}\n"
    )


def adapted_source(source: str, vendor: Path) -> str:
    anchor = "using namespace llvm::opt;\n"
    before = "  std::unique_ptr<clang::driver::Compilation> compilation(driver.BuildCompilation(arguments));"
    if source.count(anchor) != 1 or source.count(before) != 1:
        msg = "LLVM config reader integration recipe changed"
        raise Failure(msg)
    rendered = source.replace(anchor, anchor + driver_prefix(vendor.read_text(encoding="utf-8")))
    rendered = rendered.replace(
        before,
        "  driver.BuildCompilation(arguments);\n  auto compilation = std::move(config_arguments);",
    )
    rendered = rendered.replace("compilation->getInputArgs()", "*compilation")
    return '#include "llvm/Support/PrettyStackTrace.h"\n' + rendered
