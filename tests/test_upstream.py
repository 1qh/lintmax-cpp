from __future__ import annotations

import hashlib
import shutil
import tempfile
import unittest
import urllib.request
from pathlib import Path

from lintmax_cpp.engine import upstream_style
from lintmax_cpp.process import require
from lintmax_cpp.scope import Scope
from test_engines import installed

REVISION = '00acf424ebdc34d239ba2a86f6a483f7e0c60449'
SCRIPTS = {
    'checkcodestyle.cmake': 'f9da6acc050a23fde8c4550a036d64618d1659dc9d36aac1a8865242d5c6cfb5',
    'download_tools.cmake': '0aaebf6a0a6dd46d5f6f20d84ee4f13605f7750b87726d85c0244fc27d1d0d69',
}


class UpstreamTests(unittest.TestCase):
    def test_upstream_style_red_restore_green(self) -> None:
        tools = installed()
        with tempfile.TemporaryDirectory(prefix='lintmax-upstream-test-') as temporary:
            root = Path(temporary).resolve()
            scripts = root / 'buildscripts/ci/checkcodestyle'
            scripts.mkdir(parents=True)
            for name, digest in SCRIPTS.items():
                url = f'https://raw.githubusercontent.com/musescore/MuseScore/{REVISION}/buildscripts/ci/checkcodestyle/{name}'
                with urllib.request.urlopen(url, timeout=60) as response:
                    content = response.read()
                self.assertEqual(hashlib.sha256(content).hexdigest(), digest)
                (scripts / name).write_bytes(content)
            source = root / 'probe.cpp'
            source.write_text('int main()\n{\n    return 0;\n}\n')
            require(['git', 'init', '--quiet'], root)
            require(['git', 'add', '--', 'probe.cpp', 'buildscripts'], root)
            require(['git', '-c', 'user.name=lintmax-cpp', '-c', 'user.email=lintmax-cpp@localhost', 'commit', '--quiet', '-m', 'upstream style fixture'], root)
            scope = Scope(root, {'probe.cpp': None}, None)
            self.assertEqual(upstream_style(scope, tools), [])
            saved = root / 'probe.saved'
            shutil.copyfile(source, saved)
            source.write_text('int main(){return 0;}\n')
            try:
                self.assertTrue(upstream_style(scope, tools))
                self.assertEqual(source.read_text(), 'int main(){return 0;}\n')
            finally:
                shutil.copyfile(saved, source)
            self.assertEqual(upstream_style(scope, tools), [])
            print('upstream-style: red -> restore by copy -> green; target unchanged', flush=True)
            source.write_text('int main()\n{\nreturn 0;\n}\n')
            self.assertEqual(upstream_style(scope, tools, True), [])
            self.assertEqual(source.read_bytes(), saved.read_bytes())


if __name__ == '__main__':
    unittest.main(verbosity=2)
