from __future__ import annotations

import importlib.metadata
import json
import shutil
import sys
import time
from pathlib import Path

from .process import WORK, Failure, require, run

REFRESH_SECONDS = 86400


def self_update() -> None:
    metadata = importlib.metadata.distribution("lintmax-cpp")
    origin_text = metadata.read_text("direct_url.json")
    if origin_text is None:
        msg = "self-update requires Git install: uv tool install --force git+https://github.com/1qh/lintmax-cpp"
        raise Failure(msg)
    origin = json.loads(origin_text)
    if origin.get("url", "").startswith("file:") and "dir_info" in origin:
        return
    if origin.get("url", "").removesuffix(".git") != "https://github.com/1qh/lintmax-cpp" or "vcs_info" not in origin:
        msg = "unknown self-update source; install git+https://github.com/1qh/lintmax-cpp"
        raise Failure(msg)
    cache = WORK / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    stamp = cache / "self-update"
    if stamp.exists() and time.time() - stamp.stat().st_mtime < REFRESH_SECONDS:
        return
    uv = shutil.which("uv")
    if uv is None:
        msg = "self-update requires uv on PATH"
        raise Failure(msg)
    before = origin["vcs_info"]["commit_id"]
    require([uv, "tool", "install", "--force", "--upgrade", "git+https://github.com/1qh/lintmax-cpp"], cache, timeout=600)
    updated = importlib.metadata.distribution("lintmax-cpp").read_text("direct_url.json")
    if updated is None:
        msg = "self-update lost Git provenance"
        raise Failure(msg)
    after = json.loads(updated)["vcs_info"]["commit_id"]
    stamp.write_text(str(after) + "\n")
    if after != before:
        restarted = run([sys.executable, "-m", "lintmax_cpp.cli", *sys.argv[1:]], Path.cwd(), timeout=600)
        sys.stdout.write(restarted.stdout)
        sys.stderr.write(restarted.stderr)
        raise SystemExit(restarted.returncode)
