# Native cache

Each project owns `.work/lintmax-cpp/cache/`; its local `.gitignore` ignores every cache artifact.
Tracked inputs and conflicting ignore files block cache creation because check must preserve project source.
Each gate locks its project cache across fix, check and report writing because workers share result paths.
Successful reads and atomic writes register result directories in the current run's set.
After a clean verdict and requested report, the gate removes every result directory outside that set.
Findings, failed reports and interruptions before cleanup preserve prior entries.
File times never determine retention.
Each Cppcheck program shares native build data across its reports.
Cleanup removes unused reports individually and removes the whole program when no report survives.
The stderr summary counts distinct results kept and evicted, plus logical file bytes removed, including discarded native data.
Clean stdout stays exactly `ok`.

Clang's dependency scan still resolves every compilation context before lookup because include resolution can change without edits to existing files.
Each distinct resolved source or header receives one content hash per analysis, including system and forced includes.

Compilation commands, compiler binaries, sanitized environment, and resolved inputs enter each context identity.
Native children omit venv markers, Python home/path overrides, uv settings and orchestration metadata.
Codex, Claude, Zellij and agent launcher fields cannot configure compilation.
Other compiler environment values remain inputs; hashing and execution use the same filtered mapping.
The gate's Python executable directory stays outside native lookup.

Executable lookup uses the same PATH and working directory because keys must identify the compiler that runs.
Tool keys hash their native adapter definitions, arguments, configuration, mappings, and binary contents.
Native option-parser keys also retain its build namespace because LLVM versions or linked libraries can change without changing executable bytes.
Adapter definitions use syntax trees without source positions because layout changes cannot change native output.

Scope, attribution, and reporting code remain outside native keys because restored raw output passes through current filtering.
Package source hashes are recorded when the cache module loads.
Changes during a run block key generation and publication because keys must describe loaded code.
These hashes stay outside cache identities; fresh processes can reuse raw output after scope or reporting edits.
IWYU adapter edits invalidate IWYU alone; Cppcheck preprocessing retains its independent adapter identity.

The scanner's resolved command captures expanded response-file options.
Time-dependent macros prevent reuse because unchanged files can produce different compiler input.
Binary contents identify executables; build namespaces retain LLVM version and library identities.
Tool settings and generated mappings enter tool-specific keys.

Changed contexts receive new keys; unchanged contexts retain their verdicts, including findings.
Fix actions bypass semantic verdict reuse because they can change subsequent inputs.
Missing tools, missing inputs, invalid cache data, and incomplete analysis fail closed.
Inputs receive a second content check before publication because edits during native execution must never poison cached verdicts.

Clang-tidy caches native output and exported diagnostics; scope filtering and coverage checks still consume every restored report.
Native stdout and stderr remain separate because compiler completion markers belong to the producer's stderr.
IWYU caches current reports and native symbol locations; generated Qt mappings remain part of its identity.
Every restored IWYU report receives current scope filtering and use-location validation.
Compiler removal proofs cache the exact scoped edit plan; report restoration cannot bypass filtering.

Dependency inventories identify Qt without repeating compiler preprocessing.
Qt mapping identity includes derived generator inputs because installed headers can change within one Qt version.

IWYU resolves dependencies under the entry's original standard before cache lookup because language conditionals can select different headers.
Its own preprocess-only dependency mode supplies that inventory because compiler frontends can select different headers.
Raw analysis and dependency probes preserve the compilation driver's implicit library lookup through the same install-directory hint.
Removal trials retain the original compiler arguments because their proof targets the project's compilation.

Cover manifests reuse only when commands, compiler contents and input contents match.
Different compiler frontends retain separate probes because their predefined macros can select different headers.
Those headers' contents enter both report and comparison keys; publication validates their contents again.
Explicit baseline comparison reproductions map stored compilation arguments and avoid reusing the current tree's dependency metadata.
Gate verdicts use changed symbol locations because baseline subtraction cannot establish changed-line ownership.

Cppcheck caches compiler preprocessing and retains its native hash cache through `--cppcheck-build-dir`.
Preprocessing keys use their compiler's command, binary, and resolved inputs; strict diagnostic dependencies cannot invalidate unrelated compiler input.
Keys include model macros, project root, and changed files within resolved dependencies because these select retained vendor bodies.
Scope and reporting code edits reuse raw output; changing effective retention policy rebuilds compiler preprocessing.
Its compilation compiler also resolves dependencies before lookup because its predefined macros can differ from managed LLVM's macros.
Fresh dependency probes resolve inputs; they do not count as analyzer executions.

Every changed context receives a new preprocessed source path; unchanged sources retain their paths and native cached analysis.
Cached source basenames include the compilation command's digest because Cppcheck numbers native cache slots by basename and submission order.
Internal gate metadata stays outside that digest because coverage reports cannot change compiler output.
Dependency contents change parent cache directories while each compilation context retains its basename.
Reordering contexts must preserve unchanged native files and invalidate exactly the contexts whose headers changed.

Preprocessing fences line markers with standard null directives because Cppcheck's token deletion can otherwise change native checksums through allocator reuse.
Every file transition remains intact because dropping empty transitions can hide backward line resets.
Null directives add no declarations; retained tokens keep their original file and line.
Blank macro continuations remain intact because their newline terminates the definition.

Cppcheck's database uses relative source operands because its importer interprets absolute `/U` paths as undefine options.
The database retains the absolute source identity and original working directory.
The full context list still enters whole-program analysis when any context changes; cached contexts remain available for cross-context checks.
The complete XML report receives an aggregate key over all contexts, tool binary, and shipped model contents.
An unchanged run restores that report without launching Cppcheck.
Native cache publication uses atomic replacement; shared Cppcheck and preprocessing data use locks with a 1200-second deadline.

Coverage retains completed and judged counts across cache hits.
`cached_context_count`, `cached_context_indices`, and `executed_context_count` distinguish reused verdicts from changed context inputs.
Cppcheck's executed count tracks preprocessing misses; its full-program link can run while other contexts use native cached analysis.
Each pass removes its `analysis-<pid>-<random>` directory on return or exception.
At startup each pass sweeps directories with dead owner PIDs. Unmarked directories lack proof of ownership.
Coverage preserves hit counts. Stage logs, XML and dependency manifests live only during analysis.
Failed checks retain findings under `failures/<run>/` in the work directory.
Tool failures also retain failed commands, output and cited reproductions.
Controls in `tests/test_scratch.py` cover both verdicts and dead versus live owners.

Owner: `src/lintmax_cpp/cache.py`; adapters: `engine.py`, `includes.py`, `preprocess.py`, and `gate.py`.
Controls: `tests/test_cache.py`.
Retention controls remove cleanup, omit read or write registration, and force cleanup on interruption or findings.
Each mutation must fail its fixture before copy restoration passes.
Adapter controls: `tests/test_cache_adapters.py`; shared implementation hashing must fail both isolation and reporting reuse checks.

Three contexts include two headers; a planted null dereference in the shared header invalidates exactly two contexts for each native tool.
The unchanged run executes zero contexts and restores the same findings.
Copy restoration recovers the original cache entries.
Cppcheck's native analysis data changes for exactly those two contexts; the unrelated context's data retains its modification time.

The stale-cache mutation replaces dependency content hashes with path names; the exact invalidation assertion must fail.
Identity, dependency-path, and tracked-input controls also require planted source defects to fail before copy restoration passes.
Marker and source-operand controls require planted adapter defects to fail before copy restoration passes.
Both controls retain real Cppcheck null-dereference detection; marker controls also retain source lines and unchanged native modification times.
