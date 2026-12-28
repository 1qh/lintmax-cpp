from __future__ import annotations

import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from lintmax_cpp.engine import tidy
from lintmax_cpp.process import WORK, require
from lintmax_cpp.scope import Scope


class TidyConcurrencyTests(unittest.TestCase):
    @staticmethod
    def test_refill_before_slow_unit_finishes() -> None:
        llvm = Path(require(["brew", "--prefix", "llvm"], WORK).strip())
        executable = str(llvm / "bin" / "clang-tidy")
        workers = 3
        count = 9
        lock = threading.Lock()
        children: list[subprocess.Popen[str]] = []
        peak = 0
        started = time.monotonic()
        intervals: dict[int, tuple[float, float]] = {}

        def execute(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
            nonlocal peak
            index = int(Path(args[1]).stem)
            config = next(arg for arg in args if arg.startswith("--config="))
            command = ["--config-file=/dev/stdin" if arg == config else arg for arg in args]
            with subprocess.Popen(
                command,
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ) as child:
                with lock:
                    children.append(child)
                    peak = max(peak, sum(process.poll() is None for process in children))
                    begin = time.monotonic() - started
                time.sleep(1.0 if index == 0 else 0.12)
                stdout, stderr = child.communicate(config.removeprefix("--config="), timeout=30)
                intervals[index] = (begin, time.monotonic() - started)
                return subprocess.CompletedProcess(args, child.returncode, stdout, stderr)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            entries = []
            for index in range(count):
                path = root / f"{index}.cpp"
                path.write_text("auto main() -> int { return 0; }\n")
                entries.append({"file": str(path), "directory": folder, "arguments": ["clang++", str(path)]})
            scope = Scope(root, {f"{index}.cpp": None for index in range(count)}, None)
            completed: set[int] = set()
            with (
                patch("lintmax_cpp.parallel.os.cpu_count", return_value=workers + 1),
                patch("lintmax_cpp.parallel.psutil.cpu_percent", return_value=0),
                patch("lintmax_cpp.engine.run", side_effect=execute),
            ):
                findings = tidy(scope, entries, {"clang-tidy": executable}, root, fix=False, completed=completed)
            assert not findings, findings[:1]
            assert completed == set(range(count))
        sys.stdout.write(
            f"peak={peak} elapsed={time.monotonic() - started:.3f}s "
            f"refill={intervals[workers][0]:.3f}s slow_end={intervals[0][1]:.3f}s\n",
        )
        assert peak == workers
        assert intervals[workers][0] < intervals[0][1], "idle worker waited for slow unit"
