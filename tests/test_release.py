from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lintmax_cpp.process import WORK


def release_fixture() -> str:
    fixture = (Path(__file__).parent / "fixtures/release-gate.sh").read_text()
    external = os.environ.get("MSLITE_RELEASE_SCRIPT")
    if external is None:
        return fixture
    source = Path(external).resolve()
    git = shutil.which("git")
    assert git is not None
    repository = subprocess.run(
        [git, "-C", str(source.parent), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout.strip()
    committed = subprocess.run(
        [git, "-C", repository, "show", f"HEAD:{source.relative_to(repository)}"],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout
    start = committed.index("LINTMAX_FAILED=")
    end = committed.index('if [ -n "${MSCORE_APP_FROM:-}" ]; then', start)
    assert committed[start:end] == fixture.removeprefix("#!/bin/sh\n")
    return fixture


class ReleaseTests(unittest.TestCase):
    def test_refuses_before_compile_and_publish(self) -> None:
        fixture = release_fixture()
        with tempfile.TemporaryDirectory(prefix="lintmax-release-test-", dir=WORK) as temporary:
            root = Path(temporary)
            bins = root / "bin"
            bins.mkdir()
            scripts = {
                "git": '#!/bin/sh\nprintf "%s\\n" "$TEST_BRANCH"\n',
                "cmake": '#!/bin/sh\nprintf "configure %s\\n" "$*" >> "$TEST_TRACE"\nexit "$TEST_CONFIGURE"\n',
                "uv": '#!/bin/sh\nprintf "%s\\n" "$TEST_BIN"\n',
                "uncrustify": "#!/bin/sh\nexit 0\n",
                "lintmax-cpp": (
                    '#!/bin/sh\nif [ "$1" = rules ]; then printf "%s\\n" "$TEST_CMAKE"; exit 0;'
                    ' fi\nprintf "gate %s\\n" "$*" >> "$TEST_TRACE"\nexit "$TEST_GATE"\n'
                ),
            }
            for name, content in scripts.items():
                path = bins / name
                path.write_text(content)
                path.chmod(0o755)
            script = root / "release.sh"
            script.write_text(fixture + 'echo compile >> "$TEST_TRACE"\necho publish >> "$TEST_TRACE"\n')
            env = dict(os.environ)
            env.update({
                "PATH": f"{bins}:{env['PATH']}",
                "HERE": str(root),
                "HOME": str(root / "home"),
                "SRC": str(root),
                "DEPS": str(root / "deps"),
                "HEAD_SHA": "base",
                "BRANCH": "4.7",
                "SHORT": "12345678",
                "LEAN": "-DPROBE=ON",
                "TEST_TRACE": str(root / "trace"),
                "TEST_BIN": str(bins),
                "TEST_CMAKE": str(root / "musescore.cmake"),
            })
            marker = root / "home/Library/Logs/mslite-release/FAILED"
            for branch, configure, gate, expected in [
                ("main", "0", "0", 1),
                ("lite", "1", "0", 1),
                ("lite", "0", "1", 1),
                ("lite", "0", "0", 0),
            ]:
                env.update({"TEST_BRANCH": branch, "TEST_CONFIGURE": configure, "TEST_GATE": gate})
                (root / "trace").unlink(missing_ok=True)
                marker.unlink(missing_ok=True)
                result = subprocess.run(
                    ["/bin/sh", str(script)],
                    cwd=root,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                assert result.returncode == expected, result.stdout + result.stderr
                trace = (root / "trace").read_text() if (root / "trace").exists() else ""
                with self.subTest(branch=branch, configure=configure, gate=gate):
                    if expected:
                        assert marker.is_file()
                        assert "compile" not in trace
                        assert "publish" not in trace
                    else:
                        assert not marker.exists()
                        formatter = root / "home/lintmax-cpp/.work/release-formatters/uncrustify"
                        assert formatter.is_symlink()
                        assert formatter.readlink() == root / "tools/uncrustify-compat.py"
                        assert not (root / ".build/lintmax-formatters").exists()
                        assert "--base base --head lite" in trace
                        assert trace.index("gate ") < trace.index("compile")
                        assert trace.count("configure ") == 3
                        assert trace.rindex("configure ") < trace.index("gate check ")
                        assert "-DCMAKE_PROJECT_MuseScore_INCLUDE=" in trace
            sys.stdout.write(
                "release: wrong branch, configure failure, gate red refuse compile and publish; green proceeds" + "\n",
            )
            sys.stdout.flush()


if __name__ == "__main__":
    unittest.main(verbosity=2)
