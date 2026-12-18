from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import sys
import time
from functools import cache
from pathlib import Path
from time import monotonic
from typing import Any
from urllib.parse import urljoin, urlsplit

from .process import WORK, Failure, require

FORMULAE = ("llvm", "cppcheck", "include-what-you-use", "qtdeclarative", "uncrustify")
TOOLS = (
    "clang-tidy",
    "clang-format",
    "clangd",
    "clang",
    "clang++",
    "clang-scan-deps",
    "clang-apply-replacements",
    "pp-trace",
    "cppcheck",
    "include-what-you-use",
    "qmllint",
    "qmlformat",
    "uncrustify",
    "cmake",
)
VERSION_PATTERNS = {
    "clang-format": r"clang-format\s+version\s+(\d+(?:\.\d+)+)",
    "clang-tidy": r"LLVM\s+version\s+(\d+(?:\.\d+)+)",
    "clangd": r"clangd\s+version\s+(\d+(?:\.\d+)+)",
    "pp-trace": r"LLVM\s+version\s+(\d+(?:\.\d+)+)",
    "cppcheck": r"Cppcheck\s+(\d+(?:\.\d+)+)",
    "include-what-you-use": r"include-what-you-use\s+(\d+(?:\.\d+)+)",
    "uncrustify": r"Uncrustify[- ]+(\d+(?:\.\d+)+)",
}
REFRESH_SECONDS = 86400
HTTP_REDIRECTION = 300
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS = 5
LOOKUP_SECONDS = 60


@cache
def binary_identity(name: str, executable: str) -> tuple[str, str]:
    output = require([executable, "--version"], WORK)
    match = re.search(VERSION_PATTERNS[name], output, re.IGNORECASE)
    if not match:
        msg = f"{name}: invalid version report: {output}"
        raise Failure(msg)
    return str(match[1]), output


def tool_version(name: str, executable: str) -> str:
    return binary_identity(name, str(Path(executable).resolve()))[0]


def request_hop(url: str, headers: dict[str, str], timeout: float) -> bytes | str:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname is None:
        msg = f"unsupported release lookup URL: {url}"
        raise Failure(msg)
    connection_type = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    connection = connection_type(parsed.netloc, timeout=timeout)
    scoped_headers = dict(headers)
    if parsed.scheme != "https" or parsed.hostname != "api.github.com":
        scoped_headers.pop("Authorization", None)
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    try:
        connection.request("GET", path, headers=scoped_headers)
        with connection.getresponse() as response:
            return response_bytes(response, url)
    finally:
        connection.close()


def redirect_destination(response: http.client.HTTPResponse, url: str) -> str | None:
    if response.status not in REDIRECT_STATUSES:
        return None
    location = response.getheader("Location")
    if location in {None, ""}:
        msg = f"latest release lookup {url}: redirect without Location"
        raise Failure(msg)
    return urljoin(url, location)


def response_bytes(response: http.client.HTTPResponse, url: str) -> bytes | str:
    destination = redirect_destination(response, url)
    if destination is not None:
        return destination
    validate_response(response.status, url)
    return response.read()


def request_bytes(url: str, headers: dict[str, str]) -> bytes:
    deadline = monotonic() + LOOKUP_SECONDS
    for _ in range(MAX_REDIRECTS + 1):
        remaining = deadline - monotonic()
        if remaining <= 0:
            msg = f"latest release lookup {url}: deadline after {LOOKUP_SECONDS}s"
            raise Failure(msg)
        result = request_hop(url, headers, remaining)
        if isinstance(result, bytes):
            return result
        url = result
    msg = f"latest release lookup {url}: too many redirects; limit {MAX_REDIRECTS}"
    raise Failure(msg)


def validate_response(status: int, url: str) -> None:
    if status >= HTTP_REDIRECTION:
        msg = f"latest release lookup {url}: HTTP {status}"
        raise Failure(msg)


def fetch(url: str, *, as_text: bool = False) -> object:
    headers = {"User-Agent": "lintmax-cpp", "Accept": "text/html" if as_text else "application/json"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    parsed = urlsplit(url)
    if bool(token) and parsed.scheme == "https" and parsed.hostname == "api.github.com":
        headers["Authorization"] = f"Bearer {token}"
    try:
        content = request_bytes(url, headers)
        return content.decode("utf-8") if as_text else json.loads(content)
    except (http.client.HTTPException, OSError, ValueError) as error:
        msg = f"latest release lookup {url}: {error}"
        raise Failure(msg) from error


def qt_latest() -> str:
    url = "https://download.qt.io/official_releases/qt/"
    selected = ""
    for width in (2, 3):
        page = fetch(url, as_text=True)
        if not isinstance(page, str):
            msg = f"invalid Qt release directory: {url}"
            raise Failure(msg)
        versions = [
            str(version)
            for version in re.findall(r"""href=["'](\d+(?:\.\d+)+)/["']""", page)
            if len(version.split(".")) == width and (not selected or version.startswith(selected + "."))
        ]
        if not versions:
            msg = f"Qt stable releases absent from official directory: {url}"
            raise Failure(msg)
        selected = max(versions, key=lambda version: tuple(map(int, version.split("."))))
        url += selected + "/"
    return selected


def latest() -> dict[str, str]:
    versions = {}
    for formula, repo in (
        ("llvm", "llvm/llvm-project"),
        ("cppcheck", "danmar/cppcheck"),
        ("include-what-you-use", "include-what-you-use/include-what-you-use"),
        ("uncrustify", "uncrustify/uncrustify"),
    ):
        release = fetch(f"https://api.github.com/repos/{repo}/releases/latest")
        if not isinstance(release, dict) or not isinstance(release.get("tag_name"), str):
            msg = f"invalid latest release: {repo}"
            raise Failure(msg)
        tag = str(release["tag_name"])
        match = re.search(r"\d+(?:\.\d+)+", tag)
        if not match:
            msg = f"invalid release tag: {tag}"
            raise Failure(msg)
        versions[formula] = match[0]
    versions["qtdeclarative"] = qt_latest()
    return versions


def resolve_tools(bins: list[Path]) -> dict[str, str]:
    resolved = {}
    for tool in TOOLS:
        found = next((str(folder / tool) for folder in bins if (folder / tool).is_file()), None)
        if tool == "cmake" and found is None:
            found = shutil.which(tool)
        if found is None:
            msg = f"missing child tool: {tool}"
            raise Failure(msg)
        resolved[tool] = found
    return resolved


def verify_packages(inventory: dict[str, Any], expected: dict[str, str]) -> None:
    for formula in inventory["formulae"]:
        name = formula["name"]
        want = expected[name]
        installed = [entry["version"].split("_")[0] for entry in formula["installed"]]
        if want not in installed or formula["versions"]["stable"] != want:
            msg = f"{name}: require newest stable {want}; installed {installed}; registry {formula['versions']['stable']}"
            raise Failure(
                msg,
            )


def verify_binaries(resolved: dict[str, str], expected: dict[str, str], cache: Path) -> None:
    identities = {}
    for tool, formula in (
        ("clang-tidy", "llvm"),
        ("clang-format", "llvm"),
        ("clangd", "llvm"),
        ("pp-trace", "llvm"),
        ("cppcheck", "cppcheck"),
        ("include-what-you-use", "include-what-you-use"),
        ("uncrustify", "uncrustify"),
    ):
        identities[tool] = binary_identity(tool, str(Path(resolved[tool]).resolve()))
        if identities[tool][0] != expected[formula]:
            msg = f"{tool}: require newest stable {expected[formula]}; executable reports {identities[tool][0]}"
            raise Failure(msg)
    version = identities["include-what-you-use"][1]
    match = re.search(r"\b(?:LLVM|clang)\s+(?:version\s+)?(\d+)\.", version, re.IGNORECASE)
    if not match or match[1] != expected["llvm"].split(".")[0]:
        msg = f"include-what-you-use: LLVM major mismatch: {version.strip()}; require {expected['llvm']}"
        raise Failure(msg)
    for tool in ("qmllint", "qmlformat"):
        version = require([resolved[tool], "--version"], cache).strip()
        if version.split()[-1] != expected["qtdeclarative"]:
            msg = f"{tool}: require Qt {expected['qtdeclarative']}; found {version}"
            raise Failure(msg)


def installer_versions(inventory: dict[str, Any]) -> dict[str, str]:
    msg = "Homebrew stable inventory incomplete or invalid"
    versions: dict[str, str] = {}
    for formula in inventory["formulae"]:
        name, version = formula["name"], formula["versions"]["stable"]
        if not isinstance(name, str) or not isinstance(version, str) or not version:
            raise Failure(msg)
        versions[name] = version
    if set(versions) != set(FORMULAE):
        raise Failure(msg)
    return versions


def report_upstream_lag(expected: dict[str, str], upstream: dict[str, str]) -> None:
    lag = [
        f"{name} installer {version}; upstream {upstream[name]}"
        for name, version in sorted(expected.items())
        if tuple(map(int, upstream[name].split("."))) > tuple(map(int, version.split(".")))
    ]
    if lag:
        sys.stderr.write("lintmax-cpp: info: Homebrew release lag: " + " | ".join(lag) + "\n")


def ensure_latest() -> dict[str, str]:
    brew = shutil.which("brew")
    if brew is None:
        msg = "Homebrew required for floating stable toolchain; install https://brew.sh"
        raise Failure(msg)
    cache = WORK / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    stamp = cache / "toolchain.json"
    upstream_stamp = cache / "upstream.json"
    refresh = not stamp.exists() or not upstream_stamp.exists() or time.time() - stamp.stat().st_mtime >= REFRESH_SECONDS
    expected = {} if refresh else json.loads(stamp.read_text())
    inventory = json.loads(require([brew, "info", "--json=v2", *FORMULAE], cache))
    refresh = (
        refresh
        or installer_versions(inventory) != expected
        or any(
            expected.get(formula["name"]) not in [entry["version"].split("_")[0] for entry in formula["installed"]]
            for formula in inventory["formulae"]
        )
    )
    if refresh:
        require([brew, "update"], cache, timeout=1200)
        require([brew, "install", *FORMULAE], cache, timeout=3600)
        require([brew, "upgrade", *FORMULAE], cache, timeout=3600)
        inventory = json.loads(require([brew, "info", "--json=v2", *FORMULAE], cache))
        expected = installer_versions(inventory)
    upstream = latest() if refresh else json.loads(upstream_stamp.read_text())
    bins = [Path(require([brew, "--prefix", formula], cache).strip()) / "bin" for formula in FORMULAE]
    verify_packages(inventory, expected)
    resolved = resolve_tools(bins)
    verify_binaries(resolved, expected, cache)
    if refresh:
        upstream_stamp.write_text(json.dumps(upstream, sort_keys=True) + "\n")
        stamp.write_text(json.dumps(expected, sort_keys=True) + "\n")
    report_upstream_lag(expected, upstream)
    return resolved


def qml_categories(tool: str, cwd: Path) -> list[str]:
    text = require([tool, "--help"], cwd)
    control = re.search(r"^  --syntax <severity>( +)(\S)", text, re.MULTILINE)
    if not control:
        msg = "qmllint help lacks syntax category positive control"
        raise Failure(msg)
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
        msg = "qmllint category inventory lacks positive controls"
        raise Failure(msg)
    return sorted(set(names))
