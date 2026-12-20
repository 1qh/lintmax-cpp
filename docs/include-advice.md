# Include advice

IWYU retains its internal libc and libstdc++ mappings.
The selected libc++ installation supplies `libcxx.imp`; a missing mapping blocks analysis.
The compiler's resolved dependencies identify installations; ambient search paths supply no mapping input.
Apple SDK markers identify its include root because a context need not include `stdlib.h`.

[IWYU's mapping documentation](https://github.com/include-what-you-use/include-what-you-use/blob/0.27/docs/IWYUMappings.md)
defines internal mappings, `--mapping_file`, `--export_mappings`, and vendor generators.
[Apple's generator](https://github.com/include-what-you-use/include-what-you-use/blob/0.27/mapgen/iwyu-mapgen-apple-libc.py)
maps implementation headers to public headers from the selected SDK.
The gate runs that release's generator; no hand-written standard-header table enters analysis.
Python 3.13 supports the generator's syntax and path API.

C++ contexts compose Apple targets with IWYU's exported C-to-C++ mappings because libc++ owns the public facades.
Composition avoids contradictory visibility assignments for headers such as `wctype.h`.
Generated mappings remain beneath the artifact root, keyed by SDK contents, generator, and exported targets.
Both native and verdict cache keys include every mapping's contents.
Mapping prerequisite failures retain IWYU attribution and their underlying cause because blocked contexts require a named tool.

## Include ownership

[IWYU](https://github.com/include-what-you-use/include-what-you-use/blob/0.27/README.md) accepts a symbol's exporting header in the source or its associated header.
[Clang's cleaner](https://clang.llvm.org/extra/clang-tidy/checks/misc/include-cleaner.html) checks direct providers and unused includes in the main file.
[Core Guidelines SF.10](https://isocpp.github.io/CppCoreGuidelines/CppCoreGuidelines#Rs-implicit) rejects reliance on implicit includes.
SF.11 requires self-contained headers. Neither selects a tool.
IWYU owns shared contexts because it checks headers and maps public Qt, SDK and standard providers.
Cleaner retains contexts outside IWYU's selection. Review ownership with each tool update.

MuseScore `d6645495` supplies 50 opposing edits across 21 files compared with IWYU on `dce64416`.
Cleaner rejects 47 requested includes. Twelve line numbers match, 32 differ and three IWYU additions have no location.
Three missing providers reverse removals of `QtCore/qtmetamacros.h`, `io/path.h` and `io/iodevice.h`.
The Qt spelling differs. No same-line pair occurs among the 21 current IWYU findings.
Disagreement alone cannot establish which tool erred.

In `probe.cpp`, `probe.hpp` includes `public.hpp` and declares `Public value();`.
Cleaner demands another provider for the definition despite the associated header's explicit dependency.
IWYU accepts this contract. A planted unused include still requires one removal.

## Shared headers

[IWYU 0.27](https://github.com/include-what-you-use/include-what-you-use/blob/0.27/README.md#L309-L314) reports the input source and its associated headers by default.
Its manual, `include-what-you-use(1)`, describes `--check_also` under Options and `IWYU pragma: associated` under Pragma Comments.
Each extra glob adds matching files to the default reports.
The pragma can associate a differently named header. The source can rely on includes from its associated header.
`--no_comments` suppresses symbol explanations after includes. It cannot change file selection.
The parser strips explanations and retains line locations.
`--mapping_file` supplies provider rules. `--export_mappings` exports internal rules. Neither selects a reporting source.

Each scoped header has one vote among [selected contexts](context-cover.md) whose IWYU dependencies contain it.
Prefer the source with the same resolved directory and stem because module names can repeat.
Break ties by resolved source path, working directory and original IWYU argument list, in lexical order.
Use that same order for unpaired headers because IWYU requires a compilation context and worker order can vary.
Only the owner receives the header's `--check_also` glob. Discard implicit header reports from other sources.
Every selected source retains its own findings and dependency coverage.
For single-entry reproductions, compute owners across the selected inventory first. Give each replay its source and owned headers.
An isolated inventory makes its sole consumer the fallback owner.

MuseScore supplies seven shared headers across 17 inputs. Fourteen inputs disagree with applied advice from other contexts.
The owner decides additions and removals because each consumer exposes a different set of uses.
Two real IWYU fixtures cover paired and unpaired headers. Both reverse the entry order after applying edits.
Giving both sources every header restores a removed `struct Public;` on the second pass.
IWYU wraps a forward declaration in namespaces when printing a removal.
Fix accepts the exact class, struct or union declaration on the reported line inside those wrappers.
The namespace and adjacent declarations stay untouched. A different declaration still blocks the edit.

## Required headers

IWYU removal advice and clang-tidy's `misc-include-cleaner` receive compiler validation.
A virtual filesystem replaces the candidate include line with a blank line; source files remain untouched.
IWYU trials include its proposed additions because replacement providers can make a removal valid.
Trials accumulate accepted removals because two individually redundant includes can jointly provide a required definition.
IWYU repeats validation after line scoping because an untouched addition cannot support a changed removal.
Every selected IWYU consumer must compile with proposed header include removals before check or fix can request them.
Test and generated sources can compile without a definition required by another consumer.
Both piano keyboard and notation page controllers require `playback/iplaybackcontroller.h` for member access.
The entry's original language standard, diagnostic policy, includes, and forced includes govern each trial.
Compiler options remain before `--`; tokens after it retain their input spelling through every adapter.
A successful trial retains the removal finding.
A compiler error retains the header only after the original context compiles successfully.
Compiler crashes, missing inputs, and invalid original contexts remain failures.

LLVM 23.1.7 and IWYU 0.27 can miss full-definition uses through `shared_ptr::element_type`:

```cpp
#include "interface.hpp"
#include "owner.hpp"
void play() { owner()->play(); }
```

`interface.hpp` defines `Interface::play`; `owner.hpp` declares `Interface` and returns `std::shared_ptr<Interface>`.
Both headers use `#pragma once`; `owner.hpp` includes `<memory>`.
Clang accepts the context; removing `interface.hpp` diagnoses member access into an incomplete type.
The compiler proof retains this header while a separate unused header remains a removal finding.
Compiler validation retains independent unused-header findings.

## Controls

Owner: `tests/test_include_advice.py`.
Twenty source mutations require red, restoration by copy, and green.
Controls cover unlocated suggestions, both Qt discovery paths, standard mappings, SDK discovery, and GoogleTest argument expansion.
Removal controls cover IWYU, include cleaner, shared definitions, and changed-line scoping.
Argument controls cover option placement and terminators across diagnostic, scanner, IWYU, preprocessing, and compiler-trial adapters.
The real IWYU preamble control retains unplaceable additions as findings and preserves source bytes.
Mappings retain a planted missing `<vector>` finding and an unused `<memory>` removal.
Five GoogleTest macro fixtures retain planted array-overrun detection after nested arguments expand.
