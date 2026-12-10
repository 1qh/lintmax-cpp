from __future__ import annotations

import hashlib
import re
import shutil
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from lintmax_cpp.engine import format_file, upstream_style
from lintmax_cpp.process import Failure, require, run as run_child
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
            downloader = scripts / 'download_tools.cmake'
            original = downloader.read_text()
            mirrored = original
            for prefix in ('MF', 'MD'):
                url = re.search(r'set\(' + prefix + r'_URL "([^"]+)"\)', original)
                files = re.search(r'set\(' + prefix + r'_FILES\s+(.*?)\)', original, re.DOTALL)
                self.assertIsNotNone(url)
                self.assertIsNotNone(files)
                assert url is not None and files is not None
                mirror = root / 'vendor' / prefix
                for name in files[1].split():
                    destination = mirror / name
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    remote = f'{url[1]}/tools/codestyle/{name}' if prefix == 'MF' else f'{url[1]}/{name}'
                    with urllib.request.urlopen(remote, timeout=60) as response:
                        destination.write_bytes(response.read())
                replacement = mirror.as_uri()
                if prefix == 'MF':
                    replacement = (root / 'vendor/MF-root').as_uri()
                    target = root / 'vendor/MF-root/tools/codestyle'
                    target.parent.mkdir(parents=True)
                    target.symlink_to(mirror, target_is_directory=True)
                mirrored = mirrored.replace(url[1], replacement)
            downloader.write_text(mirrored)
            source = root / 'probe.cpp'
            source.write_text('int main()\n{\n    return 0;\n}\n')
            require(['git', 'init', '--quiet'], root)
            require(['git', 'add', '--', 'probe.cpp', 'buildscripts'], root)
            require(['git', '-c', 'user.name=lintmax-cpp', '-c', 'user.email=lintmax-cpp@localhost', 'commit', '--quiet', '-m', 'upstream style fixture'], root)
            scope = Scope(root, {'probe.cpp': None}, None)
            self.assertEqual(upstream_style(scope, tools), [])
            def stale_search(args, cwd, **options):
                options['env'] = dict(options['env'])
                options['env'].pop('CMAKE_PROGRAM_PATH', None)
                return run_child(args, cwd, **options)
            with patch('lintmax_cpp.engine.run', side_effect=stale_search):
                with self.assertRaisesRegex(Failure, 'must use current Uncrustify'):
                    upstream_style(scope, tools)
            self.assertEqual(upstream_style(scope, tools), [])
            print('upstream tool version: stale search path red -> restore environment copy green', flush=True)

            aliases = [root / ('probe' + suffix) for suffix in ['.cxx', '.hh', '.hxx', '.m', '.C', '.CPP', '.H', '.MM']]
            for path in aliases:
                path.write_text('int main()\n{\n    return 0;\n}\n')
                shutil.copyfile(path, root / (path.name + '.saved'))
            alias_scope = Scope(root, {path.name: None for path in aliases}, None)
            self.assertEqual(upstream_style(alias_scope, tools), [])
            for path in aliases:
                path.write_text('int main(){return 0;}\n')
            try:
                findings = upstream_style(alias_scope, tools)
                self.assertEqual({finding.path for finding in findings}, {path.name for path in aliases})
            finally:
                for path in aliases:
                    shutil.copyfile(root / (path.name + '.saved'), path)
            self.assertEqual(upstream_style(alias_scope, tools), [])
            print('upstream extension coverage: 8 suffix and case defects red -> copy restore green', flush=True)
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
            source.write_text('class Probe\n{\npublic:\n    auto value() -> int;\n};\n')
            self.assertEqual(format_file(scope, 'probe.cpp', tools, True), [])
            self.assertEqual(upstream_style(scope, tools), [])
            self.assertEqual(format_file(scope, 'probe.cpp', tools, False), [])
            print('access labels: clang-format and upstream style share one fixed point', flush=True)
            scope.lines['probe.cpp'] = []
            shutil.copyfile(source, saved)
            source.write_text('class Probe\n{\n  public:\n    auto value() -> int;\n};\n')
            try:
                self.assertTrue(upstream_style(scope, tools))
            finally:
                shutil.copyfile(saved, source)
            self.assertEqual(upstream_style(scope, tools), [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
