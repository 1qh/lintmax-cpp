# Verification

Scope: repository fixtures only. MuseScoreLite gating and publication remain outside this run.
Lead owns commit and push. Candidate version: 0.1.28.
Compilation contracts, six argument adapters, and eight mutation controls: [compilation inputs](compilation.md).

## Policy

Python formatting follows lintmax-py, including double quotes.
Every lint rule, source assertion, severity, scope requirement, and version check remains enforced.
The formatter runs before read-only validation.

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
| lintmax-py fix | `.work/run17/fix-verified.log` | Exit 0; exactly `ok`. |
| lintmax-py check | `.work/run17/check.log` | Exit 0; exactly `ok`. |
| Python types | `.work/run17/types-final.log` | Exit 0; all checks pass. |
| Shell sweep | `.work/run6-shell-sweep.log` | Exit 0; 144 scripts; zero reviewed exceptions. |
| README claims | `.work/run6-claim-readme.log` | All 77 atoms survive. |
| Language applicability | `.work/run5-applicability-verified.log` | Exit 0; compiler and every applicable analyzer complete. |
| Full fixture suite | `.work/run17/suite.log` | Exit 0; 161 tests; zero failures or skips. |
| Macro and context controls | `.work/run17/controls-verified.log` | Exit 0; four tests; combined inventory 162 unique tests. |
| Attribution mutations | `.work/run17/mutations-v2/` | Two planted defects exit 1; copy restorations exit 0. |

The engine tests retain 58 test names and 203 assertions.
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

## Handoff

Worktree ready for the lead's review, commit, and push.
The index is empty; changes include working-tree edits and new compilation documentation, implementation, and tests.
Fork coverage and findings remain UNPROVEN; prior proof index: `.work/report-before-current-run4.md`.
No commit, push, or MuseScoreLite publication runs here.
