# Compilation inputs

Candidate 0.1.33 covers compilation entries, compiler arguments and repository fixtures.

## Entry contract

[Clang's specification](https://clang.llvm.org/docs/JSONCompilationDatabase.html#format) defines command objects independently of source generation.
Missing generated sources remain valid entries; dependency analysis fails until those sources exist.
Absent inputs never receive coverage or disappear from the context inventory.

Argument arrays take precedence over command strings; empty arrays fail rather than selecting another command.
Command strings use shell quoting without shell expansion.
Relative working directories start at the database directory, including supplemental databases.
Symlink spelling and parent segments survive normalization because resolving them can change relative include semantics.
Output metadata survives normalization because multiple contexts may compile the same source differently.
Source selection compares canonical identities while preserving original working directories and compiler argument spelling.

Owner: `src/lintmax_cpp/compilation.py::normalize_entry`.
Both primary and supplemental databases use that owner through `compilation_entries`.

## Include contract

Seven argument adapters preserve explicit includes: diagnostic entry, scanner entry, IWYU, Cppcheck, preprocessing, baseline mapping, and include-removal trials.
Baseline mapping changes a path only when its corresponding baseline file exists.
Cppcheck's generated analysis source retains compiler preprocessing; its final command needs no original include search paths.

Compiler children discard `CPATH`, `C_INCLUDE_PATH`, `CPLUS_INCLUDE_PATH`, `OBJC_INCLUDE_PATH`, and `OBJCPLUS_INCLUDE_PATH`.
They also discard `CCC_OVERRIDE_OPTIONS`, which can change arguments outside the compilation database.
Native children pin TMPDIR to the gate's work directory because compiler builds create temporary objects.

Native children omit `UV_`, `CODEX_`, `CLAUDE_`, and `ZELLIJ_` variables because tool-call and session metadata cannot configure compilation.
They also omit `AI_AGENT`, `BOOK_PY`, and `CLAUDECODE` launcher fields.
Cache identities use that same filtered environment because changing metadata must not discard unchanged native output.
SDK settings, HOME, locale, PATH and other native configuration remain inputs.
Controls preserve `PYTHONSAFEPATH` and `PYTHONDONTWRITEBYTECODE` because compiler wrappers can read them.
The class control covers 12 representative fields, including future prefix members.

Diagnostic entries disable implicit Clang driver configuration; explicit compilation arguments remain authoritative.
Builtin and SDK headers retain normal compiler discovery.
Managed LLVM preserves the original driver's installation directory because replacing the executable can otherwise select different standard-library headers.
IWYU analysis and its dependency probe use that same driver hint; removal trials keep the original compiler arguments.

No explicit include path is deleted to conceal dependency conflicts.
Argument transformations preserve inputs after `--`; diagnostic and trial options remain before the terminator.
Controls cover native `./-o` paths and literal token preservation because Clang itself rejects bare `-o` input names.

Read-only native probes remove output actions through LLVM's installed `getDriverOptTable`, including its `CC1Option` table for forwarded `-Xclang` arguments.
Existing object, assembly, and PCH actions cannot override the probe's `-M` or `-E` action.
Both driver and frontend tables remove output destinations and dependency emission options without consuming include operands that resemble flags.
These destinations include dependency files and graphs, module outputs, serialized diagnostics, and compilation database fragments.
Forced includes, explicit PCH inputs, language settings, and inputs after the parsed `--` terminator remain intact.
Clang's maintained `expandResponseFiles` expands nested response inputs under the compilation directory using the driver's quoting mode.

Owned probe flags precede original arguments; native option boundaries distinguish a terminator from an operand named `--`.
Native adapters require the compilation directory because response files and compiler lookup depend on it.
Command preparation warms the shared parser once, then uses idle cores with one core free.
Dependency preparation uses its own executor because analyzer stages have a separate budget.

Results retain input order because dependency manifests use context indices.
Directory controls place conflicting response files under both roots; the compilation directory owns resolution.
Preparation controls: `tests/test_native_commands.py`.

The compiler's actual version selects its family; GCC never loads Clang driver configurations, even through a symlink named `clang++`.
For Clang and IWYU, the maintained driver reads explicit and implicit configuration files before output actions are removed.
Only configuration-owned output options require materialization; benign configurations retain their original representation, independently of the command's original compile action.
Materialized commands disable default loading so probes cannot load those output actions again; native rendering preserves operands and argument terminators.
Configuration loading errors remain named failures, while unrelated driver validation does not change commands without configurations.

The option helper builds once under the project's work cache against the installed Homebrew LLVM registry and shared libraries.
Its identity includes native source, build recipe, compiler, registry contents, and linked libraries; missing tools or invalid parser output fail explicitly.
Configuration reading uses the installed version's maintained driver prefix through argument merging, then returns before working-directory changes and job construction.
The source recipe retains native mode selection, configuration discovery, expansion, merging, and CL pass-through parsing.
Source commits, checksums, license files, and extraction anchors remain validated; bootstrap drift fails before analysis.
Controls: `tests/test_read_mode.py`, including real Clang and GCC preprocessing, nested PCH response actions, and untouched driver/frontend output sentinels.

Scanner and clang-tidy entries use the same output normalizer before execution.
Controls require unchanged destination sentinels and visible null dereference findings.

IWYU retains the compilation entry's language standard, warning flags, and diagnostic options because include analysis requires the project's accepted language.
The diagnostic adapter stores those arguments before applying strict compiler settings; explicit precompiled headers become their existing textual includes.
Both current and baseline IWYU runs use those stored arguments; baseline path mapping covers each argument list.
Project warning errors remain errors, and semantic errors still block IWYU completion.

Clang-tidy starts with the newest accepted standard and strict warnings.
An upstream mixed-enum abort alone requires [a second complete analysis](fork-scope.md#analyzers).
Macro diagnostic ownership follows [expansion locations](fork-scope.md#analyzers); missing locations fail without stopping sibling contexts.
Command-only diagnostics do not judge source: missing include directories, missing sysroots, and unused command arguments remain excluded.
Explicit include and library paths remain unchanged; missing required headers and every source diagnostic still fail.
The real-engine scope control combines absent include and library paths with a planted source defect and copy restoration.

Mixed-enum bitwise operations accepted under GNU C++17 become ill-formed under C++26, independently of `-Werror`.
[Clang implements that language change](https://lists.llvm.org/pipermail/cfe-commits/Week-of-Mon-20231127/522115.html) through P2864R2.
Controls: `tests/test_iwyu_diagnostics.py`; mutations cover standard selection, warning preservation, baseline mapping, and dependency hashes.

Native compilation databases omit internal `lintmax-` fields because Clang's database reader rejects nested metadata.
Both scanner and clang-tidy database writers enforce that boundary; in-memory entries retain original IWYU arguments and cache data.
The scanner control plants nested metadata, runs the real engine, and rejects a mutation that leaks those fields.

The retained `recentfilescontroller.cpp` entry explicitly contains `-isystem /opt/homebrew/include` before diagnostic rewriting.
Its single-entry dependency scan fails through competing Qt include trees.
The current entry uses Boost's installation include directory; its single-entry scan completes.
The gate preserves both inputs exactly and rejects the conflicting context.

## Controls

`tests/test_compilation.py` covers generated paths, both command forms, relative directories, symlinks, invalid arrays, and six argument adapters.
A planted ambient `stddef.h` fails the real compiler; scanner, clang-tidy, IWYU, and preprocessing exclude that path.
A missing generated source still fails the real dependency scanner.

Eight source mutations require red results, restoration by copy, and green results.

| Guard | Kill-edit |
| - | - |
| Generated entry | Require source existence during entry normalization. |
| Relative directory | Ignore the entry's working directory. |
| Source selection | Compare lexical source paths against canonical identities. |
| Scanner environment | Call the unsanitized process helper. |
| clang-tidy environment | Call the unsanitized process helper. |
| IWYU environment | Call the unsanitized process helper. |
| Preprocessor environment | Call the unsanitized process helper. |
| Include arguments | Append an include path absent from the entry. |

Each mutation executes exactly one fixture test; skipped tests and import failures cannot prove a guard.
Proof index: `.work/run6-tests.log`; each control retains its own red and restored logs beneath `.work/compilation-controls-*`.
Historical and current single-entry inputs and outputs: `.work/run6-recentfiles-{historical,current}.{json,log}`.
Fork analyzer findings require a completed gate; [verification scope](verification.md) defines permitted probes.
