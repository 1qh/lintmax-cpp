# Strictness

Status: bounded policy. Fork adoption requires complete coverage and zero findings.
Family audit: LLVM 23.1.7, 2026-12-10.
Objective-C++ exception audit: 2026-12-11.

Enable every quality check. Exclude named codebase policy families through this gate alone.
Project settings and source suppressions cannot change this selection.
New checks within enabled families enter automatically.
Audit family membership and exceptions on every tool update.

## Codebase policies

[LLVM 23.1.7 family definitions](https://github.com/llvm/llvm-project/blob/llvmorg-23.1.7/clang-tools-extra/docs/clang-tidy/index.rst#L67-L98)
provide these descriptions. Counts use the installed tool inventory.

| Family | Checks | Documentation line | Named policy |
| - | -: | -: | - |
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
Evidence artifacts: `.work/legacy/lintmax-cpp-libc-conflict.log`, `.work/legacy/lintmax-cpp-return-conflict.log`.

## Individual exceptions

| Rule | Correct reproducer | Conflict | Decision |
| - | - | - | - |
| clang-diagnostic-c++98-compat | `auto main() -> int { return 0; }` | Standard trailing returns require C++11; modernize demands them. | Keep modernize; diagnose newest accepted standard. |
| clang-diagnostic-c++98-compat-pedantic | `using Count = long long;` | The current standard provides `long long`; C++98 lacks it. | Keep standard integer types; diagnose newest accepted standard. |
| misc-no-recursion / Objective-C++ on LLVM 23.1.7 | [Exact-class dispatch](objc-dispatch.md); compiler and runtime exit 0 | Nonrecursive dynamic dispatch crashes the check in `handleSCC`. | Exclude only this check in Objective-C++ contexts on this version. C and C++ retain it. |
| misc-include-cleaner / contexts assigned to IWYU | [Associated headers and 50 opposing edits](include-advice.md#include-ownership) | Cleaner demands direct includes that IWYU removes or rejects providers IWYU requires. | IWYU owns these contexts because it maps public providers and checks headers. Keep cleaner elsewhere. |
| misc-include-cleaner / required headers | [Implicit member access](include-advice.md#required-headers), LLVM 23.1.7 | Removing the reported header makes `shared_ptr::element_type` incomplete. | Retain only compiler-proven required headers; other findings remain enabled. |
| IWYU / required include removals | Same input, IWYU 0.27 | Removal advice can discard definitions required for member access. | Retain a header only when its removal fails compilation and the original context passes. |

Reproduce with LLVM 23.1.7:

```sh
clang++ -std=c++26 -Weverything -Werror -fsyntax-only trailing.cpp
clang++ -std=c++26 -Weverything -Werror -Wno-c++98-compat -fsyntax-only longlong.cpp
```

Both inputs are valid current C++. Compatibility warnings demand another language version.
Observed evidence: `.work/legacy/lintmax-cpp-exception-evidence/trailing.log` and `.work/legacy/lintmax-cpp-exception-evidence/longlong.log`.

```text
error: trailing return types are incompatible with C++98 [-Werror,-Wc++98-compat]
error: 'long long' is incompatible with C++98 [-Werror,-Wc++98-compat-pedantic]
```

Gate diagnostics use `-Wno-c++98-compat -Wno-c++98-compat-pedantic` after enabling every warning.
Command-only warnings receive `-Wno-missing-include-dirs`, `-Wno-missing-sysroot`, and `-Wno-unused-command-line-argument`.
These diagnose compilation arguments rather than source; all source warnings remain errors.
Category definitions: [Clang diagnostic reference](https://clang.llvm.org/docs/DiagnosticsReference.html#wmissing-include-dirs).
LLVM 23.1.7 control: valid `auto main() -> int { return 0; }` with `-I absent -L absent -lunused`.
Strict compilation rejects these ignored paths; the diagnostic adapter accepts them while a planted null-pointer defect still fails clang-tidy.
Evidence: `.work/run16-red.log` and `.work/run16-green.log`; re-audit these categories on every LLVM update.
No project option grants another exception. Review both exceptions with each LLVM update.
The Objective-C++ exception is version-bound; every other LLVM version restores the check before re-audit.
Language applicability follows [native support](native-support.md#language-applicability); unsupported files never count as judged.

## Formatter ownership

Upstream's formatter owns layout on exactly the files judged by the upstream style stage.
Existing files receive findings and fixes only on changed lines; added files receive whole-file checks.
Scope follows [fork ownership](fork-scope.md); formatter ownership grants no authority over untouched upstream lines.
clang-format and qmlformat yield their layout checks only on those files because opposite layout rules cannot share one result.
Every non-layout check remains enabled with its original scope and severity.
Project configuration cannot grant this exception; the gate selects files through its upstream stage.
Review this exception whenever an upstream formatter or either gate formatter updates.

| Losing rule | Evidence | Retained rule and reason |
| - | - | - |
| clang-format / layout on upstream-judged files | LLVM 23.1.7 places access labels at column 3; Uncrustify 0.84.0 requires column 1. | Upstream checkcodestyle.cmake; upstream style remains the fork's mandatory floor. |
| qmlformat / layout on upstream-judged files | Same ownership rule applies only when upstream actually judges QML. MuseScore's current stage judges no QML. | Upstream layout where applicable; every uncovered QML file still receives qmlformat. |

Minimal correct header:

```cpp
class Probe
{
public:
    auto value() -> int;
};
```

Upstream form passes the layout gate. clang-format's column-3 form fails upstream style.
Copy restoration returns layout checks to green; a QML format defect still fails qmlformat.
The real-engine control requires complete C++ analyzer coverage across source and header despite the formatter exception.
Coverage reports list yielded files separately; zero formatter eligibility never claims those files were judged twice.
Fix reapplies upstream layout after semantic edits to keep its final output under the same policy.
Evidence: `.work/tests-run4-final.log` and `.work/run4-layout-proof.json`.

## QML compiler exceptions

Qt 6.12.1's runtime supports JavaScript exception handling; its ahead-of-time compiler lacks these operations.
Rule `compiler` remains enabled at error. Exact reports below receive exceptions only on Qt 6.12.1.
Every Qt update requires a fresh audit.

| Rule and operation | Evidence | Reason |
| - | - | - |
| compiler / generate_SetUnwindHandler | Valid `try/finally` below; runtime exit 0 | Install exception handling for valid JavaScript. |
| compiler / generate_UnwindDispatch | Same input and runtime proof | Complete valid exception handling. |
| compiler / generate_UnwindToLabel | Same input and runtime proof | Preserve the return through `finally`. |
| compiler / generate_GetException | Same input and runtime proof | Preserve JavaScript exception state. |
| compiler / generate_SetException | Same input and runtime proof | Preserve JavaScript exception state. |

```qml
import QtQuick
Item {
    id: root
    function guarded(): int {
        try { return 1 } finally { console.log("finally ran") }
    }
    Component.onCompleted: {
        const result = root.guarded()
        if (result !== 1)
            throw new Error("wrong result")
        console.log("runtime-guarded=1")
        Qt.quit()
    }
}
```

Qt's `qml` executes this input with `QT_QPA_PLATFORM=offscreen` and prints `runtime-guarded=1`.
With every category at error, `qmllint` reports six unsupported-operation diagnostics covering the five operations above.
Evidence: `.work/legacy/lintmax-cpp-qml-raw.json`, `.work/legacy/lintmax-cpp-qml-runtime-proof.log`.
Matching requires rule `compiler` and an exact unsupported-operation message, optionally prefixed with the compiled function name.
Crashes, unexpected statuses, and other compiler reports fail.
The real-engine control requires this input green, an unknown identifier red, and copy restoration green.

## Verification contract

- Gate `lite` against its upstream merge base with the fork's CMake database.
- Generate CMake source prerequisites; fabricated compilation commands cannot grant coverage.
- Keep scoped fixes in feature commits owned by litebranch.
- Git self-updates restart across commits; hosted controls exercise current main on schedule.

Local tests pass, including every engine's red, copy restore, green control.

Release gate runs after rebase and before compile or packaging.
Its refusal test requires wrong-branch, configure, and gate failures to write FAILED and prevent publication.
No MuseScoreLite publication is authorized.
