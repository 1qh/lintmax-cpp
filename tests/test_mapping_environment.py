from __future__ import annotations

import json
import os
import tempfile
import unittest
import venv
from pathlib import Path
from unittest.mock import patch

from lintmax_cpp.process import WORK
from lintmax_cpp.qt import generated_mapping
from lintmax_cpp.standard import apple_mapping


class MappingEnvironmentTests(unittest.TestCase):
    def test_generators_ignore_poisoned_python_environment(self) -> None:
        with tempfile.TemporaryDirectory(dir=WORK) as temporary:
            root = Path(temporary)
            prefix = root / "venv"
            venv.create(prefix, symlinks=True)
            headers = root / "QtCore"
            headers.mkdir()
            (headers / "QObject").write_text('#include "qobject.h"\n', encoding="utf-8")
            (headers / "qobject.h").write_text("struct QObject {};\n", encoding="utf-8")
            directory = root / "cache/iwyu/fixture"
            directory.mkdir(parents=True)
            script = directory / "iwyu-mapgen-apple-libc.py"
            payload = [{"include": ["<private.h>", "private", "<public.h>", "public"]}]
            script.write_text(f"import encodings\nprint({json.dumps(json.dumps(payload))})\n", encoding="utf-8")
            environment = {"PYTHONHOME": str(headers), "PYTHONPATH": str(headers), "VIRTUAL_ENV": str(prefix)}
            with (
                patch.dict(os.environ, environment),
                patch("sys.executable", str(prefix / "bin/python")),
                patch("lintmax_cpp.standard.WORK", root),
                patch("lintmax_cpp.qt.WORK", root),
                patch("lintmax_cpp.standard.tool_version", return_value="fixture"),
                patch("lintmax_cpp.qt.qt_generator", return_value=script),
            ):
                for kind in ("apple", "qt"):
                    with self.subTest(generator=kind):
                        mapping = (
                            apple_mapping(headers, "fixture", cxx=False)
                            if kind == "apple"
                            else generated_mapping(headers, "fixture", "fixture")
                        )
                        assert json.loads(mapping.read_text(encoding="utf-8")) == payload
