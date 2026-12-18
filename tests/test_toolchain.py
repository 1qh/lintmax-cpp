from __future__ import annotations

import http.client
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import pytest
from typing_extensions import Unpack

from lintmax_cpp.process import WORK, Failure, RequireOptions
from lintmax_cpp.toolchain import TOOLS, binary_identity, ensure_latest, fetch, latest, qt_latest, require, resolve_tools


def missing_tool(root: Path, name: str) -> None:
    source = root / name
    saved = root / (name + ".saved")
    shutil.copyfile(source, saved)
    source.unlink()
    try:
        with pytest.raises(Failure):
            resolve_tools([root])
    finally:
        shutil.copyfile(saved, source)
    assert resolve_tools([root])[name] == str(source)


def redirect_connections(location: str) -> tuple[MagicMock, MagicMock]:
    first, second = MagicMock(), MagicMock()
    redirect = first.getresponse.return_value.__enter__.return_value
    redirect.status = 301
    redirect.getheader.return_value = location
    response = second.getresponse.return_value.__enter__.return_value
    response.status = 200
    response.read.return_value = b'{"ok": true}'
    return first, second


class ToolchainTests(unittest.TestCase):
    @staticmethod
    def test_pp_trace_matches_managed_llvm_and_refuses_stale_binary() -> None:
        tools = ensure_latest()
        expected = json.loads((WORK / "cache/toolchain.json").read_text())
        original = binary_identity
        assert original("pp-trace", str(Path(tools["pp-trace"]).resolve()))[0] == expected["llvm"]

        def stale(name: str, executable: str) -> tuple[str, str]:
            return ("0.0.0", "LLVM version 0.0.0") if name == "pp-trace" else original(name, executable)

        with (
            patch("lintmax_cpp.toolchain.binary_identity", side_effect=stale),
            pytest.raises(Failure, match="pp-trace: require newest stable"),
        ):
            ensure_latest()
        assert ensure_latest() == tools

    @staticmethod
    def test_package_drift_invalidates_fresh_stamp() -> None:
        tools = ensure_latest()
        expected = json.loads((WORK / "cache/toolchain.json").read_text())
        with tempfile.TemporaryDirectory(prefix="lintmax-drift-") as folder:
            work = Path(folder)
            cache = work / "cache"
            cache.mkdir()
            shutil.copyfile(WORK / "cache/upstream.json", cache / "upstream.json")
            stamp = cache / "toolchain.json"
            stamp.write_text(json.dumps(dict.fromkeys(expected, "0.0.0")))
            calls = []

            def installed_command(args: list[str], cwd: Path, **options: Unpack[RequireOptions]) -> str:
                calls.append(args)
                if args[1] in {"update", "install", "upgrade"}:
                    return ""
                return require(args, cwd, **options)

            with (
                patch("lintmax_cpp.toolchain.WORK", work),
                patch("lintmax_cpp.toolchain.require", side_effect=installed_command),
                patch("lintmax_cpp.toolchain.latest", return_value=expected) as releases,
            ):
                assert ensure_latest() == tools
            assert releases.call_count == 1
            assert [args[1] for args in calls if args[1] in {"update", "install", "upgrade"}] == [
                "update",
                "install",
                "upgrade",
            ]
            assert "0.0.0" not in stamp.read_text()

    @staticmethod
    def test_actual_binary_version_must_match_latest_package() -> None:
        tools = ensure_latest()
        original = binary_identity
        identity = original("clang-format", str(Path(tools["clang-format"]).resolve()))
        with tempfile.TemporaryDirectory(prefix="lintmax-version-") as folder:
            report = Path(folder) / "version.json"
            saved = Path(folder) / "version.saved"
            report.write_text(json.dumps(identity))
            shutil.copyfile(report, saved)
            report.write_text(json.dumps(["0.0.0", identity[1]]))

            def reported(name: str, executable: str) -> tuple[str, str]:
                if name == "clang-format":
                    values = json.loads(report.read_text())
                    assert isinstance(values[0], str)
                    assert isinstance(values[1], str)
                    return values[0], values[1]
                return original(name, executable)

            try:
                with (
                    patch("lintmax_cpp.toolchain.binary_identity", side_effect=reported),
                    pytest.raises(Failure, match="clang-format: require newest stable"),
                ):
                    ensure_latest()
            finally:
                shutil.copyfile(saved, report)
            with patch("lintmax_cpp.toolchain.binary_identity", side_effect=reported):
                assert ensure_latest() == tools
        sys.stdout.write(
            (
                "binary versions: stale executable despite current package red; copied identity restores "
                "latest-version proof\n"
            ),
        )
        sys.stdout.flush()

    @staticmethod
    def test_qt_release_directory_ignores_previews() -> None:
        pages = [
            '<a href="6.9/">old</a><a href="6.12/">current</a>',
            '<a href="6.12.0/">old</a><a href="6.12.1/">stable</a><a href="6.12.2-rc1/">preview</a>',
        ]
        with patch("lintmax_cpp.toolchain.fetch", side_effect=pages) as request:
            assert qt_latest() == "6.12.1"
            assert [call.args[0] for call in request.call_args_list] == [
                "https://download.qt.io/official_releases/qt/",
                "https://download.qt.io/official_releases/qt/6.12/",
            ]
        with (
            patch("lintmax_cpp.toolchain.fetch", side_effect=[pages[0], '<a href="6.12.2-rc1/">preview</a>']),
            pytest.raises(Failure),
        ):
            qt_latest()

    @staticmethod
    def test_latest_is_independent_of_package_registry() -> None:
        def release(url: str) -> dict[str, Any]:
            if "formulae.brew.sh" in url:
                return {"versions": {"stable": "1.0.0"}}
            return {"tag_name": "v99.0.0"}

        with (
            patch("lintmax_cpp.toolchain.fetch", side_effect=release) as request,
            patch("lintmax_cpp.toolchain.qt_latest", return_value="99.0.1"),
        ):
            versions = latest()
            assert versions["qtdeclarative"] == "99.0.1"
            assert versions["uncrustify"] == "99.0.0"
            assert not any("formulae.brew.sh" in call.args[0] for call in request.call_args_list)

    def test_path_cannot_replace_missing_managed_tools(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lintmax-tools-") as folder:
            root = Path(folder)
            managed = [name for name in TOOLS if name != "cmake"]
            for name in managed:
                (root / name).write_text("fixture executable\n")
            with patch("lintmax_cpp.toolchain.shutil.which", return_value="/stale/cmake"):
                assert resolve_tools([root])["cmake"] == "/stale/cmake"
                for name in managed:
                    with self.subTest(tool=name):
                        missing_tool(root, name)
            with patch("lintmax_cpp.toolchain.shutil.which", return_value=None), pytest.raises(Failure):
                resolve_tools([root])
            sys.stdout.write(
                str(f"managed tools: {len(managed)} missing-child defects reject stale PATH; copy restore green") + "\n",
            )
            sys.stdout.flush()

    def test_github_auth_is_scoped_to_https_api(self) -> None:
        with patch.dict("os.environ", {"GH_TOKEN": "fixture-token"}, clear=True):
            for url, expected in [
                ("https://api.github.com/repos/llvm/llvm-project/releases/latest", "Bearer fixture-token"),
                ("https://formulae.brew.sh/api/formula/llvm.json", None),
                ("http://api.github.com/repos/llvm/llvm-project/releases/latest", None),
            ]:
                with (
                    self.subTest(url=url),
                    patch("lintmax_cpp.toolchain.http.client.HTTPSConnection") as https,
                    patch("lintmax_cpp.toolchain.http.client.HTTPConnection") as http,
                ):
                    connection = http.return_value if url.startswith("http:") else https.return_value
                    response = connection.getresponse.return_value.__enter__.return_value
                    response.status = 200
                    response.read.return_value = b'{"ok": true}'
                    assert fetch(url) == {"ok": True}
                    assert connection.request.call_args.kwargs["headers"].get("Authorization") == expected
                    connection.getresponse.return_value.__exit__.assert_called_once()
                    connection.close.assert_called_once()

    @staticmethod
    def test_http_failure_closes_response_and_fails() -> None:
        stream = io.BytesIO(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
        response = http.client.HTTPResponse(Mock(makefile=Mock(return_value=stream)))
        response.begin()
        with patch("lintmax_cpp.toolchain.http.client.HTTPSConnection") as factory:
            connection = factory.return_value
            connection.getresponse.return_value = response
            with pytest.raises(Failure, match="403"):
                fetch("https://api.github.com/")
            assert response.isclosed()
            assert stream.closed
            connection.close.assert_called_once()

    def test_release_redirects_keep_auth_scoped(self) -> None:
        cases = [
            ("/repos/cppcheck/cppcheck/releases/latest?stable=1", "Bearer fixture-token"),
            ("https://example.test/latest", None),
            ("http://api.github.com/latest", None),
        ]
        for location, expected in cases:
            first, second = redirect_connections(location)
            with (
                self.subTest(location=location),
                patch.dict("os.environ", {"GH_TOKEN": "fixture-token"}, clear=True),
                patch("lintmax_cpp.toolchain.http.client.HTTPSConnection", side_effect=[first, second]),
                patch("lintmax_cpp.toolchain.http.client.HTTPConnection", return_value=second),
            ):
                assert fetch("https://api.github.com/original") == {"ok": True}
                assert first.request.call_args.kwargs["headers"]["Authorization"] == "Bearer fixture-token"
                assert second.request.call_args.kwargs["headers"].get("Authorization") == expected
                first.getresponse.return_value.__exit__.assert_called_once()
                second.getresponse.return_value.__exit__.assert_called_once()
                first.close.assert_called_once()
                second.close.assert_called_once()

    @staticmethod
    def test_redirect_limit_and_deadline_fail_closed() -> None:
        first, second = redirect_connections("/loop")
        with (
            patch("lintmax_cpp.toolchain.http.client.HTTPSConnection", return_value=first) as factory,
            pytest.raises(Failure, match="too many redirects"),
        ):
            fetch("https://api.github.com/loop")
        assert factory.call_count == 6
        assert first.close.call_count == 6
        assert first.getresponse.return_value.__exit__.call_count == 6
        with (
            patch("lintmax_cpp.toolchain.monotonic", side_effect=[0, 61]),
            patch("lintmax_cpp.toolchain.http.client.HTTPSConnection", return_value=second) as factory,
            pytest.raises(Failure, match="deadline after 60s"),
        ):
            fetch("https://api.github.com/latest")
        factory.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
