from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import TypedDict

SOURCE_ROOT = Path(__file__).resolve().parents[2]
WORK = Path(
    os.environ.get(
        "LINTMAX_CPP_WORK",
        str(SOURCE_ROOT / ".work" if (SOURCE_ROOT / "pyproject.toml").is_file() else Path.cwd() / ".work"),
    ),
).resolve()
WORK.mkdir(parents=True, exist_ok=True)
TEMP = WORK / "tmp"
TEMP.mkdir(exist_ok=True)
tempfile.tempdir = str(TEMP)
os.environ.update({name: str(tempfile.tempdir) for name in ("TMPDIR", "TEMP", "TMP")})
MAX_FAILURE_LENGTH = 1800
COMPILER_ENVIRONMENT = frozenset({
    "CPATH",
    "C_INCLUDE_PATH",
    "CPLUS_INCLUDE_PATH",
    "OBJC_INCLUDE_PATH",
    "OBJCPLUS_INCLUDE_PATH",
    "CCC_OVERRIDE_OPTIONS",
})


class RequireOptions(TypedDict, total=False):
    data: str | None
    timeout: int


class FailureError(RuntimeError):
    def __init__(self, message: str) -> None:
        if len(message) > MAX_FAILURE_LENGTH:
            with tempfile.NamedTemporaryFile(
                encoding="utf-8",
                mode="w",
                prefix="failure-",
                suffix=".log",
                dir=WORK,
                delete=False,
            ) as artifact:
                artifact.write(message)
            lines = message.splitlines()
            message = "\n".join(line[:250] for line in lines[:5]) + f"\nfull output: {artifact.name}"
        super().__init__(message)


Failure = FailureError


def run(
    args: list[str],
    cwd: Path,
    data: str | None = None,
    timeout: int = 600,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args,
            cwd=cwd,
            input=data,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired as error:
        with tempfile.NamedTemporaryFile(
            encoding="utf-8",
            mode="w",
            prefix="timeout-",
            suffix=".log",
            dir=WORK,
            delete=False,
        ) as artifact:
            artifact.write(f"cwd: {cwd}\nargs: {args!r}\n")
            for output in (error.stdout, error.stderr):
                if output is not None:
                    artifact.write(output.decode(errors="replace"))
        msg = f"{args[0]}: timeout after {timeout}s; analysis incomplete; log: {artifact.name}"
        raise Failure(msg) from error
    except OSError as error:
        msg = f"{args[0]}: {error}"
        raise Failure(msg) from error


def require(
    args: list[str],
    cwd: Path,
    data: str | None = None,
    timeout: int = 600,
    env: dict[str, str] | None = None,
) -> str:
    result = run(args, cwd, data, timeout, env)
    if result.returncode:
        with tempfile.NamedTemporaryFile(
            encoding="utf-8",
            mode="w",
            prefix="lintmax-cpp-failure-",
            suffix=".log",
            dir=WORK,
            delete=False,
        ) as artifact:
            artifact.write(f"cwd: {cwd}\nargs: {args!r}\n{result.stdout}{result.stderr}")
        output = (result.stdout + result.stderr).splitlines()
        summary = "\n".join(line[:300] for line in output[-5:])
        msg = f"{args[0]}: exit {result.returncode}; {len(args) - 1} arguments; log: {artifact.name}\n{summary}"
        raise Failure(msg)
    return result.stdout


def compiler_run(
    args: list[str],
    cwd: Path,
    data: str | None = None,
    timeout: int = 600,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return run(args, cwd, data, timeout, env=compiler_environment(env))


def compiler_environment(env: dict[str, str] | None = None) -> dict[str, str]:
    return {
        name: value for name, value in (os.environ if env is None else env).items() if name not in COMPILER_ENVIRONMENT
    }


def compiler_require(args: list[str], cwd: Path, data: str | None = None, timeout: int = 600) -> str:
    return require(args, cwd, data, timeout, env=compiler_environment())
