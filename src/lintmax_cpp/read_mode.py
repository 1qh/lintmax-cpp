from __future__ import annotations

import ast
import json
import shlex
import shutil
from functools import cache
from pathlib import Path
from typing import cast

from .cache import (
    adapter_fragments,
    digest,
    executable_digest,
    executable_path,
    file_digest,
    locked,
    read_result,
    write_result,
)
from .driver_reader import adapted_source, driver_sources
from .native_kind import native_command_kind
from .process import WORK, Failure, compiler_require, require
from .trace_tool import linked_libraries

SOURCE = r"""
#include "clang/Options/Options.h"
#include "clang/Driver/Driver.h"
#include "clang/Driver/Compilation.h"
#include "clang/Frontend/TextDiagnosticPrinter.h"
#include "llvm/Option/Arg.h"
#include "llvm/Option/ArgList.h"
#include "llvm/Support/JSON.h"
#include "llvm/Support/FormatVariadic.h"
#include "llvm/Support/raw_ostream.h"
#include "llvm/Support/VirtualFileSystem.h"
#include "llvm/TargetParser/Host.h"
#include <algorithm>
#include <set>
#include <vector>
using namespace llvm;
using namespace llvm::opt;
bool outputArgument(const Arg* arg, bool relaxed);
bool configOutput(const InputArgList& arguments) {
  SmallVector<const char*> raw;
  for (unsigned i = 0; i < arguments.getNumInputArgStrings(); ++i) raw.push_back(arguments.getArgString(i));
  unsigned missingIndex = 0, missingCount = 0;
  auto parsed = clang::getDriverOptTable().ParseArgs(raw, missingIndex, missingCount);
  if (missingCount) return true;
  SmallVector<const char*> forwarded;
  bool output = false;
  for (const Arg* arg : parsed) {
    output |= outputArgument(arg, false);
    if (arg->getOption().matches(clang::options::OPT_Xclang)) forwarded.push_back(arg->getValue());
  }
  auto frontend = clang::getDriverOptTable().ParseArgs(forwarded, missingIndex, missingCount,
                                                     Visibility(clang::options::CC1Option));
  for (const Arg* arg : frontend) output |= outputArgument(arg, false);
  return output || missingCount;
}
class ConfigDiagnostics : public clang::TextDiagnosticPrinter {
public:
  bool failed = false;
  ConfigDiagnostics(clang::DiagnosticOptions& options) : TextDiagnosticPrinter(errs(), options) {}
  void HandleDiagnostic(clang::DiagnosticsEngine::Level level, const clang::Diagnostic& diagnostic) override {
    unsigned id = diagnostic.getID();
    failed |= id == clang::diag::err_drv_cannot_open_config_file ||
              id == clang::diag::err_drv_cannot_read_config_file ||
              id == clang::diag::err_drv_config_file_not_found || id == clang::diag::err_drv_duplicate_config;
    TextDiagnosticPrinter::HandleDiagnostic(level, diagnostic);
  }
};
bool expandConfigs(SmallVectorImpl<const char*>& arguments, BumpPtrAllocator& allocator, bool explicitConfig) {
  clang::DiagnosticOptions options;
  ConfigDiagnostics printer(options);
  IntrusiveRefCntPtr<clang::DiagnosticIDs> ids(new clang::DiagnosticIDs);
  clang::DiagnosticsEngine diagnostics(ids, options, &printer, false);
  clang::driver::Driver driver(arguments[0], sys::getDefaultTargetTriple(), diagnostics);
  driver.setCheckInputsExist(false);
  std::unique_ptr<clang::driver::Compilation> compilation(driver.BuildCompilation(arguments));
  bool loaded = !driver.getConfigFiles().empty();
  if (printer.failed || ((loaded || explicitConfig) && (!compilation || diagnostics.hasErrorOccurred()))) return false;
  if (loaded && configOutput(compilation->getInputArgs())) {
    ArgStringList rendered;
    for (const Arg* arg : compilation->getInputArgs()) arg->render(compilation->getInputArgs(), rendered);
    const char* compiler = arguments[0];
    arguments.clear();
    arguments.push_back(compiler);
    arguments.push_back("--no-default-config");
    StringSaver saver(allocator);
    for (const char* arg : rendered) arguments.push_back(saver.save(arg).data());
  }
  return true;
}
bool outputArgument(const Arg* arg, bool relaxed) {
  const auto& option = arg->getOption();
  return option.matches(clang::options::OPT_Action_Group) ||
      option.matches(clang::options::OPT_o) || option.matches(clang::options::OPT_MF) ||
      option.matches(clang::options::OPT_MT) || option.matches(clang::options::OPT_MQ) ||
      option.matches(clang::options::OPT_MD) || option.matches(clang::options::OPT_MMD) ||
      option.matches(clang::options::OPT_MJ) || option.matches(clang::options::OPT_dependency_file) ||
      option.matches(clang::options::OPT_dependency_dot) || option.matches(clang::options::OPT_module_dependency_dir) ||
      option.matches(clang::options::OPT_fmodule_output) || option.matches(clang::options::OPT_fmodule_output_EQ) ||
      option.matches(clang::options::OPT_diagnostic_serialized_file) ||
      option.matches(clang::options::OPT__serialize_diags) ||
      (relaxed && option.matches(clang::options::OPT_W_Joined) &&
       (StringRef(arg->getValue()) == "error" || StringRef(arg->getValue()) == "everything"));
}
int main(int argc, const char** argv) {
  if (argc < 4) return 4;
  bool relaxed = StringRef(argv[1]) == "1";
  SmallVector<const char*> expanded(argv + 3, argv + argc);
  if (expanded.empty()) return 4;
  BumpPtrAllocator allocator;
  bool cl = clang::driver::IsClangCL(clang::driver::getDriverMode(expanded[0], expanded));
  if (auto error = clang::driver::expandResponseFiles(expanded, cl, allocator)) {
    errs() << toString(std::move(error)) << "\n";
    return 5;
  }
  unsigned missingIndex = 0, missingCount = 0;
  auto preliminary = clang::getDriverOptTable().ParseArgs(ArrayRef(expanded).drop_front(), missingIndex, missingCount);
  if (missingCount) return 2;
  bool explicitConfig = preliminary.hasArg(clang::options::OPT_config);
  if (StringRef(argv[2]) == "clang" &&
      (explicitConfig || !preliminary.hasArg(clang::options::OPT_no_default_config)) &&
      !expandConfigs(expanded, allocator, explicitConfig)) return 6;
  std::vector<const char*> input(expanded.begin() + 1, expanded.end());
  auto driver = clang::getDriverOptTable().ParseArgs(input, missingIndex, missingCount);
  if (missingCount) return 2;
  std::set<unsigned> removed;
  std::vector<const char*> forwarded;
  std::vector<std::pair<unsigned, unsigned>> spans;
  unsigned delimiter = input.size();
  const auto& args = driver.getArgs();
  for (const Arg* arg : args)
    if (arg->getOption().matches(clang::options::OPT__DASH_DASH)) delimiter = arg->getIndex();
  for (unsigned i = 0; i < args.size(); ++i) {
    const Arg* arg = args[i];
    unsigned begin = arg->getIndex();
    unsigned end = i + 1 < args.size() ? args[i + 1]->getIndex() : input.size();
    end = std::min(end, delimiter);
    if (begin < delimiter && outputArgument(arg, relaxed))
      for (unsigned n = begin; n < end; ++n) removed.insert(n);
    if (begin < delimiter && arg->getOption().matches(clang::options::OPT_Xclang)) {
      forwarded.push_back(arg->getValue());
      spans.emplace_back(begin, end);
    }
  }
  auto cc1 = clang::getDriverOptTable().ParseArgs(forwarded, missingIndex, missingCount,
                                                Visibility(clang::options::CC1Option));
  if (missingCount) return 3;
  const auto& frontend = cc1.getArgs();
  for (unsigned i = 0; i < frontend.size(); ++i) {
    const Arg* arg = frontend[i];
    unsigned end = i + 1 < frontend.size() ? frontend[i + 1]->getIndex() : forwarded.size();
    if (outputArgument(arg, relaxed))
      for (unsigned n = arg->getIndex(); n < end; ++n)
        for (unsigned p = spans[n].first; p < spans[n].second; ++p) removed.insert(p);
  }
  json::Array output;
  output.push_back(expanded[0]);
  for (unsigned index = 0; index < input.size(); ++index)
    if (!removed.count(index)) output.push_back(input[index]);
  outs() << formatv("{0}\n", json::Value(std::move(output)));
}
"""


@cache
def llvm_prefix() -> Path:
    brew = shutil.which("brew")
    if brew is None:
        msg = "Homebrew required for native LLVM option parser"
        raise Failure(msg)
    prefix = Path(require([brew, "--prefix", "llvm"], WORK).strip())
    if not (prefix / "include/clang/Options/Options.inc").is_file():
        msg = "installed LLVM option registry missing"
        raise Failure(msg)
    return prefix


def build_parser(directory: Path, prefix: Path, flags: list[str], links: list[str], native_source: str) -> None:
    source = directory / "actions.cpp"
    source.write_text(native_source, encoding="utf-8")
    compiler = str(prefix / "bin/clang++")
    command = [compiler, "--no-default-config", *flags, str(source)]
    (directory / "compile_commands.json").write_text(
        json.dumps([{"directory": str(directory), "file": str(source), "arguments": command}]),
        encoding="utf-8",
    )
    compiler_require(
        [
            str(prefix / "bin/clangd"),
            "--enable-config=false",
            f"--check={source}",
            f"--compile-commands-dir={directory}",
            "--background-index=false",
            "--log=error",
        ],
        directory,
    )
    compiler_require(
        [*command, *links, "-lclang-cpp", f"-Wl,-rpath,{prefix / 'lib'}", "-o", str(directory / "actions")],
        directory,
    )


def validate_parser_sources(directory: Path, sources: Path, native_source: str) -> None:
    try:
        valid = (directory / "actions.cpp").read_text(encoding="utf-8") == native_source and (
            directory / "LICENSE.TXT"
        ).read_bytes() == (sources / "LICENSE.TXT").read_bytes()
    except OSError as error:
        msg = f"native LLVM option parser source missing: {error}"
        raise Failure(msg) from error
    if not valid:
        msg = "native LLVM option parser source or license checksum mismatch"
        raise Failure(msg)


def parser_build_identity(prefix: Path, version: str, flags: list[str], links: list[str], native_source: str) -> str:
    return digest({
        "source": native_source,
        "version": version,
        "flags": flags,
        "links": links,
        "recipe": adapter_fragments(ast.parse(Path(__file__).read_text(encoding="utf-8")), {"build_parser"}),
        "compiler": executable_digest(str(prefix / "bin/clang++")),
        "clangd": executable_digest(str(prefix / "bin/clangd")),
        "registry": file_digest(prefix / "include/clang/Options/Options.inc"),
        "libraries": linked_libraries(prefix / "lib"),
    })


@cache
def option_parser() -> str:
    prefix = llvm_prefix()
    configuration = str(prefix / "bin/llvm-config")
    version = require([configuration, "--version"], WORK).strip()
    sources, _ = driver_sources(WORK / "cache/tools/read-mode", version)
    native_source = adapted_source(SOURCE, sources / "Driver.cpp")
    flags = shlex.split(require([configuration, "--cxxflags"], WORK))
    links = shlex.split(require([configuration, "--ldflags", "--link-shared", "--libs", "--system-libs"], WORK))
    identity = parser_build_identity(prefix, version, flags, links, native_source)
    directory = WORK / "cache/tools/read-mode" / identity
    directory.mkdir(parents=True, exist_ok=True)
    binary = directory / "actions"
    with locked(directory):
        saved = read_result(directory)
        if saved is None:
            (directory / "LICENSE.TXT").write_bytes((sources / "LICENSE.TXT").read_bytes())
            build_parser(directory, prefix, flags, links, native_source)
            saved = {"binary": file_digest(binary)}
            write_result(directory, saved)
        if not binary.is_file() or saved.get("binary") != file_digest(binary):
            msg = "native LLVM option parser missing or checksum mismatch"
            raise Failure(msg)
        validate_parser_sources(directory, sources, native_source)
    return str(binary)


def parser_identity() -> dict[str, str]:
    binary = option_parser()
    return {"binary": executable_digest(binary), "build": Path(binary).parent.name}


def read_arguments(arguments: list[str], directory: Path, *, relaxed: bool = False) -> list[str]:
    if not arguments:
        msg = "native read-mode arguments lack compiler"
        raise Failure(msg)
    executable = str(executable_path(arguments[0], directory))
    kind = native_command_kind(executable, executable_digest(arguments[0], directory))
    try:
        normalized = json.loads(compiler_require([option_parser(), "1" if relaxed else "0", kind, *arguments], directory))
    except json.JSONDecodeError as error:
        msg = "native LLVM option parser returned invalid JSON"
        raise Failure(msg) from error
    if not isinstance(normalized, list) or not normalized or any(not isinstance(argument, str) for argument in normalized):
        msg = "native LLVM option parser returned invalid argument spans"
        raise Failure(msg)
    return cast("list[str]", normalized)
