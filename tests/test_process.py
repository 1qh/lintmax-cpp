from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path

from lintmax_cpp.process import Failure, require


class ProcessTests(unittest.TestCase):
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
