from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from lintmax_cpp.process import WORK


class ReleaseTests(unittest.TestCase):
    def test_refuses_before_compile_and_publish(self) -> None:
        fixture = (Path(__file__).parent / 'fixtures/release-gate.sh').read_text()
        source = Path(os.environ.get('MSLITE_RELEASE_SCRIPT', '/Users/o/muse/mslite/release.sh'))
        if source.is_file():
            text = source.read_text()
            start = text.index('LINTMAX_FAILED=')
            end = text.index('if [ -n "${MSCORE_APP_FROM:-}" ]; then', start)
            self.assertEqual(text[start:end], fixture)
        with tempfile.TemporaryDirectory(prefix='lintmax-release-test-', dir=WORK) as temporary:
            root = Path(temporary)
            bins = root / 'bin'
            bins.mkdir()
            scripts = {
                'git': '#!/bin/sh\nprintf "%s\\n" "$TEST_BRANCH"\n',
                'cmake': '#!/bin/sh\nprintf "configure %s\\n" "$*" >> "$TEST_TRACE"\nexit "$TEST_CONFIGURE"\n',
                'uv': '#!/bin/sh\nprintf "%s\\n" "$TEST_BIN"\n',
                'uncrustify': '#!/bin/sh\nexit 0\n',
                'lintmax-cpp': '#!/bin/sh\nif [ "$1" = rules ]; then printf "%s\\n" "$TEST_CMAKE"; exit 0; fi\nprintf "gate %s\\n" "$*" >> "$TEST_TRACE"\nexit "$TEST_GATE"\n',
            }
            for name, content in scripts.items():
                path = bins / name
                path.write_text(content)
                path.chmod(0o755)
            script = root / 'release.sh'
            script.write_text(fixture + 'echo compile >> "$TEST_TRACE"\necho publish >> "$TEST_TRACE"\n')
            env = dict(os.environ)
            env.update({'PATH': f'{bins}:{env["PATH"]}', 'HERE': str(root), 'HOME': str(root / 'home'), 'SRC': str(root), 'DEPS': str(root / 'deps'), 'HEAD_SHA': 'base', 'BRANCH': '4.7', 'SHORT': '12345678', 'LEAN': '-DPROBE=ON', 'TEST_TRACE': str(root / 'trace'), 'TEST_BIN': str(bins), 'TEST_CMAKE': str(root / 'musescore.cmake')})
            marker = root / 'home/Library/Logs/mslite-release/FAILED'
            for branch, configure, gate, expected in [('main', '0', '0', 1), ('lite', '1', '0', 1), ('lite', '0', '1', 1), ('lite', '0', '0', 0)]:
                env.update({'TEST_BRANCH': branch, 'TEST_CONFIGURE': configure, 'TEST_GATE': gate})
                (root / 'trace').unlink(missing_ok=True)
                marker.unlink(missing_ok=True)
                result = subprocess.run(['/bin/sh', str(script)], cwd=root, env=env, capture_output=True, text=True, timeout=30, check=False)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                trace = (root / 'trace').read_text() if (root / 'trace').exists() else ''
                with self.subTest(branch=branch, configure=configure, gate=gate):
                    if expected:
                        self.assertTrue(marker.is_file())
                        self.assertNotIn('compile', trace)
                        self.assertNotIn('publish', trace)
                    else:
                        self.assertFalse(marker.exists())
                        formatter = root / 'home/lintmax-cpp/.work/release-formatters/uncrustify'
                        self.assertTrue(formatter.is_symlink())
                        self.assertEqual(formatter.readlink(), root / 'tools/uncrustify-compat.py')
                        self.assertFalse((root / '.build/lintmax-formatters').exists())
                        self.assertIn('--base base --head lite', trace)
                        self.assertLess(trace.index('gate '), trace.index('compile'))
                        self.assertEqual(trace.count('configure '), 3)
                        self.assertLess(trace.rindex('configure '), trace.index('gate check '))
                        self.assertIn('-DCMAKE_PROJECT_MuseScore_INCLUDE=', trace)
            print('release: wrong branch, configure failure, gate red refuse compile and publish; green proceeds', flush=True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
