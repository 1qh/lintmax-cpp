from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import lintmax_cpp
from lintmax_cpp.process import WORK

ROOT = Path(__file__).resolve().parents[1]


class ProgressMutationTests(unittest.TestCase):
    def test_progress_guards_detect_defects(self) -> None:
        artifacts = Path(tempfile.mkdtemp(prefix="progress-controls-", dir=WORK))
        legacy = (
            "return subprocess.run(args, cwd=cwd, input=data, capture_output=True, "
            "text=True, timeout=timeout, check=False, env=env)"
        )
        cases = {
            "new-capacity": (
                "extra_capacity/helpers.py",
                "",
                "import math\ndef workers(cpus, busy):\n    return math.floor(cpus * (1 - busy / 100)) - 1\n",
                "test_native_capacity_rejects_rounded_products",
            ),
            "capacity": (
                "progress.py",
                "cpus * (PERCENT - busy) / PERCENT",
                "cpus * (1 - busy / PERCENT)",
                "test_retry_admission_reserves_one_core",
            ),
            "completion": (
                "process.py",
                "if not progress.expired() or child.poll() is not None:",
                "if not progress.expired():",
                "test_completed_child_wins_timeout_race",
            ),
            "requeue": (
                "process.py",
                "retry = progress.runnable and not admitted()",
                "retry = False",
                "test_starved_child_requeues_after_admission",
            ),
            "starvation": (
                "process.py",
                "return progress_run(args, cwd, data, timeout, env)",
                legacy,
                "test_starved_child_requeues_after_admission",
            ),
            "cpu-progress": (
                "progress.py",
                "if total > self.total:",
                "if False:",
                "test_cpu_progress_renews_deadline",
            ),
            "descendant-progress": (
                "progress.py",
                "[self.process, *self.process.children(recursive=True)]",
                "[self.process]",
                "test_exited_descendant_cpu_is_retained",
            ),
            "hang-reason": (
                "process.py",
                "no CPU progress; timeout after",
                "timeout after",
                "test_sleep_is_named_hang_after_busy_host_clears",
            ),
        }
        results = []
        for name, (module, before, after, test) in cases.items():
            with self.subTest(control=name), tempfile.TemporaryDirectory(prefix="progress-source-", dir=WORK) as folder:
                source = Path(folder) / "lintmax_cpp"
                shutil.copytree(Path(lintmax_cpp.__file__).parent, source, ignore=shutil.ignore_patterns("__pycache__"))
                path = source / module
                if name == "new-capacity":
                    path.parent.mkdir(parents=True)
                    path.write_text("")
                original = path.read_text()
                assert original.count(before) == 1
                saved = Path(folder) / "source.saved"
                shutil.copyfile(path, saved)
                path.write_text(original.replace(before, after, 1))
                statuses = []
                for phase in ("red", "restored"):
                    if phase == "restored":
                        shutil.copyfile(saved, path)
                    shutil.rmtree(source / "__pycache__", ignore_errors=True)
                    log = artifacts / f"{name}-{phase}.log"
                    with log.open("w") as output:
                        result = subprocess.run(
                            [
                                sys.executable,
                                "-m",
                                "unittest",
                                "discover",
                                "-s",
                                str(ROOT / "tests"),
                                "-p",
                                "test_parallel.py"
                                if name == "new-capacity"
                                else "test_progress.py"
                                if name in {"capacity", "completion", "cpu-progress", "descendant-progress"}
                                else "test_process.py",
                                "-k",
                                test,
                                "-v",
                            ],
                            cwd=ROOT,
                            env=dict(os.environ, PYTHONPATH=folder),
                            stdout=output,
                            stderr=subprocess.STDOUT,
                            timeout=30,
                            check=False,
                        )
                    text = log.read_text()
                    assert "Ran 1 test" in text, log
                    assert "skipped" not in text, log
                    statuses.append(result.returncode)
                    if phase == "red":
                        assert result.returncode != 0, log
                    else:
                        assert result.returncode == 0, log
                        assert text.endswith("\nOK\n"), log
                results.append({"control": name, "red": statuses[0], "restored": statuses[1]})
        (artifacts / "verdict.json").write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
