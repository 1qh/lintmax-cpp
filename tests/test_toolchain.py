from __future__ import annotations

import io
import unittest
import urllib.error
from email.message import Message
from unittest.mock import patch

from lintmax_cpp.process import Failure
from lintmax_cpp.toolchain import fetch


class ToolchainTests(unittest.TestCase):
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
