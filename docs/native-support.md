# Native support

Status: native crashes fail the gate. No exception covers these inputs.
Tool versions: LLVM 23.1.7; IWYU 0.27.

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
Recursion remains checked; a crash cannot count as a completed analysis.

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
Tool updates require these inputs to finish before fork coverage can include their contexts.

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

The fork's compiler resolves its actual macros, frameworks, and forced includes before Cppcheck analyzes project bodies.
Original file and line markers preserve changed-line scope.
Every project header remains represented, including headers marked as system headers.
External implementations use Cppcheck's shipped standard and Qt library models.
[Cppcheck's manual](https://cppcheck.sourceforge.io/manual.html#include-paths), lines 355–361, recommends library models instead of standard-library bodies.
The `--cppcheck-build-dir` option preserves whole-program checks with parallel analysis; manual lines 407–413 define that requirement.

The project-configuration stub's real context retains 218 project files and completes analysis through this frontend.
Evidence: `.work/project-preprocessed-run5.log` and `.work/project-preprocessed-run5/err`.
Native builtin refusal, compiler resolution, a null dereference, and copy restoration form the frontend control.
Removing a changed header from the retained manifest makes coverage incomplete.
Each submitted context also requires execution evidence; well-formed empty XML cannot grant coverage by itself.
Attributed parser failures affect their own contexts; unattributed failures trigger isolated probes.
Every native failure still fails the gate. Complete fork coverage remains required.

Eight coverage guards have negative mutation controls; each detected defect passes after copy restoration.
Evidence: `.work/mutations-run5/audit.json` and each control's red and restored logs.
