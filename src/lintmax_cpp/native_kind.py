from __future__ import annotations

from functools import cache

from .process import WORK, Failure
from .process import compiler_require as require


@cache
def native_command_kind(executable: str, identity: str) -> str:
    if not identity:
        msg = "missing compiler binary identity for command resolution"
        raise Failure(msg)
    version = require([executable, "--version"], WORK).lower()
    if "clang" in version or "llvm" in version:
        return "clang"
    if "gcc" in version or "free software foundation" in version:
        return "gcc"
    msg = f"unsupported compiler command resolution: {executable}: {version}"
    raise Failure(msg)
