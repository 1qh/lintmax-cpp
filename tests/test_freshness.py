from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

import pytest

import lintmax_cpp
from lintmax_cpp.process import WORK, Failure
from lintmax_cpp.toolchain import FORMULAE, TOOLS, ensure_latest

TOOL_FORMULAE = {
    "clang-tidy": "llvm",
    "clang-format": "llvm",
    "clangd": "llvm",
    "pp-trace": "llvm",
    "cppcheck": "cppcheck",
    "include-what-you-use": "include-what-you-use",
    "uncrustify": "uncrustify",
}


class InstallerFixture:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.versions = dict.fromkeys(FORMULAE, "1.0.0")
        self.upstream = dict(self.versions)
        self.inventory = root / "inventory.json"
        self.inventory.write_text(json.dumps(self.versions))
        self.calls: list[list[str]] = []
        self.tools = {name: str(root / name) for name in TOOLS}
        self.stderr = io.StringIO()

    def command(self, args: list[str], _cwd: Path, *, timeout: int = 600) -> str:
        assert timeout > 0
        self.calls.append(args)
        if args[1] == "info":
            installed = json.loads(self.inventory.read_text())
            return json.dumps({
                "formulae": [
                    {"name": name, "versions": {"stable": version}, "installed": [{"version": installed[name]}]}
                    for name, version in self.versions.items()
                ],
            })
        if args[1] == "--prefix":
            return str(self.root)
        if args[1] == "--version":
            return f"{Path(args[0]).name} {self.versions['qtdeclarative']}"
        assert args[1] in {"update", "install", "upgrade"}
        return ""

    def identity(self, tool: str, _executable: str) -> tuple[str, str]:
        version = self.versions[TOOL_FORMULAE[tool]]
        return version, f"{tool} {version} based on clang version {self.versions['llvm']}"

    def run(self) -> dict[str, str]:
        with (
            patch("lintmax_cpp.toolchain.WORK", self.root),
            patch("lintmax_cpp.toolchain.shutil.which", return_value="/fixture/brew"),
            patch("lintmax_cpp.toolchain.require", side_effect=self.command),
            patch("lintmax_cpp.toolchain.latest", return_value=self.upstream),
            patch("lintmax_cpp.toolchain.resolve_tools", return_value=self.tools),
            patch("lintmax_cpp.toolchain.binary_identity", side_effect=self.identity),
            redirect_stderr(self.stderr),
        ):
            return ensure_latest()


class FreshnessTests(unittest.TestCase):
    def test_upstream_ahead_of_installer_is_information(self) -> None:
        for formula in FORMULAE:
            with (
                self.subTest(formula=formula),
                tempfile.TemporaryDirectory(prefix="installer-lag-", dir=WORK) as temporary,
            ):
                fixture = InstallerFixture(Path(temporary))
                fixture.upstream[formula] = "1.0.1"
                assert fixture.run() == fixture.tools
                assert fixture.stderr.getvalue() == (
                    f"lintmax-cpp: info: Homebrew release lag: {formula} installer 1.0.0; upstream 1.0.1\n"
                )
                fixture.calls.clear()
                fixture.stderr.seek(0)
                fixture.stderr.truncate()
                assert fixture.run() == fixture.tools
                assert not any(args[1] in {"update", "install", "upgrade"} for args in fixture.calls)
                assert len(fixture.stderr.getvalue().splitlines()) == 1

    def test_new_installer_version_requires_upgrade(self) -> None:
        for formula in FORMULAE:
            with (
                self.subTest(formula=formula),
                tempfile.TemporaryDirectory(prefix="installer-drift-", dir=WORK) as temporary,
            ):
                fixture = InstallerFixture(Path(temporary))
                assert fixture.run() == fixture.tools
                fixture.versions[formula] = "1.0.1"
                fixture.upstream[formula] = "1.0.1"
                saved = fixture.root / "inventory.saved"
                fixture.inventory.write_text(json.dumps(fixture.versions))
                shutil.copyfile(fixture.inventory, saved)
                stale = {**fixture.versions, formula: "1.0.0"}
                fixture.inventory.write_text(json.dumps(stale))
                fixture.calls.clear()
                try:
                    with pytest.raises(Failure, match=f"{formula}: require newest stable 1.0.1"):
                        fixture.run()
                    assert [args[1] for args in fixture.calls if args[1] in {"update", "install", "upgrade"}] == [
                        "update",
                        "install",
                        "upgrade",
                    ]
                finally:
                    shutil.copyfile(saved, fixture.inventory)
                assert fixture.run() == fixture.tools

    @staticmethod
    def test_all_installer_lags_share_one_info_line() -> None:
        with tempfile.TemporaryDirectory(prefix="installer-lags-", dir=WORK) as temporary:
            fixture = InstallerFixture(Path(temporary))
            fixture.upstream = dict.fromkeys(FORMULAE, "1.0.1")
            assert fixture.run() == fixture.tools
            lines = fixture.stderr.getvalue().splitlines()
            assert len(lines) == 1
            for formula in FORMULAE:
                assert f"{formula} installer 1.0.0; upstream 1.0.1" in lines[0]

    @staticmethod
    def test_installer_ahead_of_upstream_has_no_lag() -> None:
        with tempfile.TemporaryDirectory(prefix="installer-ahead-", dir=WORK) as temporary:
            fixture = InstallerFixture(Path(temporary))
            fixture.upstream = dict.fromkeys(FORMULAE, "0.9.9")
            assert fixture.run() == fixture.tools
            assert not fixture.stderr.getvalue()

    @staticmethod
    def test_incomplete_installer_inventory_fails_with_fresh_stamp() -> None:
        with tempfile.TemporaryDirectory(prefix="installer-incomplete-", dir=WORK) as temporary:
            fixture = InstallerFixture(Path(temporary))
            assert fixture.run() == fixture.tools
            fixture.versions.pop("llvm")
            with pytest.raises(Failure, match="Homebrew stable inventory incomplete or invalid"):
                fixture.run()


class FreshnessMutationTests(unittest.TestCase):
    def test_installer_contract_rejects_source_mutations(self) -> None:
        cases = [
            (
                "expected = installer_versions(inventory)",
                "expected = latest()",
                "test_upstream_ahead_of_installer_is_information",
                "require newest stable 1.0.1",
            ),
            (
                "verify_packages(inventory, expected)",
                "None",
                "test_new_installer_version_requires_upgrade",
                "DID NOT RAISE",
            ),
            (
                "or installer_versions(inventory) != expected",
                "or False",
                "test_new_installer_version_requires_upgrade",
                "Regex pattern did not match",
            ),
            (
                "if lag:",
                "if False:",
                "test_all_installer_lags_share_one_info_line",
                "AssertionError",
            ),
            (
                'tuple(map(int, upstream[name].split("."))) >',
                'tuple(map(int, upstream[name].split("."))) !=',
                "test_installer_ahead_of_upstream_has_no_lag",
                "AssertionError",
            ),
        ]
        for before, after, test, diagnostic in cases:
            with self.subTest(test=test):
                self.assert_mutation((before, after, test, diagnostic))

    @staticmethod
    def assert_mutation(case: tuple[str, str, str, str]) -> None:
        before, after, test, diagnostic = case
        artifacts = Path(tempfile.mkdtemp(prefix="freshness-controls-", dir=WORK))
        with tempfile.TemporaryDirectory(prefix="freshness-source-", dir=WORK) as temporary:
            source = Path(temporary) / "lintmax_cpp"
            shutil.copytree(Path(lintmax_cpp.__file__).parent, source, ignore=shutil.ignore_patterns("__pycache__"))
            path = source / "toolchain.py"
            saved = Path(temporary) / "toolchain.saved"
            shutil.copyfile(path, saved)
            assert path.read_text().count(before) == 1
            path.write_text(path.read_text().replace(before, after))
            statuses = []
            for phase in ("red", "restored"):
                if phase == "restored":
                    shutil.copyfile(saved, path)
                    shutil.rmtree(source / "__pycache__", ignore_errors=True)
                log = artifacts / f"{phase}.log"
                with log.open("w") as output:
                    result = subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "unittest",
                            "discover",
                            "-s",
                            "tests",
                            "-p",
                            "test_freshness.py",
                            "-k",
                            test,
                            "-v",
                        ],
                        cwd=Path(__file__).resolve().parents[1],
                        env=dict(os.environ, PYTHONPATH=temporary),
                        stdout=output,
                        stderr=subprocess.STDOUT,
                        timeout=60,
                        check=False,
                    )
                statuses.append(result.returncode)
                text = log.read_text()
                assert "Ran 1 test in " in text
                assert "skipped" not in text.lower()
                if phase == "red":
                    assert diagnostic in text, str(log)
                else:
                    assert text.endswith("\nOK\n"), str(log)
            (artifacts / "verdict.json").write_text(json.dumps({"red": statuses[0], "restored": statuses[1]}))
            assert statuses == [1, 0]
            sys.stdout.write(f"Freshness guard {test}: planted defect red; restoration by copy green\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
