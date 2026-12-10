# Strictness

Status: bounded policy approved. Fork proof pending.
Audit: LLVM 23.1.7, 2026-12-10.

Enable every quality check. Exclude named codebase policy families through this gate alone.
Project settings and source suppressions cannot change this selection.
New checks within enabled families enter automatically.
Audit family membership and exceptions on every tool update.

## Codebase policies

[LLVM 23.1.7 family definitions](https://github.com/llvm/llvm-project/blob/llvmorg-23.1.7/clang-tools-extra/docs/clang-tidy/index.rst#L67-L98)
provide these descriptions. Counts use the installed tool inventory.

| Family | Checks | Documentation line | Named policy |
| --- | ---: | ---: | --- |
| abseil | 20 | 70 | Abseil library |
| altera | 5 | 71 | OpenCL programming for FPGAs |
| android | 15 | 72 | Android |
| boost | 2 | 73 | Boost library |
| darwin | 2 | 80 | Darwin coding conventions |
| fuchsia | 9 | 81 | Fuchsia coding conventions |
| google | 20 | 82 | Google coding conventions |
| linuxkernel | 1 | 83 | Linux Kernel coding conventions |
| llvm | 15 | 84 | LLVM coding conventions |
| llvmlibc | 4 | 85 | LLVM-libc coding standards |
| zircon | 1 | 97 | Zircon kernel coding conventions |

These 94 checks encode other codebases' policies. The task explicitly excludes Altera alongside named codebase families.
Language, quality, standards, and generic API families remain enabled, including Objective-C, MPI, and OpenMP.

Minimal conflict evidence:

Command: `clang-tidy --checks='*' --warnings-as-errors='*'`.
Equivalent evidence configuration: `Checks: '*'`, `WarningsAsErrors: '*'`.

```cpp
int main() { return 0; }
```

`llvmlibc-implementation-in-namespace` demands `LIBC_NAMESPACE_DECL` around this standard application entry point.
Standard `main` stays in the global namespace.
`modernize-use-trailing-return-type` demands a trailing return.
After that fix, `fuchsia-trailing-return` prohibits the same syntax.
Excluding codebase families preserves modernize and the C++ Core Guidelines.
Evidence artifacts: `/tmp/lintmax-cpp-libc-conflict.log`, `/tmp/lintmax-cpp-return-conflict.log`.

## Individual exceptions

| Rule | Correct reproducer | Conflict | Decision |
| --- | --- | --- | --- |
| clang-diagnostic-c++98-compat | `auto main() -> int { return 0; }` | Standard trailing returns require C++11; modernize demands them. | Keep modernize; diagnose newest accepted standard. |
| clang-diagnostic-c++98-compat-pedantic | `using Count = long long;` | The current standard provides `long long`; C++98 lacks it. | Keep standard integer types; diagnose newest accepted standard. |

Reproduce with LLVM 23.1.7:

```sh
clang++ -std=c++26 -Weverything -Werror -fsyntax-only trailing.cpp
clang++ -std=c++26 -Weverything -Werror -Wno-c++98-compat -fsyntax-only longlong.cpp
```

Both inputs are valid current C++. Compatibility warnings demand another language version.
Observed evidence: `/tmp/lintmax-cpp-exception-evidence/trailing.log` and `/tmp/lintmax-cpp-exception-evidence/longlong.log`.

```text
error: trailing return types are incompatible with C++98 [-Werror,-Wc++98-compat]
error: 'long long' is incompatible with C++98 [-Werror,-Wc++98-compat-pedantic]
```

Gate diagnostics use `-Wno-c++98-compat -Wno-c++98-compat-pedantic` after enabling every warning.
No project option grants another exception. Review both exceptions with each LLVM update.

## Owed proof

- Gate current `lite` against its upstream merge base with the fork's CMake database.
- Generate CMake source prerequisites without fabricating compilation commands.
- Resolve scoped findings through feature commits.
- Verify cross-commit runtime self-update and scheduled hosted controls.

All 22 local tests pass, including every engine's red, copy restore, green control.

Release gate runs after rebase and before compile or packaging.
Its refusal test requires wrong-branch, configure, and gate failures to write FAILED and prevent publication.
No MuseScoreLite publication is authorized.
