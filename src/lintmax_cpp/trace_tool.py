from __future__ import annotations

import ast
import json
import re
import shlex
from pathlib import Path
from typing import Any

from .cache import adapter_fragments, digest, executable_digest, file_digest, locked, read_result, write_result
from .process import WORK, Failure, compiler_require, require
from .toolchain import fetch, tool_version

SOURCE_FILES = ("PPTrace.cpp", "PPCallbacksTracker.cpp", "PPCallbacksTracker.h", "LICENSE.TXT")
ACTION_PATCHES = (
    ("class PPTraceAction : public ASTFrontendAction {", "class PPTraceAction : public PreprocessOnlyAction {"),
    (
        (
            "  std::unique_ptr<ASTConsumer> CreateASTConsumer(CompilerInstance &CI,\n"
            "                                                 StringRef InFile) override {"
        ),
        "  bool BeginSourceFileAction(CompilerInstance &CI) override {",
    ),
    ("    return std::make_unique<ASTConsumer>();", "    return PreprocessOnlyAction::BeginSourceFileAction(CI);"),
)
REPOSITORY = "https://api.github.com/repos/llvm/llvm-project"


def source_commit(version: str) -> str:
    record = fetch(f"{REPOSITORY}/git/ref/tags/llvmorg-{version}")
    for _ in range(5):
        if not isinstance(record, dict) or not isinstance(record.get("object"), dict):
            msg = "invalid LLVM source tag record"
            raise Failure(msg)
        target = record["object"]
        commit = target.get("sha")
        if not isinstance(commit, str) or re.fullmatch(r"[0-9a-f]{40}", commit) is None:
            msg = "invalid LLVM source commit identity"
            raise Failure(msg)
        if target.get("type") == "commit":
            return commit
        if target.get("type") != "tag":
            msg = "LLVM source tag does not name a commit"
            raise Failure(msg)
        record = fetch(f"{REPOSITORY}/git/tags/{commit}")
    msg = "LLVM source tag nesting exceeds five records"
    raise Failure(msg)


def patched_action(source: str) -> str:
    for before, after in ACTION_PATCHES:
        if source.count(before) != 1:
            msg = f"LLVM pp-trace preprocessing recipe changed: expected exactly one {before!r}"
            raise Failure(msg)
        source = source.replace(before, after)
    return source


def patched_tracker(source: str) -> str:
    anchor = '    return std::string("(none)");\n\n  if (Loc.isFileID()) {'
    if source.count(anchor) != 1:
        msg = "LLVM pp-trace source location recipe changed"
        raise Failure(msg)
    replacement = (
        '    return std::string("(none)");\n\n'
        "  Loc = PP.getSourceManager().getExpansionLoc(Loc);\n\n"
        "  if (Loc.isFileID()) {"
    )
    return source.replace(anchor, replacement)


def patched_resource(source: str, resource: str) -> str:
    anchor = "  std::error_code EC;"
    if source.count(anchor) != 1:
        msg = "LLVM pp-trace resource directory recipe changed"
        raise Failure(msg)
    argument = json.dumps("-resource-dir=" + resource)
    replacement = (
        "  Tool.appendArgumentsAdjuster(clang::tooling::getInsertArgumentAdjuster(\n"
        f"      {argument}, clang::tooling::ArgumentInsertPosition::BEGIN));\n\n" + anchor
    )
    return source.replace(anchor, replacement)


def transformed_sources(sources: Path) -> dict[str, str]:
    contents = {name: (sources / name).read_text(encoding="utf-8") for name in SOURCE_FILES}
    contents["PPTrace.cpp"] = patched_action(contents["PPTrace.cpp"])
    contents["PPCallbacksTracker.cpp"] = patched_tracker(contents["PPCallbacksTracker.cpp"])
    return contents


def source_inventory(directory: Path) -> dict[str, str]:
    try:
        return {name: file_digest(directory / name) for name in SOURCE_FILES}
    except OSError as error:
        msg = f"LLVM pp-trace source input missing: {error}"
        raise Failure(msg) from error


def trace_sources(root: Path, version: str) -> tuple[Path, dict[str, Any]]:
    directory = root / "sources" / version
    directory.mkdir(parents=True, exist_ok=True)
    with locked(directory):
        saved = read_result(directory)
        if saved is None:
            commit = source_commit(version)
            for name in SOURCE_FILES:
                relative = name if name == "LICENSE.TXT" else f"clang-tools-extra/pp-trace/{name}"
                source = fetch(f"https://raw.githubusercontent.com/llvm/llvm-project/{commit}/{relative}", as_text=True)
                if not isinstance(source, str) or not source:
                    msg = f"invalid LLVM source file: {relative}"
                    raise Failure(msg)
                (directory / name).write_text(source, encoding="utf-8")
            saved = {"version": version, "commit": commit, "sources": source_inventory(directory)}
            write_result(directory, saved)
        if saved.get("version") != version or saved.get("sources") != source_inventory(directory):
            msg = "LLVM pp-trace source checksum or version mismatch"
            raise Failure(msg)
        commit = saved.get("commit")
        if not isinstance(commit, str) or re.fullmatch(r"[0-9a-f]{40}", commit) is None:
            msg = "LLVM pp-trace cached source commit invalid"
            raise Failure(msg)
        return directory, saved


def linked_libraries(directory: Path) -> dict[str, str]:
    paths = {
        path.resolve()
        for prefix in ("libclang-cpp", "libLLVM")
        for path in directory.glob(prefix + "*")
        if path.name.endswith(".dylib") or ".so" in path.name
    }
    if not any(path.name.startswith("libclang-cpp") for path in paths):
        msg = "installed LLVM lacks shared libclang-cpp"
        raise Failure(msg)
    if not any(path.name.startswith("libLLVM") for path in paths):
        msg = "installed LLVM lacks shared libLLVM"
        raise Failure(msg)
    return {str(path): executable_digest(str(path)) for path in sorted(paths)}


def managed_resource(compiler: str) -> str:
    resource = compiler_require([compiler, "--no-default-config", "-print-resource-dir"], WORK).strip()
    if not (Path(resource) / "include/stdarg.h").is_file():
        msg = f"managed LLVM resource directory lacks stdarg.h: {resource}"
        raise Failure(msg)
    return resource


def trace_toolchain(tools: dict[str, str]) -> dict[str, Any]:
    configuration = Path(tools["clang++"]).resolve().parent / "llvm-config"
    if not configuration.is_file():
        msg = f"missing managed LLVM child tool: {configuration}"
        raise Failure(msg)
    versions = {
        "pp-trace": tool_version("pp-trace", tools["pp-trace"]),
        "clangd": tool_version("clangd", tools["clangd"]),
        "llvm-config": require([str(configuration), "--version"], WORK).strip(),
    }
    if len(set(versions.values())) != 1:
        msg = f"LLVM preprocessing trace tool version mismatch: {versions}"
        raise Failure(msg)
    return {
        "version": versions["pp-trace"],
        "compiler": executable_digest(tools["clang++"]),
        "clangd": executable_digest(tools["clangd"]),
        "llvm-config": executable_digest(str(configuration)),
        "cxxflags": shlex.split(require([str(configuration), "--cxxflags"], WORK)),
        "ldflags": shlex.split(
            require(
                [
                    str(configuration),
                    "--ldflags",
                    "--link-shared",
                    "--libs",
                    "--system-libs",
                ],
                WORK,
            ),
        ),
        "libraries": linked_libraries(configuration.parent.parent / "lib"),
        "resource": managed_resource(tools["clang++"]),
    }


def build_trace(tools: dict[str, str], toolchain: dict[str, Any], sources: Path, directory: Path) -> None:
    for name, content in transformed_sources(sources).items():
        rendered = patched_resource(content, toolchain["resource"]) if name == "PPTrace.cpp" else content
        (directory / name).write_text(rendered, encoding="utf-8")
    commands = [
        {
            "directory": str(directory),
            "file": str(directory / name),
            "arguments": [tools["clang++"], "--no-default-config", *toolchain["cxxflags"], "-c", str(directory / name)],
        }
        for name in ("PPTrace.cpp", "PPCallbacksTracker.cpp")
    ]
    (directory / "compile_commands.json").write_text(json.dumps(commands), encoding="utf-8")
    for command in commands:
        compiler_require(
            [
                tools["clangd"],
                "--enable-config=false",
                f"--check={command['file']}",
                f"--compile-commands-dir={directory}",
                "--background-index=false",
                "--log=error",
            ],
            directory,
        )
    library = str(Path(next(iter(toolchain["libraries"]))).parent)
    compiler_require(
        [
            tools["clang++"],
            "--no-default-config",
            *toolchain["cxxflags"],
            str(directory / "PPTrace.cpp"),
            str(directory / "PPCallbacksTracker.cpp"),
            *toolchain["ldflags"],
            "-lclang-cpp",
            f"-Wl,-rpath,{library}",
            "-o",
            str(directory / "pp-trace"),
        ],
        directory,
        timeout=1200,
    )


def build_recipe() -> str:
    source = Path(__file__).read_text(encoding="utf-8")
    return digest(adapter_fragments(ast.parse(source), {"build_trace"}))


def trace_identity(toolchain: dict[str, Any], source: dict[str, Any], action: str) -> str:
    return digest({"toolchain": toolchain, "source": source, "action": action, "recipe": build_recipe()})


def preprocessing_trace(tools: dict[str, str], folder: Path) -> str:
    if not folder.resolve().is_relative_to(WORK.resolve()):
        msg = "preprocessing trace diagnostics must remain under WORK"
        raise Failure(msg)
    folder.mkdir(parents=True, exist_ok=True)
    root = WORK / "cache/tools/pp-trace"
    toolchain = trace_toolchain(tools)
    sources, source = trace_sources(root, toolchain["version"])
    action = digest(transformed_sources(sources))
    identity = trace_identity(toolchain, source, action)
    directory = root / identity
    directory.mkdir(parents=True, exist_ok=True)
    binary = directory / "pp-trace"
    with locked(directory):
        saved = read_result(directory)
        if saved is None:
            build_trace(tools, toolchain, sources, directory)
            if tool_version("pp-trace", str(binary)) != toolchain["version"]:
                msg = "built preprocessing tracer reports a different LLVM version"
                raise Failure(msg)
            saved = {
                "binary": file_digest(binary),
                "source": source,
                "toolchain": toolchain,
                "generated-sources": source_inventory(directory),
            }
            write_result(directory, saved)
        if not binary.is_file() or saved.get("binary") != file_digest(binary):
            msg = "preprocessing tracer binary missing or checksum mismatch"
            raise Failure(msg)
        if saved.get("source") != source or saved.get("toolchain") != toolchain:
            msg = "preprocessing tracer source or toolchain identity mismatch"
            raise Failure(msg)
        if saved.get("generated-sources") != source_inventory(directory):
            msg = "preprocessing tracer generated source checksum mismatch"
            raise Failure(msg)
    (folder / "preprocessing-trace.json").write_text(
        json.dumps(
            {
                "binary": str(binary),
                "identity": identity,
                "source": source,
                "toolchain": toolchain,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return str(binary)
