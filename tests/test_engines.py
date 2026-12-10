from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from unittest.mock import patch
from functools import cache
from pathlib import Path

from lintmax_cpp.engine import POLICY_FAMILIES, STYLE, TIDY_CONFIG, cppcheck, database, diagnostic_entry, format_file, newest_standard, qml_imports, qmllint, suppressions, tidy
from lintmax_cpp.gate import attempt, gate
from lintmax_cpp.includes import includes
from lintmax_cpp.process import Failure, require
from lintmax_cpp.scope import Scope, discover
from lintmax_cpp.toolchain import ensure_latest, qml_categories


@cache
def installed() -> dict[str, str]:
    return ensure_latest()


class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tools = installed()

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix='lintmax-test-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / 'main.cpp'
        self.source.write_text('auto main() -> int\n{\n    return 0;\n}\n')
        self.qml = self.root / 'Probe.qml'
        self.qml.write_text('import QtQuick\n\nItem {\n}\n')
        self.scope = Scope(self.root, {'main.cpp': None, 'Probe.qml': None}, None)
        self.build = self.root / 'build'
        project = self.root / 'CMakeLists.txt'
        project.write_text('cmake_minimum_required(VERSION 3.22)\nproject(probe LANGUAGES CXX)\nset(CMAKE_EXPORT_COMPILE_COMMANDS ON)\nadd_executable(probe main.cpp)\n')
        require([self.tools['cmake'], '-S', str(self.root), '-B', str(self.build), '-G', 'Ninja'], self.root)
        self.entries = json.loads((self.build / 'compile_commands.json').read_text())
        import shlex

        for entry in self.entries:
            entry['arguments'] = entry.get('arguments') or shlex.split(entry['command'])
        self.standard = newest_standard(self.entries[0]['arguments'][0], self.root)
        self.entries = [diagnostic_entry(entry, self.standard) for entry in self.entries]

    def control(self, tool: str, path: Path, defect: str, check) -> None:
        saved = self.root / (path.name + '.saved')
        shutil.copyfile(path, saved)
        self.assertEqual(check(), [], f'{tool}: initial green')
        path.write_text(defect)
        try:
            red = check()
            self.assertTrue(red, f'{tool}: planted defect must fail')
            self.assertTrue(any(finding.tool == tool for finding in red), str(red))
        finally:
            shutil.copyfile(saved, path)
        self.assertEqual(check(), [], f'{tool}: restored green')
        print(f'{tool}: red -> restore by copy -> green', flush=True)

    def test_clang_format(self) -> None:
        self.control('clang-format', self.source, 'int main(){return 0;}\n', lambda: format_file(self.scope, 'main.cpp', self.tools, False))

    def test_clang_tidy(self) -> None:
        self.control('clang-tidy', self.source, 'int main() { int *pointer = 0; return pointer == 0; }\n', lambda: tidy(self.scope, self.entries, self.tools, self.build, False))

    def test_policy_inventory(self) -> None:
        inventory = require([self.tools['clang-tidy'], '--list-checks', f'--config={TIDY_CONFIG}'], self.root)
        self.assertIn('bugprone-use-after-move', inventory)
        self.assertIn('modernize-use-trailing-return-type', inventory)
        for family in POLICY_FAMILIES:
            self.assertFalse(any(line.strip().startswith(family + '-') for line in inventory.splitlines()), family)

    def test_textual_pch(self) -> None:
        project = self.root / 'CMakeLists.txt'
        project.write_text(project.read_text() + 'target_precompile_headers(probe PRIVATE <vector>)\n')
        require([self.tools['cmake'], '-S', str(self.root), '-B', str(self.build)], self.root)
        import shlex

        entry = next(item for item in json.loads((self.build / 'compile_commands.json').read_text()) if item['file'] == str(self.source))
        entry['arguments'] = shlex.split(entry['command'])
        original = dict(entry)
        self.assertTrue(tidy(self.scope, [original], self.tools, self.build, False))
        entry = diagnostic_entry(entry, self.standard)
        self.assertEqual(tidy(self.scope, [entry], self.tools, self.build, False), [])
        print('PCH: missing binary red -> textual header green', flush=True)

    def test_real_cmake_variants_fill_coverage(self) -> None:
        extra = self.root / 'extra.cpp'
        extra.write_text('auto extra() -> int { return 1; }\n')
        self.scope.lines['extra.cpp'] = None
        with self.assertRaises(Failure):
            database(self.scope, self.build)
        project = self.root / 'CMakeLists.txt'
        project.write_text(project.read_text() + 'if(EXTRA)\nadd_library(extra OBJECT extra.cpp)\nendif()\n')
        variant = self.build / 'lintmax-variants/extra'
        require([self.tools['cmake'], '-S', str(self.root), '-B', str(variant), '-G', 'Ninja', '-DEXTRA=ON'], self.root)
        self.assertEqual({Path(entry['file']).name for entry in database(self.scope, self.build)}, {'main.cpp', 'extra.cpp'})
        saved = self.root / 'cache.saved'
        cache = variant / 'CMakeCache.txt'
        shutil.copyfile(cache, saved)
        cache.write_text('CMAKE_HOME_DIRECTORY:INTERNAL=/wrong/source\n')
        try:
            with self.assertRaises(Failure):
                database(self.scope, self.build)
        finally:
            shutil.copyfile(saved, cache)
        self.assertEqual(len(database(self.scope, self.build)), 2)
        print('CMake variants: missing coverage red -> real configure green; wrong source red -> copy restore green', flush=True)

    def test_cppcheck(self) -> None:
        self.control('cppcheck', self.source, 'int main() { int *pointer = nullptr; return *pointer; }\n', lambda: cppcheck(self.scope, self.entries, self.tools, self.build))

    def test_iwyu(self) -> None:
        self.control('IWYU', self.source, '#include <vector>\nint main() { return 0; }\n', lambda: includes(self.scope, self.entries, self.tools['include-what-you-use'], False))

    def test_iwyu_addition_stays_in_preamble(self) -> None:
        self.scope.lines = {'main.cpp': [(3, 3)]}
        saved = self.source.read_bytes()
        report = {str(self.source.resolve()): [('add', 0, '#include <vector>')]}
        with patch('lintmax_cpp.includes.suggestions', return_value=report):
            self.assertTrue(includes(self.scope, self.entries, self.tools['include-what-you-use'], True))
        self.assertEqual(self.source.read_bytes(), saved)

    def test_qmllint(self) -> None:
        self.control('qmllint', self.qml, 'import QtQuick\nItem { width: missingName }\n', lambda: qmllint(self.scope, self.tools, False))

    def test_qmlformat(self) -> None:
        formatted = require([self.tools['qmlformat'], '--ignore-settings', '--normalize', '--newline', 'unix', '--indent-width', '4', '--column-width', '123', str(self.qml)], self.root)
        self.qml.write_text(formatted)
        self.control('qmlformat', self.qml, 'import QtQuick\nItem{width:1}\n', lambda: format_file(self.scope, 'Probe.qml', self.tools, False))

    def test_qml_partial_reordering_is_atomic(self) -> None:
        self.qml.write_text('import QtQuick\nItem {\n    function probe() { return 1 }\n    property int count: 0\n}\n')
        self.scope.lines = {'Probe.qml': [(3, 3)]}
        saved = self.qml.read_bytes()
        self.assertTrue(format_file(self.scope, 'Probe.qml', self.tools, True))
        self.assertEqual(self.qml.read_bytes(), saved)

    def test_categories(self) -> None:
        categories = qml_categories(self.tools['qmllint'], self.root)
        self.assertIn('compiler', categories)
        self.assertIn('QtDesignStudio.ImperativeCodeNotEditableInVisualDesigner', categories)
        self.assertIn('Quick.attached-property-reuse', categories)
        self.assertEqual(qmllint(self.scope, self.tools, False), [])

    def test_cmake_qml_imports(self) -> None:
        module = self.build / 'imports/Probe/Elements'
        module.mkdir(parents=True)
        directory = module / 'qmldir'
        directory.write_text('module Probe.Elements\nProbeItem 1.0 ProbeItem.qml\n')
        variant = self.build / 'lintmax-variants/extra/imports/Other/Elements'
        variant.mkdir(parents=True)
        (variant / 'qmldir').write_text('module Other.Elements\n')
        self.assertEqual(qml_imports(self.build), [str(self.build / 'imports')])
        (module / 'ProbeItem.qml').write_text('import QtQuick\nItem {}\n')
        self.qml.write_text('import QtQuick\nimport Probe.Elements 1.0\nProbeItem {}\n')
        check = lambda: qmllint(self.scope, self.tools, False, self.build)
        saved = self.root / 'qmldir.saved'
        shutil.copyfile(directory, saved)
        self.assertEqual(check(), [])
        directory.unlink()
        try:
            self.assertTrue(check())
        finally:
            shutil.copyfile(saved, directory)
        self.assertEqual(check(), [])
        print('QML imports: missing module red -> copy restore green', flush=True)

    def test_qml_autofix_with_unicode(self) -> None:
        self.qml.write_text('import QtQuick\nItem { id: root; property string label: "😀"; property int foo: 42; Item { height: foo } }\n')
        self.assertTrue(qmllint(self.scope, self.tools, False))
        qmllint(self.scope, self.tools, True)
        self.assertIn('height: root.foo', self.qml.read_text())
        self.assertEqual(qmllint(self.scope, self.tools, False), [])

    def test_config_cannot_disable(self) -> None:
        (self.root / '.clang-tidy').write_text('Checks: "-*"\n')
        (self.root / '.clang-format').write_text('DisableFormat: true\n')
        (self.root / '.qmllint.ini').write_text('[Warnings]\nUnqualified=disable\n')
        (self.root / '.qmlformat.ini').write_text('[General]\nIndentWidth=19\n')
        self.source.write_text('int main(){int *pointer=0;return pointer==0;}\n')
        self.qml.write_text('import QtQuick\nItem{width:missingName}\n')
        self.assertTrue(tidy(self.scope, self.entries, self.tools, self.build, False))
        self.assertTrue(format_file(self.scope, 'main.cpp', self.tools, False))
        self.assertTrue(qmllint(self.scope, self.tools, False))
        self.assertTrue(format_file(self.scope, 'Probe.qml', self.tools, False))

    def test_suppression_tokens(self) -> None:
        self.source.write_text('const char* label = R"(NOLINT clang-format off)";\n')
        self.qml.write_text('import QtQuick\nItem { property string label: "qmllint disable" }\n')
        self.control('policy', self.source, '// NOLINT\n', lambda: suppressions(self.scope))
        self.control('policy', self.qml, '// qmllint disable\n', lambda: suppressions(self.scope))
        self.control('policy', self.source, '#pragma clang diagnostic ignored "-Wunused"\n', lambda: suppressions(self.scope))

    def test_suppression_blocks_are_independent(self) -> None:
        self.source.write_text('// NOLINTBEGIN\n// clang-format off\n// clang-format on\nauto main() -> int { return 0; }\n// NOLINTEND\n')
        self.scope.lines = {'main.cpp': [(4, 4)]}
        self.assertTrue(suppressions(self.scope))
        self.source.write_text('#pragma clang diagnostic ignored "-Wunused"\n#pragma clang diagnostic push\n#pragma clang diagnostic pop\nauto main() -> int { return 0; }\n')
        self.assertTrue(suppressions(self.scope))

    def test_scope(self) -> None:
        self.source.write_text('int *upstream = 0;\nint main(){return 0;}\n')
        self.scope.lines = {'main.cpp': [(2, 2)]}
        findings = tidy(self.scope, self.entries, self.tools, self.build, False)
        self.assertFalse(any(finding.line == 1 for finding in findings), str(findings))
        self.assertTrue(format_file(self.scope, 'main.cpp', self.tools, False))
        format_file(self.scope, 'main.cpp', self.tools, True)
        self.assertEqual(self.source.read_text().splitlines()[0], 'int *upstream = 0;')

    def test_child_absence(self) -> None:
        for tool in ('clang-format', 'qmlformat', 'qmllint', 'clang-tidy', 'cppcheck', 'include-what-you-use'):
            broken = dict(self.tools)
            broken[tool] = str(self.root / 'missing')
            if tool in ('clang-format', 'qmlformat'):
                action = lambda: format_file(self.scope, 'main.cpp' if tool == 'clang-format' else 'Probe.qml', broken, False)
            elif tool == 'qmllint':
                action = lambda: qmllint(self.scope, broken, False)
            elif tool == 'clang-tidy':
                action = lambda: tidy(self.scope, self.entries, broken, self.build, False)
            elif tool == 'cppcheck':
                action = lambda: cppcheck(self.scope, self.entries, broken, self.build)
            else:
                action = lambda: includes(self.scope, self.entries, broken[tool], False)
            with self.subTest(tool=tool):
                self.assertTrue(attempt(tool, action))


if __name__ == '__main__':
    unittest.main(verbosity=2)
