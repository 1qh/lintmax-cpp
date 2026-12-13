from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import lintmax_cpp
from lintmax_cpp.process import WORK

ROOT = Path(__file__).resolve().parents[1]


class ParallelMutationTests(unittest.TestCase):
    def test_resource_guards_detect_source_mutations(self) -> None:
        artifacts = Path(tempfile.mkdtemp(prefix="resource-controls-", dir=WORK))
        native = ("test_engines.py", "test_real_native_concurrency_uses_shared_budget")
        cases = {
            "contexts": (
                "parallel.py",
                "Parallelism(1, idle, idle)",
                "Parallelism(1, 8, idle)",
                native,
                "native worker budget exceeded",
            ),
            "stages": (
                "gate.py",
                "max_workers=parallelism().stages",
                "max_workers=3",
                native,
                "native worker budget exceeded",
            ),
            "scanner": ("dependencies.py", "str(parallelism().scanner)", "'8'", native, "scanner worker budget exceeded"),
            "missing": (
                "parallel.py",
                'msg = "cannot determine the native CPU budget"\n        raise Failure(msg)',
                'msg = "cannot determine the native CPU budget"\n        cpus = 1',
                ("test_parallel.py", "test_missing_cpu_budget_fails"),
                "DID NOT RAISE",
            ),
            "newpool": (
                "new_native.py",
                "",
                ("from concurrent.futures import ThreadPoolExecutor as NativePool\npool = NativePool(max_workers=99)\n"),
                ("test_parallel.py", "test_native_pools_cannot_use_fixed_or_default_counts"),
                "fixed worker count bypasses shared budget",
            ),
            "checkout": (
                "engine.py",
                '"--shared", "--no-checkout", "--no-hardlinks"',
                '"--shared", "--no-hardlinks"',
                ("test_upstream.py", "test_upstream_style_red_restore_green"),
                "upstream clone must leave unrelated files unmaterialized",
            ),
            "style-probe": (
                "engine.py",
                "findings = []\n    had_diff = False\n",
                (
                    "findings = []\n    had_diff = False\n    require(['git', '--literal-pathspecs',"
                    " 'diff', '--name-only', '-z', '--', str(clone / '_lintmax_scope')], clone)\n"
                ),
                ("test_upstream.py", "test_upstream_style_red_restore_green"),
                "2 != 1",
            ),
        }
        results = []
        for name, (module, before, after, (test_file, test), diagnostic) in cases.items():
            with self.subTest(control=name), tempfile.TemporaryDirectory(prefix="resource-source-", dir=WORK) as temporary:
                source = Path(temporary) / "lintmax_cpp"
                shutil.copytree(Path(lintmax_cpp.__file__).parent, source, ignore=shutil.ignore_patterns("__pycache__"))
                path = source / module
                if name == "newpool":
                    path.write_text("")
                original = path.read_text()
                saved = Path(temporary) / "source.saved"
                shutil.copyfile(path, saved)
                if before:
                    assert original.count(before) == 1
                path.write_text(original.replace(before, after, 1) if before else after)
                environment = dict(os.environ, PYTHONPATH=temporary)
                command = [
                    sys.executable,
                    "-m",
                    "unittest",
                    "discover",
                    "-s",
                    str(ROOT / "tests"),
                    "-p",
                    test_file,
                    "-k",
                    test,
                    "-v",
                ]
                statuses = []
                outputs = []
                for phase in ("red", "restored"):
                    if phase == "restored":
                        shutil.copyfile(saved, path)
                        shutil.rmtree(source / "__pycache__", ignore_errors=True)
                    log = artifacts / f"{name}-{phase}.log"
                    with (
                        log.open("w") as output,
                        subprocess.Popen(
                            command,
                            cwd=ROOT,
                            env=environment,
                            stdout=output,
                            stderr=output,
                            process_group=0,
                        ) as child,
                    ):
                        try:
                            code = child.wait(timeout=600)
                        except subprocess.TimeoutExpired:
                            os.killpg(child.pid, signal.SIGKILL)
                            child.wait(timeout=10)
                            self.fail(f"{name}/{phase}: timeout after 600s; log: {log}")
                    statuses.append(code)
                    outputs.append(log.read_text())
                results.append({"control": name, "red_exit": statuses[0], "restored_exit": statuses[1]})
                (artifacts / "verdict.json").write_text(json.dumps(results, indent=2) + "\n")
                assert statuses == [1, 0], str(artifacts)
                failure = "Failed: DID NOT RAISE" if name == "missing" else "AssertionError:"
                assert failure in outputs[0], str(artifacts)
                assert diagnostic in outputs[0], str(artifacts)
                for output in outputs:
                    assert re.search(r"(?m)^Ran 1 test in ", output)
                    assert "skipped" not in output.lower()
                assert outputs[1].endswith("\nOK\n"), str(artifacts)
                sys.stdout.write(str(f"resource guard {name}: planted source defect red; copy restoration green") + "\n")
                sys.stdout.flush()
