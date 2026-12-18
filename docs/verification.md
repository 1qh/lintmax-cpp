# Verification

Scope: repository fixtures, fork dependency/configuration scans and single-entry reproductions.
MuseScoreLite gating and publication remain outside this run.
Lead owns commit and push. Candidate version: 0.1.29.
Context selection: [context cover](context-cover.md).
Native adapter identities: [cache](cache.md).
Generated diagnostic notes and raw-cache purity: `tests/test_macro_locations.py`.
Compilation contracts, seven argument adapters, and mutation controls: [compilation inputs](compilation.md).

## Policy

Python formatting follows lintmax-py, including double quotes.
Mutation controls instantiate TestCase directly because static-method lookup can invoke tests as factories.
Worker controls retain input indices because scheduling order can change result order.
Every lint rule, source assertion, severity, scope requirement, and version check remains enforced.
The formatter runs before read-only validation.
Fixture dependencies include Homebrew GCC; response controls select its newest installed C++ compiler.

Long measurements protect validated source files with macOS immutable flags because independent sessions can write outside cooperative locks.
The measurement wrapper restores each original flag value after collection.
Fixture mutation runs use private copies without those flags.

Native command expansion uses Clang's [-MJ database fragments](https://clang.llvm.org/docs/JSONCompilationDatabase.html).
GCC uses its documented [-### dry run](https://gcc.gnu.org/onlinedocs/gcc/Overall-Options.html) because it has no -MJ output.

Read slices through `.work/bounded_read.py FILE START COUNT` because oversized probes fail before printing.
Inspect JSON containers through `.work/bounded_json.py FILE FIELD...` because maps and lists require different sampling.
Run Python gates through `.work/lintmax_py_gate.py fix|check`; the wrapper always targets this repository.

Run focused tests through `.work/run18-focused-check.py NAME...`; whole-repository strict types precede execution.
Invoke method targets alone; mixed method lists fail before loading because Python can call static methods as factories.
The focused wrapper rejects a planted type defect; copy restoration permits its selected test.
Proof: `.work/run18-focused-control/{red,green}.log`.
Mixed-target guard: `.work/run18-focused-mixed-control.json`; removing early refusal executes a method body before suite construction.

Toolchain stamps expire immediately when installed or registry package inventory differs.
Refresh records upstream releases and verifies package versions and actual binaries against Homebrew's installable stable inventory.
Upstream releases ahead of Homebrew produce one informational stderr line; successful stdout remains exactly `ok`.
Python dependencies follow uv's available resolution through `--upgrade`; upstream tags impose no additional requirement.
The stamp guard requires update, install, upgrade, and one upstream lookup after package drift.
Guard: `tests/test_toolchain.py::ToolchainTests.test_package_drift_invalidates_fresh_stamp`.
Kill-edit: replace `or installer_versions(inventory) != expected` with `or False` in a private source copy.
Guard: `tests/test_freshness.py::FreshnessTests.test_new_installer_version_requires_upgrade`.
Proof: `.work/freshness-controls-*/verdict.json`; red exits 1, copy restoration exits 0.
Five managed packages retain lag, installed-version, and refresh checks; all binaries retain independent version checks.
Four additional mutations substitute upstream requirements, bypass installed checks, suppress lag information, or misreport installer-ahead versions.

Release controls execute the repository fixture.
External wiring selected through `MSLITE_RELEASE_SCRIPT` reads its repository's committed `HEAD`.
A sibling working tree cannot determine the result.
Wrong branch, configure failure, and gate failure must create `FAILED` and prevent compile and publication.
Kill-edit: read the external working file instead of `git show HEAD:<path>`.
Proof: `.work/run4-release-snapshot-control.log`; divergent working source stays green, the kill-edit fails, and copy restoration passes.

## Proof

| Check | Evidence | Status |
| - | - | - |
| lintmax-py fix | `.work/run18-fix-pools-restored.log` | Exit 0; exactly `ok`. |
| lintmax-py check | `.work/run18-check-pools-final.log` | Exit 0; exactly `ok`. |
| Python types | `.work/run18-types-pools-final.log` | Exit 0; all checks pass. |
| Shell sweep | `.work/run18-shell-pools-final.log` | Exit 0; 204 scripts; zero rows outside ownership. |
| Full fixture suite | `.work/run18-suite-candidate-audit.json` | Exit 0; 318 unique tests pass in 1374.176 seconds; all 70 source files unchanged. |
| Measurement source protection | `.work/source-protection-wrapper-proof.json` | Direct writes and replacement fail; normal and exceptional exits restore exact flags. |
| Context fixtures | `.work/run18-cover-native-final-proof.log` | Exit 0; 28 tests. |
| Context mutations | `.work/run18-cover-native-final-proof.log` | Fourteen planted defects fail; copy restorations pass. |
| Native adapter reuse | `.work/run18-tidy-parser-adapter-controls.log` | Scope edits execute zero contexts; IWYU adapter edits execute IWYU alone. |
| Attribution mutations | `.work/run18-location-controls/` | Four planted defects fail; copy restorations pass. |
| Driver alignment | `.work/run18-driver-control/` | Removing original-driver lookup fails; copy restoration passes. |
| IWYU coverage | `.work/run18-iwyu-credit-green.log` | Original frontend inputs determine coverage; strict-only headers receive no credit. |
| Freshness fixtures | `.work/run18-freshness-pptrace-green.log` | Every managed binary maps to its installer package. |
| Tool availability | `.work/run18-pp-trace-toolchain.log` | 13 missing-child controls fail closed. |
| Native tracing | `.work/run18-trace-controls-final.log` | Nine controls cover preprocessing, native macro locations, resources and cache integrity. |
| Own command inputs | `.work/run18-own-input-lint-final.log` | Fifteen input/cache controls pass. |
| Read-only compiler modes | `.work/run18-pure-reader-controls.log` | Twenty-five controls and nine mutation guards pass. |
| Executed command evidence | `.work/run18-command-evidence-controls.log` | Seven inventory controls and six mutation guards pass. |
| Native command preparation and resource limits | `.work/run18-preparation-resource-controls.log` | Seven contexts; budget three; observed concurrency three; original resource assertions and all mutation guards pass. |
| Adaptive capacity | `.work/run18-adaptive-guards-final.log` | Four planted frozen, shrink, recreation and eager-queue defects fail; copy restorations pass. |
| Real adaptive workers | `.work/run18-adaptive-real-engines.log` | Real engines retain complete coverage with CPU budgets one, two and ten. |
| Selected IWYU admission | `.work/run18-iwyu-admission-final.log` | Three controls pass; selected indices and empty work retain bookkeeping without unused admissions. |
| Fork configuration measurement | `.work/run18-cover-v3/verified-8leavlsq/end-integrity-audit.json` | Exit 0; per-file active coverage holds; inputs, binaries, scope and restored flags match. |
| Native temporary files and scanner outputs | `.work/run18-env-scanner-controls.log` | Twelve controls pass, including copied restorations of planted defects. |
| Native orchestration environment | `.work/run18-native-orchestration-controls.log` | Eleven controls pass; prefix and exact-field mutations fail, then pass after copy restoration. |
| Configuration cache across tool calls | `.work/run18-cover-v3/native-cache-preflight/` | One actual fork context; 1604 fresh inputs; raw executions one then zero; all key components match. |
| Tidy outputs and helper build identity | `.work/run18-tidy-parser-adapter-controls.log` | Eighteen controls pass; unchanged builds restore all three native verdicts. |

Engine assertion audits compare test names and assertion syntax against committed HEAD because counts alone cannot detect weakened checks.
Every prior name and assertion survives; `.work/run18-engine-assertion-audit.json` records exact counts.
Cppcheck 2.23.0's audited C/C++ support limit lives in `docs/native-support.md`; unknown versions attempt the full language scope.
Shared fixture setup supports separate test classes without skipping controls.
Each tool requires a planted defect, a red assertion, copy restoration, and a green assertion.
Resource controls plant five CPU defects and two style I/O defects.
Every subprocess must run exactly one selected test; missing and skipped tests fail.

Four redirect mutations fail and pass after copy restoration: `.work/run5-redirect-controls.json`.

| Guard | Kill-edit |
| - | - |
| Follow redirects | Bypass `REDIRECT_STATUSES` matching. |
| Scope credentials | Send original headers instead of `scoped_headers`. |
| Enforce deadline | Bypass `remaining <= 0`. |
| Enforce hop limit | Change `MAX_REDIRECTS` from 5 to 4. |

## Refactor

Complex analyzer functions use typed helpers and state objects.
Typed keyword options retain fix, coverage, completion, applicability, and language inputs.
Compiler preprocessing retains changed headers and managed library models.

HTTP transport accepts explicit HTTP or HTTPS schemes and closes responses and connections.
Redirects allow five hops within one 60-second deadline; every hop scopes credentials to GitHub's HTTPS API.
Real upstream lookup: `.work/run5-live-latest.json`; redirect controls: `.work/run5-redirect-tests.log`.

Self-update runs the new interpreter with a CPU progress window and propagates its output and exit status.

Changed files and changed lines: `.work/run6-changes.json`; tracked source patch: `.work/run6-review.patch`.
Superseded proof paths, lint counts, and source positions: `.work/run5-verification-triage.json`.
Superseded verification evidence: `.work/run18-verification-before.md`; those historical counts do not describe this candidate.
Superseded proof pointers and engine counts: `.work/run18-verification-freeze-before.md`.
Superseded candidate proof pointers and counts: `.work/run18-verification-candidate-before.md`.

## Handoff

Final verification precedes the lead's review, commit, and push.
The index is empty; changes include working-tree edits and new compilation documentation, implementation, and tests.
Fork dependency/configuration measurement passes; fork analyzer findings remain UNPROVEN.
Prior proof index: `.work/report-before-current-run4.md`.
No commit, push, or MuseScoreLite publication runs here.
