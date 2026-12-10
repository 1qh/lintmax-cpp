from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[2]
WORK = Path(os.environ.get('LINTMAX_CPP_WORK', str(SOURCE_ROOT / '.work' if (SOURCE_ROOT / 'pyproject.toml').is_file() else Path.cwd() / '.work'))).resolve()
WORK.mkdir(parents=True, exist_ok=True)
TEMP = WORK / 'tmp'
TEMP.mkdir(exist_ok=True)
tempfile.tempdir = str(TEMP)
os.environ.update({name: str(TEMP) for name in ('TMPDIR', 'TEMP', 'TMP')})


class Failure(RuntimeError):
    def __init__(self, message: str) -> None:
        if len(message) > 1800:
            with tempfile.NamedTemporaryFile(mode='w', prefix='failure-', suffix='.log', dir=WORK, delete=False) as artifact:
                artifact.write(message)
            lines = message.splitlines()
            message = '\n'.join(line[:250] for line in lines[:5]) + f'\nfull output: {artifact.name}'
        super().__init__(message)


def run(args: list[str], cwd: Path, data: str | None = None, timeout: int = 600, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(args, cwd=cwd, input=data, capture_output=True, text=True, timeout=timeout, check=False, env=env)
    except subprocess.TimeoutExpired as error:
        with tempfile.NamedTemporaryFile(mode='w', prefix='timeout-', suffix='.log', dir=WORK, delete=False) as artifact:
            artifact.write(f'cwd: {cwd}\nargs: {args!r}\n')
            for output in (error.stdout, error.stderr):
                if output:
                    artifact.write(output.decode(errors='replace') if isinstance(output, bytes) else output)
        raise Failure(f"{args[0]}: timeout after {timeout}s; analysis incomplete; log: {artifact.name}") from error
    except OSError as error:
        raise Failure(f"{args[0]}: {error}") from error


def require(args: list[str], cwd: Path, data: str | None = None, timeout: int = 600) -> str:
    result = run(args, cwd, data, timeout)
    if result.returncode:
        with tempfile.NamedTemporaryFile(mode="w", prefix="lintmax-cpp-failure-", suffix=".log", dir=WORK, delete=False) as artifact:
            artifact.write(f"cwd: {cwd}\nargs: {args!r}\n{result.stdout}{result.stderr}")
        output = (result.stdout + result.stderr).splitlines()
        summary = "\n".join(line[:300] for line in output[-5:])
        raise Failure(f"{args[0]}: exit {result.returncode}; {len(args) - 1} arguments; log: {artifact.name}\n{summary}")
    return result.stdout
