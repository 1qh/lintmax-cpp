from __future__ import annotations

import subprocess
from pathlib import Path


class Failure(RuntimeError):
    pass


def run(args: list[str], cwd: Path, data: str | None = None, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(args, cwd=cwd, input=data, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Failure(f"{args[0]}: {error}") from error


def require(args: list[str], cwd: Path, data: str | None = None, timeout: int = 600) -> str:
    result = run(args, cwd, data, timeout)
    if result.returncode:
        raise Failure(f"{' '.join(args)}: exit {result.returncode}\n{result.stdout}{result.stderr}")
    return result.stdout
