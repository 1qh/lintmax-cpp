# Native support

Status: applicable native failures fail the gate. One version-bound clang-tidy exception covers proven nonrecursive Objective-C++ dispatch.
Tool versions: LLVM 23.1.7; Cppcheck 2.23.0; IWYU 0.27.

## Objective-C recursion

```objc
__attribute__((objc_root_class))
@interface Probe
- (int)sum:(int)value;
@end
@implementation Probe
- (int)sum:(int)value { return value ? value + [self sum:value - 1] : 0; }
@end
```

Clang accepts this input. `clang-tidy --checks=-*,misc-no-recursion` crashes with signal 11.
C and C++ recursion remain checked. Objective-C++ on LLVM 23.1.7 uses the [documented exception](objc-dispatch.md).
A crash from any enabled check cannot count as a completed analysis.
LLVM 23.1.8 crashes in [NoRecursionCheck::handleSCC](https://github.com/llvm/llvm-project/issues/254758).
The gate reports the check, file, exit status and upstream issue.
It reruns only that context with the remaining checks to collect their findings.
Neither result earns completion or enters the verdict cache.

## Language applicability

Compiler jobs supply their language through LLVM's dependency report; filenames never substitute for that evidence.
Cppcheck 2.22.0 and 2.23.0, plus IWYU 0.27, judge C/C++ contexts, including their headers.
Their Objective-C and Objective-C++ contexts are inapplicable; reports name every affected file, language, and this documentation pointer.
Headers with C/C++ contexts still receive every applicable C/C++ analysis.
Language limits expire with the tool version; an update attempts the full scope before a fresh audit.

[Cppcheck's manual](https://cppcheck.sourceforge.io/manual.html#introduction), introduction line 3, defines its scope as C/C++ code.
The real C++ control completes analysis; the valid Objective-C++ app-menu hook instead reports `syntaxError` and critical checker errors.
Evidence: `.work/cppcheck-applicability-run5/positive/result.json` and `.work/cppcheck-applicability-run5/objective-cpp/result.json`.

Cppcheck 2.23.0 completes the real C++ fixture and rejects the valid Objective-C++ dispatch fixture with `syntaxError` and critical checker errors.
Clang completes both compilation contexts; Cppcheck completes only the C++ context before applying its audited language limit.
The limit applies only to 2.22.0 and 2.23.0; every other version attempts both languages before re-audit.
Evidence: `.work/run5-cppcheck-2.23-audit.json` and `test_native_language_applicability_and_dispatch_exception` in `tests/test_engines.py`.

[Swift's IWYU guide](https://github.com/swiftlang/swift/blob/main/docs/HowToGuides/RunningIncludeWhatYouUse.md#L179), line 179, states:
“We filter out Objective-C files because IWYU does not support Objective-C.”
[IWYU's Objective-C support request](https://github.com/include-what-you-use/include-what-you-use/pull/853) remains open.
The pinned IWYU source assertion below confirms the unsupported cast kind.

MuseScoreLite at `dce6441609666865337a6ef644e154a15df9a361` has 171 changed C++ family files across 957 affected contexts.
Clang applies to all 171. Cppcheck and IWYU apply to 168 files through 953 C++ contexts.
Four Objective-C++ contexts include three inapplicable changed files and unchanged `macosrecentfilescontroller.mm`:

| File | Inapplicable tools | Documentation |
| - | - | - |
| src/app/internal/platform/macos/macosbackground.mm | Cppcheck 2.23.0; IWYU 0.27 | Manual introduction line 3; Swift guide line 179 |
| src/appshell/internal/platform/macos/macosappmenumodelhook.mm | Cppcheck 2.23.0; IWYU 0.27 | Same language limits |
| src/framework/ui/view/platform/macos/macosmainwindowbridge.mm | Cppcheck 2.23.0; IWYU 0.27 | Same language limits |

These are input applicability counts; completed analysis and finding counts require a finished gate.
Configuration reports keep inactive changed lines explicit; they never count as covered.
Evidence: `.work/run18-cover-v3/verified-8leavlsq/gap-summary.json` and `.work/run18-cover-v3/verified-8leavlsq/verdict.json`.

## Objective-C bridge casts

```objc
#import <Cocoa/Cocoa.h>
auto convert(void* value) -> NSView* { return (__bridge NSView*)value; }
```

Clang accepts this input. IWYU aborts with signal 6.
Its assertion names `TODO(csilvers): for objc and clang lang extensions`.
[IWYU 0.27](https://github.com/include-what-you-use/include-what-you-use/blob/0.27/iwyu.cc#L1947-L1957) rejects Objective-C cast kinds explicitly.
Disabling forward declarations does not fix the fork's assertion.

## Reproduction

Save each input as a separate `.mm` file.
Use the current macOS SDK and a macOS 14 deployment target:

```sh
sdk=$(xcrun --show-sdk-path)
clang++ -std=c++2c -isysroot "$sdk" -mmacosx-version-min=14.0 -fsyntax-only recursive-method.mm
clang-tidy recursive-method.mm --checks=-*,misc-no-recursion --warnings-as-errors='*' -- -std=c++2c -isysroot "$sdk" -mmacosx-version-min=14.0
clang++ -std=c++2c -isysroot "$sdk" -mmacosx-version-min=14.0 -fsyntax-only bridge-cast.mm
include-what-you-use -std=c++2c -isysroot "$sdk" -mmacosx-version-min=14.0 bridge-cast.mm
```

Evidence: `.work/objc-crash-control/results.json`, compiler output, and native crash logs in the same directory.
Tool updates restore full applicability before a fresh audit; excluded contexts never contribute judged coverage.

## Cppcheck importers

Cppcheck 2.22.0's native project importer cannot resolve the fork's Qt framework macro context.
Native and Qt-library probes both report syntax errors and no valid configuration.
The experimental Clang importer loses required driver flags from the compilation database.
A compiler wrapper preserving the complete CMake context reaches another failure:

```text
internalAstError: Bailing out from analysis: Processing Clang AST dump failed: invalid AST location: <<scratch space>
```

Clang 23.1.7 accepts that context. Cppcheck's checker report confirms critical errors.
Neither importer grants complete coverage for the original compilation database. No parser failure can become a clean finding count.
Evidence: `.work/cppcheck-rescan.json` and `.work/cppcheck-clang-context.err`.

## Compiler preprocessing

The fork's compiler resolves directives, frameworks, and forced includes before Cppcheck analyzes project bodies.
`-fdirectives-only` preserves macro definitions for Cppcheck's own expansion and shipped models.
Original file and line markers preserve changed-line scope.
Every changed project header remains represented, including headers marked as system headers.
External implementations use Cppcheck's shipped standard, Qt, and GoogleTest library models.
Unchanged GoogleTest and GoogleMock headers use those models; include roots require their actual public headers.
Changed vendor headers retain their bodies, so a library name cannot hide changed defects.
Managed `std.cfg`, `qt.cfg`, and `googletest.cfg` supply macro models; project files cannot replace them.
Managed models expand arguments before token pasting through generated forwarding macros because nested arguments require expansion.
The generated GoogleTest model retains every shipped definition and body; project files cannot replace it.
[Cppcheck's manual](https://cppcheck.sourceforge.io/manual.html#include-paths), lines 355–361, recommends library models instead of standard-library bodies.
The `--cppcheck-build-dir` option preserves whole-program checks with parallel analysis; manual lines 407–413 define that requirement.

The project-configuration stub's real context retains 218 project files and completes analysis through this frontend.
Evidence: `.work/project-preprocessed-run5.log` and `.work/project-preprocessed-run5/err`.
Native builtin refusal, compiler resolution, a null dereference, and copy restoration form the frontend control.
Removing a changed header from the retained manifest makes coverage incomplete.
Each submitted context also requires execution evidence; well-formed empty XML cannot grant coverage by itself.
Attributed parser failures affect their own contexts; unattributed failures trigger isolated probes.
Every applicable native failure still fails the gate. Complete applicable coverage remains required.

Eight coverage guards have negative mutation controls; each detected defect passes after copy restoration.
Evidence: `.work/mutations-run5/audit.json` and each control's red and restored logs.

Qt macro annotations and GoogleTest bodies retain null-dereference controls, with copy restoration required.
Three source mutations remove directive preservation, vendor modeling, or changed-header retention.
Each must fail its control; copy restoration must pass.
Evidence: `.work/model-mutations-run5/verdict.json` and per-control logs.
