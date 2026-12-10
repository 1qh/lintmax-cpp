from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path


class Failure(RuntimeError):
    pass


def run(args: list[str], cwd: Path, data: str | None = None, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(args, cwd=cwd, input=data, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as error:
        raise Failure(f"{args[0]}: timeout after {timeout}s; analysis incomplete") from error
    except OSError as error:
        raise Failure(f"{args[0]}: {error}") from error


def require(args: list[str], cwd: Path, data: str | None = None, timeout: int = 600) -> str:
    result = run(args, cwd, data, timeout)
    if result.returncode:
        with tempfile.NamedTemporaryFile(mode="w", prefix="lintmax-cpp-failure-", suffix=".log", delete=False) as artifact:
            artifact.write(f"cwd: {cwd}\nargs: {args!r}\n{result.stdout}{result.stderr}")
        output = (result.stdout + result.stderr).splitlines()
        summary = "\n".join(line[:300] for line in output[-5:])
        raise Failure(f"{args[0]}: exit {result.returncode}; {len(args) - 1} arguments; log: {artifact.name}\n{summary}")
    return result.stdout
