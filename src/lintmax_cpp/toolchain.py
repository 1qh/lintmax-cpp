from __future__ import annotations

import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from .process import Failure, WORK, require

FORMULAE = ("llvm", "cppcheck", "include-what-you-use", "qtdeclarative", "uncrustify")
TOOLS = ("clang-tidy", "clang-format", "clangd", "clang", "clang++", "clang-scan-deps", "clang-apply-replacements", "cppcheck", "include-what-you-use", "qmllint", "qmlformat", 'uncrustify', "cmake")


def fetch(url: str, *, as_text: bool = False) -> object:
    headers = {"User-Agent": "lintmax-cpp", "Accept": "text/html" if as_text else "application/json"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    parsed = urlsplit(url)
    if token and parsed.scheme == "https" and parsed.hostname == "api.github.com":
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read().decode('utf-8') if as_text else json.load(response)
    except urllib.error.HTTPError as error:
        error.close()
        raise Failure(f"latest release lookup {url}: {error}") from error
    except (OSError, ValueError) as error:
        raise Failure(f"latest release lookup {url}: {error}") from error


def qt_latest() -> str:
    url = 'https://download.qt.io/official_releases/qt/'
    selected = ''
    for width in (2, 3):
        page = fetch(url, as_text=True)
        if not isinstance(page, str):
            raise Failure(f'invalid Qt release directory: {url}')
        versions = [version for version in re.findall(r'''href=["'](\d+(?:\.\d+)+)/["']''', page) if len(version.split('.')) == width and (not selected or version.startswith(selected + '.'))]
        if not versions:
            raise Failure(f'Qt stable releases absent from official directory: {url}')
        selected = max(versions, key=lambda version: tuple(map(int, version.split('.'))))
        url += selected + '/'
    return selected


def latest() -> dict[str, str]:
    versions = {}
    for formula, repo in (("llvm", "llvm/llvm-project"), ("cppcheck", "danmar/cppcheck"), ("include-what-you-use", "include-what-you-use/include-what-you-use"), ('uncrustify', 'uncrustify/uncrustify')):
        release = fetch(f"https://api.github.com/repos/{repo}/releases/latest")
        if not isinstance(release, dict) or not isinstance(release.get("tag_name"), str):
            raise Failure(f"invalid latest release: {repo}")
        tag = str(release["tag_name"])
        match = re.search(r"\d+(?:\.\d+)+", tag)
        if not match:
            raise Failure(f"invalid release tag: {tag}")
        versions[formula] = match[0]
    versions['qtdeclarative'] = qt_latest()
    return versions


def resolve_tools(bins: list[Path]) -> dict[str, str]:
    resolved = {}
    for tool in TOOLS:
        found = next((str(folder / tool) for folder in bins if (folder / tool).is_file()), None)
        if tool == 'cmake' and not found:
            found = shutil.which(tool)
        if not found:
            raise Failure(f'missing child tool: {tool}')
        resolved[tool] = found
    return resolved


def ensure_latest() -> dict[str, str]:
    brew = shutil.which("brew")
    if not brew:
        raise Failure("Homebrew required for floating stable toolchain; install https://brew.sh")
    cache = WORK / 'cache'
    cache.mkdir(parents=True, exist_ok=True)
    stamp = cache / "toolchain.json"
    refresh = not stamp.exists() or time.time() - stamp.stat().st_mtime >= 86400
    if refresh:
        require([brew, "update"], cache, timeout=1200)
        require([brew, "install", *FORMULAE], cache, timeout=3600)
        require([brew, "upgrade", *FORMULAE], cache, timeout=3600)
    inventory = json.loads(require([brew, "info", "--json=v2", *FORMULAE], cache))
    expected = latest() if refresh else json.loads(stamp.read_text())
    bins = [Path(require([brew, "--prefix", formula], cache).strip()) / "bin" for formula in FORMULAE]
    for formula in inventory["formulae"]:
        name = formula["name"]
        want = expected[name]
        installed = [entry["version"].split("_")[0] for entry in formula["installed"]]
        if want not in installed or formula["versions"]["stable"] != want:
            raise Failure(f"{name}: require newest stable {want}; installed {installed}; registry {formula['versions']['stable']}")
    resolved = resolve_tools(bins)
    for tool in ("clang-tidy", "clang-format", "clangd", "include-what-you-use"):
        version = require([resolved[tool], "--version"], cache)
        match = re.search(r"(?:LLVM|clang|version)\s+(?:version\s+)?(\d+)\.", version, re.IGNORECASE)
        if not match or match[1] != expected["llvm"].split(".")[0]:
            raise Failure(f"{tool}: LLVM major mismatch: {version.strip()}; require {expected['llvm']}")
    for tool in ("qmllint", "qmlformat"):
        version = require([resolved[tool], "--version"], cache).strip()
        if version.split()[-1] != expected["qtdeclarative"]:
            raise Failure(f"{tool}: require Qt {expected['qtdeclarative']}; found {version}")
    if refresh:
        stamp.write_text(json.dumps(expected, sort_keys=True) + "\n")
    return resolved


def qml_categories(tool: str, cwd: Path) -> list[str]:
    text = require([tool, "--help"], cwd)
    control = re.search(r"^  --syntax <severity>( +)(\S)", text, re.MULTILINE)
    if not control:
        raise Failure("qmllint help lacks syntax category positive control")
    column = control.start(2) - text.rfind("\n", 0, control.start(2)) - 1
    chunks = re.split(r"\n(?=  (?:-\w, )?--)", text)
    names = []
    for chunk in chunks:
        option = re.sub(r"\s+", "", "".join(line[:column] for line in chunk.splitlines()))
        match = re.search(r"--([\w.-]+)<severity>", option)
        if not match:
            continue
        names.append(match[1])
    if "syntax" not in names or "unused-imports" not in names:
        raise Failure("qmllint category inventory lacks positive controls")
    return sorted(set(names))
