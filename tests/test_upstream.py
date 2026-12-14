from __future__ import annotations

import hashlib
import http.client
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch
from urllib.parse import urljoin, urlsplit

import pytest
from test_engines import installed

from lintmax_cpp.engine import format_file, upstream_style
from lintmax_cpp.engine import require as style_require
from lintmax_cpp.gate import gate
from lintmax_cpp.process import Failure, require
from lintmax_cpp.process import run as run_child
from lintmax_cpp.scope import Scope

if TYPE_CHECKING:
    import subprocess

REVISION = "00acf424ebdc34d239ba2a86f6a483f7e0c60449"
SCRIPTS = {
    "checkcodestyle.cmake": "f9da6acc050a23fde8c4550a036d64618d1659dc9d36aac1a8865242d5c6cfb5",
    "download_tools.cmake": "0aaebf6a0a6dd46d5f6f20d84ee4f13605f7750b87726d85c0244fc27d1d0d69",
}


def _download(url: str, redirects: int = 0) -> bytes:
    parsed = urlsplit(url)
    assert parsed.scheme == "https", url
    assert redirects <= 5, url
    connection = http.client.HTTPSConnection(parsed.netloc, timeout=60)
    try:
        path = parsed.path + ("?" + parsed.query if parsed.query else "")
        connection.request("GET", path)
        response = connection.getresponse()
        try:
            if response.status in {301, 302, 303, 307, 308}:
                location = response.getheader("Location")
                assert location is not None, url
                return _download(urljoin(url, location), redirects + 1)
            assert response.status == 200, f"{url}: HTTP {response.status}"
            return response.read()
        finally:
            response.close()
    finally:
        connection.close()


def _evidence(message: str) -> None:
    sys.stdout.write(message + "\n")
    sys.stdout.flush()


class StyleFixture:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.tools = installed()
        self.source = root / "probe.cpp"
        self.scope = Scope(root, {"probe.cpp": None}, None)
        self.style_calls: list[list[str]] = []
        self.aliases: list[Path] = []
        self.build = root / "build"

    def assets(self) -> None:
        scripts = self.root / "buildscripts/ci/checkcodestyle"
        scripts.mkdir(parents=True)
        for name, digest in SCRIPTS.items():
            url = f"https://raw.githubusercontent.com/musescore/MuseScore/{REVISION}/buildscripts/ci/checkcodestyle/{name}"
            content = _download(url)
            assert hashlib.sha256(content).hexdigest() == digest
            (scripts / name).write_bytes(content)
        downloader = scripts / "download_tools.cmake"
        original = downloader.read_text()
        mirrored = original
        for prefix in ("MF", "MD"):
            mirrored = self._mirror(original, mirrored, prefix)
        downloader.write_text(mirrored)
        self.source.write_text("int main()\n{\n    return 0;\n}\n")
        (self.root / "unrelated.txt").write_text("tracked positive control\n")
        require(["git", "init", "--quiet"], self.root)
        require(["git", "add", "--", "probe.cpp", "buildscripts", "unrelated.txt"], self.root)
        require(
            [
                "git",
                "-c",
                "user.name=lintmax-cpp",
                "-c",
                "user.email=lintmax-cpp@localhost",
                "commit",
                "--quiet",
                "-m",
                "upstream style fixture",
            ],
            self.root,
        )

    def _mirror(self, original: str, mirrored: str, prefix: str) -> str:
        url = re.search(r"set\(" + prefix + r'_URL "([^"]+)"\)', original)
        files = re.search(r"set\(" + prefix + r"_FILES\s+(.*?)\)", original, re.DOTALL)
        assert url is not None
        assert files is not None
        mirror = self.root / "vendor" / prefix
        for name in files[1].split():
            destination = mirror / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            remote = f"{url[1]}/tools/codestyle/{name}" if prefix == "MF" else f"{url[1]}/{name}"
            destination.write_bytes(_download(remote))
        replacement = mirror.as_uri()
        if prefix == "MF":
            replacement = (self.root / "vendor/MF-root").as_uri()
            target = self.root / "vendor/MF-root/tools/codestyle"
            target.parent.mkdir(parents=True)
            target.symlink_to(mirror, target_is_directory=True)
        return mirrored.replace(url[1], replacement)

    def _scoped_style(
        self,
        args: list[str],
        cwd: Path,
        *,
        data: str | None = None,
        timeout: int = 600,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if args[0] == self.tools["cmake"]:
            assert (self.root / "unrelated.txt").is_file()
            assert not (cwd / "unrelated.txt").exists(), "upstream clone must leave unrelated files unmaterialized"
        return run_child(args, cwd, data=data, timeout=timeout, env=env)

    def _scoped_require(
        self,
        args: list[str],
        cwd: Path,
        *,
        data: str | None = None,
        timeout: int = 600,
    ) -> str:
        self.style_calls.append(args)
        return style_require(args, cwd, data=data, timeout=timeout)

    def scope_control(self) -> None:
        companion = self.root / "companion.cpp"
        companion.write_text(self.source.read_text())
        batch_scope = Scope(self.root, {"probe.cpp": None, "companion.cpp": None}, None)
        with (
            patch("lintmax_cpp.engine.run", side_effect=self._scoped_style),
            patch("lintmax_cpp.engine.require", side_effect=self._scoped_require),
        ):
            assert upstream_style(batch_scope, self.tools) == []
        diff_calls = [args for args in self.style_calls if "diff" in args]
        assert len(diff_calls) == 1, f"{len(diff_calls)} != 1"
        assert "--name-only" in diff_calls[0]
        assert "-z" in diff_calls[0]
        companion.unlink()
        _evidence("upstream scope: committed assets and changed sources only; clean format diff checked once")

    @staticmethod
    def _stale_search(
        args: list[str],
        cwd: Path,
        *,
        data: str | None = None,
        timeout: int = 600,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        assert env is not None
        environment = dict(env)
        environment.pop("CMAKE_PROGRAM_PATH", None)
        return run_child(args, cwd, data=data, timeout=timeout, env=environment)

    def stale_control(self) -> None:
        with (
            patch("lintmax_cpp.engine.run", side_effect=self._stale_search),
            pytest.raises(Failure, match="must use current Uncrustify"),
        ):
            upstream_style(self.scope, self.tools)
        assert upstream_style(self.scope, self.tools) == []
        _evidence("upstream tool version: stale search path red -> restore environment copy green")

    def aliases_control(self) -> None:
        self.aliases = [
            self.root / ("probe" + suffix) for suffix in [".cxx", ".hh", ".hxx", ".m", ".C", ".CPP", ".H", ".MM"]
        ]
        for path in self.aliases:
            path.write_text("int main()\n{\n    return 0;\n}\n")
            shutil.copyfile(path, self.root / (path.name + ".saved"))
        alias_scope = Scope(self.root, {path.name: None for path in self.aliases}, None)
        assert upstream_style(alias_scope, self.tools) == []
        for path in self.aliases:
            path.write_text("int main(){return 0;}\n")
        try:
            findings = upstream_style(alias_scope, self.tools)
            assert {finding.path for finding in findings} == {path.name for path in self.aliases}
        finally:
            for path in self.aliases:
                shutil.copyfile(self.root / (path.name + ".saved"), path)
        assert upstream_style(alias_scope, self.tools) == []
        _evidence("upstream extension coverage: 8 suffix and case defects red -> copy restore green")

    def style_control(self) -> None:
        saved = self.root / "probe.saved"
        shutil.copyfile(self.source, saved)
        self.source.write_text("int main(){return 0;}\n")
        try:
            assert upstream_style(self.scope, self.tools)
            assert self.source.read_text() == "int main(){return 0;}\n"
        finally:
            shutil.copyfile(saved, self.source)
        assert upstream_style(self.scope, self.tools) == []
        _evidence("upstream-style: red -> restore by copy -> green; target unchanged")
        self.source.write_text("int main()\n{\nreturn 0;\n}\n")
        assert upstream_style(self.scope, self.tools, fix=True) == []
        assert self.source.read_bytes() == saved.read_bytes()

    def layout_control(self) -> None:
        self.source.write_text("class Probe\n{\npublic:\n    auto value() -> int;\n};\n")
        style_files: set[str] = set()
        assert upstream_style(self.scope, self.tools, files=style_files) == []
        assert style_files == {"probe.cpp"}
        assert format_file(self.scope, "probe.cpp", self.tools, fix=False)
        saved = self.root / "probe.saved"
        shutil.copyfile(self.source, saved)
        assert format_file(self.scope, "probe.cpp", self.tools, fix=True, upstream_files=style_files) == []
        assert self.source.read_bytes() == saved.read_bytes()
        assert upstream_style(self.scope, self.tools) == []
        assert format_file(self.scope, "probe.cpp", self.tools, fix=False, upstream_files=style_files) == []
        _evidence("access labels: upstream owns layout; clang-format yields exactly its judged files")
        self.scope.lines["probe.cpp"] = [(3, 3)]
        shutil.copyfile(self.source, saved)
        self.source.write_text("class Probe\n{\n  public:\n    auto value() -> int;\n};\n")
        try:
            assert upstream_style(self.scope, self.tools)
        finally:
            shutil.copyfile(saved, self.source)
        assert upstream_style(self.scope, self.tools) == []

    def prepare_gate(self) -> None:
        for path in self.aliases:
            if path.name.casefold() != self.source.name.casefold():
                path.unlink()
        shutil.copyfile(self.source, self.root / "probe.h")
        self.source.write_text('#include "probe.h"\nauto main() -> int\n{\n    return 0;\n}\n')
        (self.root / "Probe.qml").write_text("import QtQuick\n\nItem {\n}\n")
        (self.root / ".gitignore").write_text("build/\nvendor/\n*.saved\n")
        (self.root / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.22)\nproject(probe LANGUAGES CXX)\n"
            "set(CMAKE_EXPORT_COMPILE_COMMANDS ON)\nadd_executable(probe probe.cpp)\n",
        )
        require([self.tools["cmake"], "-S", str(self.root), "-B", str(self.build), "-G", "Ninja"], self.root)

    def coverage_control(self) -> None:
        coverage: dict[str, Any] = {}
        findings, counts = gate(self.root, None, None, self.build, self.tools, fix=False, coverage=coverage)
        assert not [finding for finding in findings if finding.tool in {"upstream-style", "clang-format", "qmlformat"}], (
            str(findings)
        )
        assert coverage["clang-format"]["eligible_count"] == 0
        assert coverage["clang-format"]["touched_count"] == 2
        assert coverage["clang-format"]["yielded"] == ["probe.cpp", "probe.h"]
        assert coverage["clang-format"]["layout_owner"] == "upstream-style"
        assert coverage["upstream-style"]["judged_count"] == 2
        assert counts["clang-format"] == 0
        for tool in ("clang-tidy", "cppcheck", "IWYU"):
            assert coverage[tool]["eligible_count"] == 2, tool
            assert coverage[tool]["judged_count"] == 2, str(findings)
        assert coverage["qmlformat"]["yielded"] == []
        assert coverage["qmlformat"]["judged_count"] == 1

    def qml_control(self) -> None:
        qml = self.root / "Probe.qml"
        saved = self.root / "Probe.qml.saved"
        shutil.copyfile(qml, saved)
        qml.write_text("import QtQuick\nItem{width:1}\n")
        try:
            findings, _ = gate(self.root, None, None, self.build, self.tools, fix=False)
            assert any(finding.tool == "qmlformat" for finding in findings), str(findings)
        finally:
            shutil.copyfile(saved, qml)

    def header_control(self) -> None:
        header = self.root / "probe.h"
        saved = self.root / "probe.h.saved"
        shutil.copyfile(header, saved)
        require([self.tools["clang-format"], "-i", "--style={BasedOnStyle: LLVM, IndentWidth: 4}", str(header)], self.root)
        try:
            findings, _ = gate(self.root, None, None, self.build, self.tools, fix=False)
            assert any(finding.tool == "upstream-style" and finding.path == "probe.h" for finding in findings), str(
                findings,
            )
        finally:
            shutil.copyfile(saved, header)
        findings, _ = gate(self.root, None, None, self.build, self.tools, fix=False)
        assert not [finding for finding in findings if finding.tool in {"upstream-style", "clang-format", "qmlformat"}], (
            str(findings)
        )
        _evidence(
            "layout ownership: upstream header green; clang form red; uncovered QML defect red; "
            "copy restores green; non-layout coverage 2/2",
        )


class UpstreamTests(unittest.TestCase):
    @staticmethod
    def test_upstream_style_red_restore_green() -> None:
        with tempfile.TemporaryDirectory(prefix="lintmax-upstream-test-") as temporary:
            fixture = StyleFixture(Path(temporary).resolve())
            fixture.assets()
            fixture.scope_control()
            fixture.stale_control()
            fixture.aliases_control()
            fixture.style_control()
            fixture.layout_control()
            fixture.prepare_gate()
            fixture.coverage_control()
            fixture.qml_control()
            fixture.header_control()


if __name__ == "__main__":
    unittest.main(verbosity=2)
