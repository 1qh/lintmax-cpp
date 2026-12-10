from __future__ import annotations

import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from lintmax_cpp.process import Failure, WORK, require


class ProcessTests(unittest.TestCase):
    def test_timeout_retains_partial_output(self) -> None:
        with tempfile.TemporaryDirectory(prefix='lintmax-deadline-') as folder:
            root = Path(folder)
            child = root / 'child.py'
            saved = root / 'child.saved'
            program = 'import sys, time\nprint("ready" * 10000, flush=True)\nprint("deadline evidence", file=sys.stderr, flush=True)\n'
            child.write_text(program)
            shutil.copyfile(child, saved)
            self.assertEqual(require([sys.executable, str(child)], root), 'ready' * 10000 + '\n')
            child.write_text(program + 'time.sleep(60)\n')
            try:
                with self.assertRaises(Failure) as caught:
                    require([sys.executable, str(child)], root, timeout=1)
                message = str(caught.exception)
                self.assertIn('timeout after 1s', message)
                artifact = Path(message.split('log: ', 1)[1])
                self.assertTrue(artifact.is_relative_to(WORK))
                self.assertIn('ready' * 10000, artifact.read_text())
                self.assertIn('deadline evidence', artifact.read_text())
                artifact.unlink()
            finally:
                shutil.copyfile(saved, child)
            self.assertEqual(require([sys.executable, str(child)], root), 'ready' * 10000 + '\n')
            print('deadline: stalled child red; full partial output retained; copy restore green', flush=True)

    def test_artifacts_stay_in_work(self) -> None:
        with tempfile.TemporaryDirectory(prefix='lintmax-work-') as folder:
            self.assertTrue(Path(folder).is_relative_to(WORK))
            child = require([sys.executable, '-c', 'import tempfile; print(tempfile.gettempdir())'], Path(folder))
            self.assertTrue(Path(child.strip()).is_relative_to(WORK))
            message = str(Failure('retained output\n' * 1000))
            match = re.search(r'full output: (.+)$', message)
            self.assertIsNotNone(match)
            assert match is not None
            artifact = Path(match[1])
            self.assertTrue(artifact.is_relative_to(WORK))
            self.assertEqual(artifact.read_text(), 'retained output\n' * 1000)
            artifact.unlink()

    def test_failure_output_bounded(self) -> None:
        with tempfile.TemporaryDirectory(prefix='lintmax-process-') as folder:
            with self.assertRaises(Failure) as caught:
                require([sys.executable, '-c', 'import sys; print("x" * 20000); sys.exit(1)', 'y' * 20000], Path(folder))
            message = str(caught.exception)
            self.assertLess(len(message), 1500)
            match = re.search(r'log: (.+)\n', message)
            self.assertIsNotNone(match)
            assert match is not None
            artifact = Path(match[1])
            content = artifact.read_text()
            self.assertIn('x' * 20000, content)
            self.assertIn('y' * 20000, content)
            artifact.unlink()


if __name__ == '__main__':
    unittest.main(verbosity=2)
