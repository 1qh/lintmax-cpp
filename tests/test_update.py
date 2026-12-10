from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from lintmax_cpp.process import Failure
from lintmax_cpp.update import self_update


class UpdateTests(unittest.TestCase):
    def test_pinned_source_floats_and_restarts(self) -> None:
        before = {'url': 'https://github.com/1qh/lintmax-cpp', 'vcs_info': {'commit_id': 'old', 'requested_revision': 'old'}}
        after = {'url': before['url'], 'vcs_info': {'commit_id': 'new'}}
        old = Mock()
        old.read_text.return_value = json.dumps(before)
        new = Mock()
        new.read_text.return_value = json.dumps(after)
        with tempfile.TemporaryDirectory(prefix='lintmax-update-') as folder:
            with patch('lintmax_cpp.update.Path.home', return_value=Path(folder)), patch('lintmax_cpp.update.importlib.metadata.distribution', side_effect=[old, new]), patch('lintmax_cpp.update.shutil.which', return_value='/bin/uv'), patch('lintmax_cpp.update.require') as run, patch('lintmax_cpp.update.os.execv') as restart:
                self_update()
                run.assert_called_once_with(['/bin/uv', 'tool', 'install', '--force', '--upgrade', 'git+https://github.com/1qh/lintmax-cpp'], Path(folder) / '.cache/lintmax-cpp', timeout=600)
                restart.assert_called_once_with(sys.executable, [sys.executable, '-m', 'lintmax_cpp.cli', *sys.argv[1:]])
                self.assertEqual((Path(folder) / '.cache/lintmax-cpp/self-update').read_text(), 'new\n')

    def test_failed_upgrade_never_stamps_or_restarts(self) -> None:
        origin = Mock()
        origin.read_text.return_value = json.dumps({'url': 'https://github.com/1qh/lintmax-cpp', 'vcs_info': {'commit_id': 'old'}})
        with tempfile.TemporaryDirectory(prefix='lintmax-update-') as folder:
            with patch('lintmax_cpp.update.Path.home', return_value=Path(folder)), patch('lintmax_cpp.update.importlib.metadata.distribution', return_value=origin), patch('lintmax_cpp.update.shutil.which', return_value='/bin/uv'), patch('lintmax_cpp.update.require', side_effect=Failure('upgrade failed')), patch('lintmax_cpp.update.os.execv') as restart:
                with self.assertRaises(Failure):
                    self_update()
                restart.assert_not_called()
                self.assertFalse((Path(folder) / '.cache/lintmax-cpp/self-update').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
