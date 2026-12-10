from __future__ import annotations

import importlib.metadata
import json
import os
import shutil
import sys
import time
from pathlib import Path

from .process import Failure, require


def self_update() -> None:
    metadata = importlib.metadata.distribution("lintmax-cpp")
    origin_text = metadata.read_text("direct_url.json")
    if origin_text is None:
        raise Failure("self-update requires Git install: uv tool install --force git+https://github.com/1qh/lintmax-cpp")
    origin = json.loads(origin_text)
    if origin.get("url", "").startswith("file:") and "dir_info" in origin:
        return
    if origin.get("url", "").removesuffix(".git") != "https://github.com/1qh/lintmax-cpp" or "vcs_info" not in origin:
        raise Failure("unknown self-update source; install git+https://github.com/1qh/lintmax-cpp")
    cache = Path.home() / ".cache/lintmax-cpp"
    cache.mkdir(parents=True, exist_ok=True)
    stamp = cache / "self-update"
    if stamp.exists() and time.time() - stamp.stat().st_mtime < 86400:
        return
    uv = shutil.which("uv")
    if not uv:
        raise Failure("self-update requires uv on PATH")
    before = origin["vcs_info"]["commit_id"]
    require([uv, "tool", "install", "--force", "--upgrade", "git+https://github.com/1qh/lintmax-cpp"], cache, timeout=600)
    updated = importlib.metadata.distribution("lintmax-cpp").read_text("direct_url.json")
    if updated is None:
        raise Failure("self-update lost Git provenance")
    after = json.loads(updated)["vcs_info"]["commit_id"]
    stamp.write_text(str(after) + "\n")
    if after != before:
        os.execv(sys.executable, [sys.executable, "-m", "lintmax_cpp.cli", *sys.argv[1:]])
