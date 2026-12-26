from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from contextvars import ContextVar
from pathlib import Path
from typing import TypedDict

import psutil

from .progress import CpuProgress, admitted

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
EVIDENCE: ContextVar[Path | None] = ContextVar("evidence", default=None)
COMPILER_ENVIRONMENT = frozenset({
    "AI_AGENT",
    "BOOK_PY",
    "CLAUDECODE",
    "CPATH",
    "C_INCLUDE_PATH",
    "CPLUS_INCLUDE_PATH",
    "OBJC_INCLUDE_PATH",
    "OBJCPLUS_INCLUDE_PATH",
    "CCC_OVERRIDE_OPTIONS",
    "VIRTUAL_ENV",
    "VIRTUAL_ENV_PROMPT",
    "PYTHONHOME",
    "PYTHONPATH",
})
COMPILER_RUNTIME_PREFIXES = ("UV_", "CODEX_", "CLAUDE_", "ZELLIJ_")


class RequireOptions(TypedDict, total=False):
    data: str | None
    timeout: int


def evidence_directory(directory: Path) -> Path:
    destination = EVIDENCE.get()
    if destination is None:
        return directory
    destination.mkdir(parents=True, exist_ok=True)
    return destination


class FailureError(RuntimeError):
    def __init__(self, message: str) -> None:
        if len(message) > MAX_FAILURE_LENGTH:
            with tempfile.NamedTemporaryFile(
                encoding="utf-8",
                mode="w",
                prefix="failure-",
                suffix=".log",
                dir=evidence_directory(WORK),
                delete=False,
            ) as artifact:
                artifact.write(message)
            lines = message.splitlines()
            message = "\n".join(line[:250] for line in lines[:5]) + f"\nfull output: {artifact.name}"
        super().__init__(message)


Failure = FailureError


def kill_tree(child: subprocess.Popen[str]) -> None:
    try:
        descendants = psutil.Process(child.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        descendants = []
    for descendant in reversed(descendants):
        try:
            descendant.kill()
        except psutil.NoSuchProcess:
            continue
    child.kill()


def run(
    args: list[str],
    cwd: Path,
    data: str | None = None,
    timeout: int = 600,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return progress_run(args, cwd, data, timeout, env)
    except subprocess.TimeoutExpired as error:
        with tempfile.NamedTemporaryFile(
            encoding="utf-8",
            mode="w",
            prefix="timeout-",
            suffix=".log",
            dir=evidence_directory(WORK),
            delete=False,
        ) as artifact:
            artifact.write(f"cwd: {cwd}\nargs: {args!r}\n")
            for output in (error.stdout, error.stderr):
                if output is not None:
                    artifact.write(output.decode(errors="replace"))
        msg = f"{args[0]}: no CPU progress; timeout after {timeout}s; analysis incomplete; log: {artifact.name}"
        raise Failure(msg) from error
    except (OSError, psutil.Error, ValueError) as error:
        msg = f"{args[0]}: {error}; cwd: {cwd}; args: {args!r}"
        raise Failure(msg) from error


def communicate_progress(
    child: subprocess.Popen[str],
    args: list[str],
    data: str | None,
    timeout: int,
) -> subprocess.CompletedProcess[str] | None:
    progress = CpuProgress(psutil.Process(child.pid), timeout)
    pending = data
    while True:
        try:
            stdout, stderr = child.communicate(pending, timeout=min(1, timeout / 4))
            return subprocess.CompletedProcess(args, child.returncode, stdout, stderr)
        except subprocess.TimeoutExpired:
            pending = None
            if not progress.expired() or child.poll() is not None:
                continue
            retry = progress.runnable and not admitted()
            kill_tree(child)
            stdout, stderr = child.communicate()
            if not retry:
                raise subprocess.TimeoutExpired(args, timeout, stdout.encode(), stderr.encode()) from None
            return None


def progress_run(
    args: list[str],
    cwd: Path,
    data: str | None,
    timeout: int,
    env: dict[str, str] | None,
) -> subprocess.CompletedProcess[str]:
    if timeout <= 0:
        msg = "CPU progress window must be positive"
        raise ValueError(msg)
    while True:
        with subprocess.Popen(
            args,
            cwd=cwd,
            stdin=subprocess.PIPE if data is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        ) as child:
            try:
                result = communicate_progress(child, args, data, timeout)
                if result is not None:
                    return result
            finally:
                if child.poll() is None:
                    kill_tree(child)
                    child.communicate()
        while not admitted():
            time.sleep(0.1)


def command_log(result: subprocess.CompletedProcess[str], cwd: Path) -> Path:
    with tempfile.NamedTemporaryFile(
        encoding="utf-8",
        mode="w",
        prefix="lintmax-cpp-failure-",
        suffix=".log",
        dir=evidence_directory(WORK),
        delete=False,
    ) as artifact:
        artifact.write(f"cwd: {cwd}\nargs: {result.args!r}\n{result.stdout}{result.stderr}")
    return Path(artifact.name)


def checked_output(result: subprocess.CompletedProcess[str], cwd: Path) -> str:
    if result.returncode:
        args = result.args
        log = command_log(result, cwd)
        output = (result.stdout + result.stderr).splitlines()
        summary = "\n".join(line[:300] for line in output[-5:])
        msg = f"{args[0]}: exit {result.returncode}; {len(args) - 1} arguments; log: {log}\n{summary}"
        raise Failure(msg)
    return result.stdout


def require(
    args: list[str],
    cwd: Path,
    data: str | None = None,
    timeout: int = 600,
    env: dict[str, str] | None = None,
) -> str:
    return checked_output(run(args, cwd, data, timeout, env), cwd)


def compiler_run(
    args: list[str],
    cwd: Path,
    data: str | None = None,
    timeout: int = 600,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return run(args, cwd, data, timeout, env=compiler_environment(env))


def native_path(path: str) -> str:
    excluded = {(Path(sys.prefix) / name).resolve() for name in ("bin", "Scripts")}
    return os.pathsep.join(
        part
        for part in path.split(os.pathsep)
        if not part or not Path(part).is_absolute() or Path(part).resolve() not in excluded
    )


def compiler_environment(env: dict[str, str] | None = None) -> dict[str, str]:
    environment = {
        name: value
        for name, value in (os.environ if env is None else env).items()
        if name not in COMPILER_ENVIRONMENT and not name.startswith(COMPILER_RUNTIME_PREFIXES)
    }
    if "PATH" in environment:
        environment["PATH"] = native_path(environment["PATH"])
    environment["TMPDIR"] = str(WORK)
    return environment


def compiler_require(args: list[str], cwd: Path, data: str | None = None, timeout: int = 600) -> str:
    return require(args, cwd, data, timeout, env=compiler_environment())
