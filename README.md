# lintmax-cpp

Maximum-strictness C++ and QML gate. One command. MIT.

Bounded policy excludes other codebases' house rules. Fork adoption requires complete file coverage.
See [strictness decision](docs/strictness.md) before adoption.

Sibling contract: [lintmax-py](https://github.com/1qh/lintmax-py), [lintmax-go](https://github.com/1qh/lintmax-go).
Also: [lintmax](https://github.com/1qh/lintmax), [lintmax-rs](https://github.com/1qh/lintmax-rs), [lintmax-cs](https://github.com/1qh/lintmax-cs).

## Install

Python 3.13+, Git, Homebrew, and a CMake configure required.

```sh
uv tool install git+https://github.com/1qh/lintmax-cpp
cmake -S . -B build.release -DCMAKE_EXPORT_COMPILE_COMMANDS=ON -DMUSE_COMPILE_USE_UNITY=OFF
lintmax-cpp fix
```

Tool refresh installs newest stable LLVM, cppcheck, IWYU, Qt Declarative, and Uncrustify through Homebrew.
Homebrew on macOS or Linux owns installation; other package managers lack an implemented adapter.
Missing tools, failed refreshes, stale registry packages, invalid reports, and incomplete analysis fail closed.

## Commands

| Command | Behavior |
| - | - |
| `lintmax-cpp fix [path]` | Default. Format, apply scoped fixes, then run full gate. |
| `lintmax-cpp check [path]` | Same checks; target source remains read-only. |
| `lintmax-cpp version` | Package version. |
| `lintmax-cpp rules` | Installed clang-tidy checks, QML categories, and stage policy. |

Successful gates print exactly `ok` to stdout and exit 0. Failure prints findings to stderr and exits 1.
An upstream release ahead of Homebrew produces one informational stderr line; it does not fail the gate.
Argument errors exit 2. Introspection prints requested data.
Native verdicts use a [content cache](docs/cache.md) beneath each project's gitignored `.work/lintmax-cpp/cache/`.
Gate reports, temporary files, and refresh stamps live under `.work/` in a source checkout.
Installed gates use `.work/` beneath the invocation directory.
`LINTMAX_CPP_WORK` selects an absolute artifact root; release wiring selects `~/lintmax-cpp/.work/`.
Child temporary directories inherit that root. Package managers retain their installation directories.
Each analysis retains separate compilation and dependency manifests; concurrent runs cannot overwrite another run's evidence.
Each C++ stage retains findings and completed contexts as soon as that stage finishes.
Compiler inputs, native reports, and per-context IWYU results remain available after analysis exits.

Artifact roots inside a checkout must contain no tracked files; the checkout root itself cannot hold gate artifacts.
Generated gate inputs never reenter source discovery.
Counts bind to the source version and digest; an edit or commit during analysis invalidates every count.
Use an immutable worktree when feature work continues in parallel.

```sh
lintmax-cpp check /path/to/fork --base upstream/4.7 --head lite --build /path/to/fork/build.release
lintmax-cpp check . --report .work/lintmax-cpp.json
```

`--head` requires that branch checked out. `--base` resolves its merge base with the selected head.
Changed lines include pending worktree fixes. Added files receive whole-file checks.
Without `--base`, tracked and unignored new files receive whole-file checks.
Deleted lines create no diagnostic locations. Missing branches and databases fail; they never mean zero findings.
`--report` writes coverage, counts, findings, gate version, and clang-tidy policy beneath the artifact root.
`rules --cmake-include` prints the packaged MuseScore CMake hook path.
Each tool reports judged, eligible, and touched files, plus submitted and completed compilation contexts.
Formatter coverage also lists `yielded` files and their `layout_owner`; yielded files never count as formatter judgments.
Deletion-only changes remain touched files; own diagnostics require surviving changed lines.
Upstream style scans every touched file; only changed-line differences become findings.
Incomplete analysis never reports complete coverage.
Compiler languages define tool applicability; each unsupported file names its language and gate-owned documentation.
`context_indices` joins submitted translation units to the dependency inventory; unsupported files never count as judged.
Version-bound C/C++ limits for Cppcheck and IWYU expire on update; unknown versions attempt the full scope.
Incomplete tool counts are `null`; analysis failures remain explicit findings.
Machine reports require their documented containers and diagnostic fields; malformed schemas cannot mean zero findings.
QML syntax errors block analysis even outside changed lines.

## Gate

| Stage | Policy |
| - | - |
| Upstream style | Run upstream-base `checkcodestyle.cmake` over all touched C++ files in one isolated scan; reject changed-line diffs. |
| Source policy | Reject scoped source suppressions; project rule settings have no authority. |
| clang-format | Explicit gate style; changed-line mode; no project style inheritance; upstream-owned layout yields. |
| clang-tidy | Wildcard quality checks, gate-owned codebase policy exclusions and version-bound Objective-C++ exception, `WarningsAsErrors: '*'`, all headers, system headers; changed-line filter. |
| Compiler diagnostics | `-Weverything -Werror`; remove project warning suppressions; newest standard accepted by fork compiler; documented C++98 compatibility exceptions. |
| cppcheck | `--enable=all --inconclusive --check-level=exhaustive --force`; compiler preprocessing, shipped library models, whole-program analysis; XML findings filtered to changed locations. |
| IWYU | All suggestions; compilation entry's standard and diagnostics; changed include removals; additions require changed symbol uses. |
| qmllint | Discover every installed warning category, including plugins and disabled defaults; elevate each to error. |
| qmlformat | Ignore project settings; normalize with Qt's parser; compare changes against scope; upstream-owned layout yields. |

Configure the fork itself to produce `compile_commands.json`; synthetic databases are rejected without CMake configure evidence.
IWYU uses [generated Qt mappings](docs/qt-mappings.md) from each compilation context's Qt headers, cached by Qt version and generator identity.
Standard-library mappings and compiler-verified include removals follow [include advice](docs/include-advice.md).
Compilation entries follow [Clang's database specification](https://clang.llvm.org/docs/JSONCompilationDatabase.html#format).
Both command strings and argument arrays work; relative working directories start at the database directory.
Symlink paths retain their spelling; optional output fields survive normalization.
Generated source paths remain valid entries before generation; missing inputs still fail dependency analysis and receive no coverage.
Explicit include and framework paths survive every diagnostic adapter, including broad paths that expose conflicting dependencies.
Compiler processes discard ambient include variables and `CCC_OVERRIDE_OPTIONS`; diagnostic entries disable implicit driver configuration files.
Compiler builtin and SDK headers remain available through normal driver discovery.
Input contract and mutation controls: [compilation inputs](docs/compilation.md).
Isolated scan names cover extra suffixes and uppercase variants; target filenames remain exact.
Missing generated CMake sources fail the gate; prepare their build prerequisites before invoking it.
Diagnostic commands replace binary precompiled headers with CMake's textual header because diagnostics raise the language standard.
The style clone materializes committed floor assets and scoped source copies; unrelated project files remain absent.
One Git probe identifies every formatting change; findings name each changed file.

The compiler resolves forced includes before Cppcheck; Clang tools retain explicit frontend includes to avoid incompatible binary PCH discovery.
Cppcheck receives every project body from the real compiler's preprocessing, with original file and line markers.
Shipped standard and Qt library models represent external implementations, following Cppcheck's documented include guidance.
Changed project headers remain included even when the compiler marks them as system headers.
Directive preservation lets shipped standard, Qt, and GoogleTest models expand library macros.
Unchanged GoogleTest and GoogleMock bodies use those models; changed vendor headers retain their bodies.
Coverage requires each changed dependency in that context's retained source manifest.
One analysis shares a path cache across compiler outputs; each later analysis starts fresh.

Parallel Cppcheck uses a build directory to retain whole-program analysis.
An attributed parser failure removes coverage from its own context; unassigned failures require isolated context probes.
Every submitted context must appear in Cppcheck's execution output before receiving coverage.
Models load from the managed installation inside a private analysis directory; project `qt.cfg`, `std.cfg`, and `googletest.cfg` files have no authority.

LLVM's dependency scanner reads every CMake compilation context with the diagnostic language standard.
Each scan resolves repeated dependency paths once and retains its raw report plus cache metrics.
Changed sources retain their contexts; header configurations receive a deterministic covering set for clang-tidy and IWYU.
Cppcheck retains every affected context for whole-program checks.
Selection records changed lines, emitted lines, and lines without emitted tokens in [coverage artifacts](docs/context-cover.md).
Missing changed sources and headers unreachable from every compilation context fail.
Every selected compilation context must finish before its files count as judged.
The warning-prefix control requires changed defects remain visible after 30 upstream warnings.
Supplemental fork configurations under `build.release/lintmax-variants/*` fill missing source entries.
Each requires its own CMake cache naming the same source root; primary entries retain their original compilation context.
Diagnostic copies preserve build inputs while raising warnings and the C++ standard.
The packaged MuseScore CMake hook supplies inactive sources and an orphan header through their real owning targets.
Tool execution failures remain failures even when another stage cannot run.
IWYU attempts every context with bounded concurrency; one failure cannot hide later contexts.
Native stages run in sequence; each pool uses measured idle capacity with one core reserved.
The dependency scanner uses that same idle-core policy before native analysis.
Missing CPU metadata fails the gate. [Resource guards](docs/resources.md) cover every native worker site.

Child deadlines measure CPU progress across each process tree; continued work extends the progress window.
Starved attempts retry after idle-core admission; stalled children fail with retained output and a named reason.

Upstream style runs first. Unit and visual tests remain mandatory release gates outside this static gate.
Upstream style owns layout on exactly the files it judges, including touched files without surviving changed lines.
MuseScore's upstream stage judges C++ and headers; QML remains subject to qmlformat.
clang-tidy, cppcheck, IWYU, qmllint, and source policy retain their full scope.
Fix reapplies scoped upstream layout after semantic fixes; check rejects changed-line upstream reformat diffs.

Formatting fixes stay inside changed lines. Edits crossing that boundary remain findings.
clang-tidy replacements require every affected line in scope; overlapping fixes fail.
IWYU's native use diagnostics attribute include and declaration suggestions to changed symbol uses.
Gate analysis uses current-tree reports; explicit comparison reproductions retain original upstream diagnostics.
Preexisting suggestions outside touched files remain upstream's responsibility.
Existing-file findings and fixes require changed lines; added files receive whole-file checks. See [fork scope](docs/fork-scope.md).
Analysis errors outside changed lines still fail when they prevent analysis of our changes.
cppcheck's location-free `checkersReport` information record describes coverage; diagnostic records remain findings.
`noValidConfiguration` prevents coverage credit even when Cppcheck exits zero.
Internal AST failures and critical checker reports also prevent coverage credit.
Applicable native failures fail analysis; [native support](docs/native-support.md) documents language limits and the bounded dispatch exception.

## Adoption research

Live registry and release checks: 2026-12-11. Versions below record research; runtime versions float.
Every job compares two maintained engines or records maintenance limits.
Context scan inventory checked 2026-12-18: LLVM 23.1.8 upstream, released 2026-12-15; Homebrew offers 23.1.7, released 2026-12-02.
The installer version governs execution; upstream lag remains informational.

| Job | Pick, newest stable release | Alternative, newest release | Reason |
| - | - | - | - |
| C++ diagnostics | LLVM clang-tidy 23.1.7, 2026-12-02 | GCC analyzer 16.2, 2026-08-07 | LLVM supplies check inventory, compilation databases, line filters, and fixits. GCC lacks equivalent fix coverage. |
| C++ format | LLVM clang-format 23.1.7, 2026-12-02 | Uncrustify 0.84.0, 2026-11-29 | clang-format supplies line ranges. Uncrustify remains MuseScore's mandatory style floor. |
| Independent analysis | cppcheck 2.22.0, 2026-09-19 | GCC analyzer 16.2, 2026-08-07 | cppcheck supplies independent analysis, inconclusive findings, and exhaustive checking. GCC remains compiler-coupled. |
| Includes | IWYU 0.27, 2026-10-05 | clangd include-cleaner 23.1.7, 2026-12-02 | IWYU supplies batch include and declaration replacements. clangd supplies editor diagnostics and navigation. |
| QML diagnostics | Qt qmllint 6.12.1, 2026-11-24 | Qt QML language server 6.12.1, 2026-11-24 | qmllint supplies batch reports and severity controls. Language server targets editors. |
| QML format | Qt qmlformat 6.12.1, 2026-11-24 | qmlfmt 1.1.4, 2023-03-29 | Qt maintains parser and formatter together. qmlfmt's latest repository push is 2025-06-09; release cadence trails Qt. |
| Suppression tokens | Pygments 2.21.0, 2026-08-17 | tree-sitter-language-pack 2.1.0, 2026-12-08 | Both support C++ and QML. Lexing suffices for comments and pragmas; Pygments avoids parser downloads. |
| Include coverage | LLVM clang-scan-deps 23.1.7, 2026-12-02 | LLVM compiler `-M`, same release | Shared scanning visits every context and records includes. Separate driver probes repeat preprocessing. |
| Header configurations | LLVM pp-trace callbacks with Clang `PreprocessOnlyAction` plus expanded output 23.1.8, 2026-12-15 | Clang `-frewrite-includes` and default pp-trace AST action, same release | Callbacks preserve active directives and evaluated branches. Rewritten text retains disabled branches and unexpanded macros. The default AST action rejects unrelated semantic errors. |

Release sources: [LLVM](https://github.com/llvm/llvm-project/releases/latest),
[GCC](https://gcc.gnu.org/gcc-16/), [cppcheck](https://github.com/danmar/cppcheck/releases/latest),
[Uncrustify](https://github.com/uncrustify/uncrustify/releases/latest), [IWYU](https://include-what-you-use.org/),
[Qt](https://www.qt.io/blog/qt-6.12.1-released), [qmlfmt](https://github.com/jesperhh/qmlfmt/releases/latest).
Lexer sources: [Pygments registry](https://pypi.org/pypi/Pygments/json),
[supported lexers](https://pygments.org/docs/lexers/),
[tree-sitter registry](https://pypi.org/pypi/tree-sitter-language-pack/json).
cppcheck's GitHub release date precedes its 2026-09-20 distribution listing; GitHub release timestamp governs this table.

Tool documentation: [clang-tidy](https://clang.llvm.org/extra/clang-tidy/),
[pp-trace](https://clang.llvm.org/extra/pp-trace.html),
[clang-format](https://clang.llvm.org/docs/ClangFormat.html),
[cppcheck](https://cppcheck.sourceforge.io/manual.pdf),
[IWYU](https://github.com/include-what-you-use/include-what-you-use/blob/master/docs/IWYUManual.md),
[qmllint](https://doc.qt.io/qt-6/qtqml-tooling-qmllint.html),
[qmlformat](https://doc.qt.io/qt-6/qtqml-tooling-qmlformat.html).

## Updates

Tool refresh checks upstream releases and package registry versions at least daily.
Homebrew's installable stable versions govern package and binary checks for LLVM, cppcheck, IWYU, Qt Declarative, and Uncrustify.
Upstream tags remain release information; versions Homebrew cannot install never become requirements.
One stderr line lists every upstream release ahead of its installer; cached lookups retain that information between daily refreshes.
Package inventory changes invalidate the daily stamp immediately; refresh updates, installs, upgrades, and verifies actual binaries against the refreshed registry.
An installed package or binary behind that registry fails unless the upgrade brings it current.
LLVM's current stable major supplies clang-tidy, clang-format, and clangd together.
IWYU must match that major. Qt Declarative supplies qmllint and qmlformat together.
Wildcard check selection and discovered QML categories inherit new rules automatically.
No project option can disable refresh, analysis, severity, or rule selection.
Scheduled CI installs the current gate checkout and refreshes tools daily; real-engine tests expose upstream breaks.
CI caches Homebrew downloads and refreshes the toolchain before every test run.
Hosted CI uses macOS 26 on ARM because Homebrew's current stable tools require maintained bottle builders.
Git-installed gates reinstall floating main through `uv tool install --force --upgrade` daily and restart when their commit changes.
Python dependencies follow versions available to uv's installer; independent upstream tags cannot reject its successful resolution.
Installation revision constraints cannot prevent forward updates.
Local source installations run that checkout; scheduled CI always checks out the current gate.
Missing self-update provenance, updater, or failed upgrade fails the gate.
Upstream breakage requires a forward fix; no downgrade or relaxed check is permitted.

## Exceptions

Gate-owned exceptions and codebase policy exclusions live in [strictness](docs/strictness.md), with evidence and review conditions.
Individual rules leave only with correct minimal input, observed false-positive evidence, and a documented reason.
Project configuration and inline suppressions cannot grant exceptions.

## Proof

```sh
uv sync
GH_TOKEN="$(gh auth token)" uv run python -m unittest discover -s tests -v
uv run --with ty ty check src tests
```

Tests execute real engines. Each tool receives a planted defect, red assertion, restoration by copy, and green assertion.
Local proofs use an authenticated GitHub CLI credential for release lookups; hosted CI supplies `GH_TOKEN`.
The style fixture fetches pinned upstream assets once and mirrors their transport locally; formatter rules and refusal assertions remain intact.
Release controls execute the repository fixture by default because sibling working trees can change independently.
`MSLITE_RELEASE_SCRIPT` selects external wiring; comparison reads its repository's committed `HEAD`.
Additional guards cover project overrides, wrapped QML category names, changed-line scope, and missing child tools.
No missing-engine skips.
Real-engine controls require full context coverage. Fork adoption remains unproven; no clean-fork proof applies.
