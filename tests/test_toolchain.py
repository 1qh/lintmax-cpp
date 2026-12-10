from __future__ import annotations

import io
import shutil
import tempfile
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from lintmax_cpp.process import Failure
from lintmax_cpp.toolchain import TOOLS, fetch, latest, qt_latest, resolve_tools


class ToolchainTests(unittest.TestCase):
    def test_qt_release_directory_ignores_previews(self) -> None:
        pages = ['<a href="6.9/">old</a><a href="6.12/">current</a>', '<a href="6.12.0/">old</a><a href="6.12.1/">stable</a><a href="6.12.2-rc1/">preview</a>']
        with patch('lintmax_cpp.toolchain.fetch', side_effect=pages) as request:
            self.assertEqual(qt_latest(), '6.12.1')
            self.assertEqual([call.args[0] for call in request.call_args_list], ['https://download.qt.io/official_releases/qt/', 'https://download.qt.io/official_releases/qt/6.12/'])
        with patch('lintmax_cpp.toolchain.fetch', side_effect=[pages[0], '<a href="6.12.2-rc1/">preview</a>']), self.assertRaises(Failure):
            qt_latest()

    def test_latest_is_independent_of_package_registry(self) -> None:
        def release(url: str) -> dict:
            if 'formulae.brew.sh' in url:
                return {'versions': {'stable': '1.0.0'}}
            return {'tag_name': 'v99.0.0'}
        with patch('lintmax_cpp.toolchain.fetch', side_effect=release) as request, patch('lintmax_cpp.toolchain.qt_latest', return_value='99.0.1'):
            versions = latest()
            self.assertEqual(versions['qtdeclarative'], '99.0.1')
            self.assertEqual(versions['uncrustify'], '99.0.0')
            self.assertFalse(any('formulae.brew.sh' in call.args[0] for call in request.call_args_list))

    def test_path_cannot_replace_missing_managed_tools(self) -> None:
        with tempfile.TemporaryDirectory(prefix='lintmax-tools-') as folder:
            root = Path(folder)
            managed = [name for name in TOOLS if name != 'cmake']
            for name in managed:
                (root / name).write_text('fixture executable\n')
            with patch('lintmax_cpp.toolchain.shutil.which', return_value='/stale/cmake'):
                self.assertEqual(resolve_tools([root])['cmake'], '/stale/cmake')
                for name in managed:
                    with self.subTest(tool=name):
                        source = root / name
                        saved = root / (name + '.saved')
                        shutil.copyfile(source, saved)
                        source.unlink()
                        try:
                            with self.assertRaises(Failure):
                                resolve_tools([root])
                        finally:
                            shutil.copyfile(saved, source)
                        self.assertEqual(resolve_tools([root])[name], str(source))
            with patch('lintmax_cpp.toolchain.shutil.which', return_value=None), self.assertRaises(Failure):
                resolve_tools([root])
            print(f'managed tools: {len(managed)} missing-child defects reject stale PATH; copy restore green', flush=True)

    def test_github_auth_is_scoped_to_https_api(self) -> None:
        with patch.dict('os.environ', {'GH_TOKEN': 'fixture-token'}, clear=True):
            for url, expected in [('https://api.github.com/repos/llvm/llvm-project/releases/latest', 'Bearer fixture-token'), ('https://formulae.brew.sh/api/formula/llvm.json', None), ('http://api.github.com/repos/llvm/llvm-project/releases/latest', None)]:
                with self.subTest(url=url), patch('lintmax_cpp.toolchain.urllib.request.urlopen', return_value=io.StringIO('{"ok": true}')) as opened:
                    self.assertEqual(fetch(url), {'ok': True})
                    self.assertEqual(opened.call_args.args[0].get_header('Authorization'), expected)

    def test_http_failure_closes_response_and_fails(self) -> None:
        stream = io.BytesIO()
        error = urllib.error.HTTPError('https://api.github.com/', 403, 'rate limit exceeded', Message(), stream)
        with patch('lintmax_cpp.toolchain.urllib.request.urlopen', side_effect=error):
            with self.assertRaises(Failure):
                fetch('https://api.github.com/')
        self.assertTrue(stream.closed)


if __name__ == '__main__':
    unittest.main(verbosity=2)
