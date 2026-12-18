# Context cover

Fork analysis retains a deterministic covering set for clang-tidy and IWYU.
Cppcheck retains every dependency context for whole-program checks.
Candidate contexts combine managed LLVM, IWYU and Cppcheck preprocessor inventories because language standards can select different headers.
Each tool retains its own dependency paths and judged files because another frontend cannot prove its coverage.
Dependency probes retain every compiler language because native preprocessing does not require analyzer AST support.
LLVM's native driver and frontend option tables remove output actions before read-only probes because PCH commands can otherwise emit binary output.

Native response expansion retains compiler quoting, directory and operand semantics.
Forced input headers remain inputs; analyzer checks remain enabled.
Analyzer language limits apply after inventory resolution.
Each native context saves compressed commands, dependencies and failures before aggregate verdicts because one failure must preserve other results.
Fresh resolution detects new shadow headers even when existing inputs remain unchanged.

Strict cache identities exclude headers read only by another tool because those inputs cannot change strict raw output.
Changed sources retain their own contexts.
Changed headers retain one context per observed preprocessing configuration.
Compiler preprocessing emits expanded file text before selection.
LLVM's maintained `pp-trace` records consumed directives, conditional states and skipped ranges.
The native helper uses LLVM's `PreprocessOnlyAction` because source semantics do not determine dependency coverage.
Vendor callbacks match installed LLVM; cached builds retain source commits, checksums and the LLVM license.

The helper inserts managed builtin resources before compilation flags because its cache location cannot determine frontend headers.
Explicit resource flags retain their compilation entry precedence.
Both native representations enter each file signature because token output alone omits handled pragmas.
Native expansion locations attribute generated pragmas to their outermost source invocation.
File signatures include active expanded text with source line numbers.
Different macro states merge only when they emit identical file text at identical lines.

Native semantic callbacks, active lines and source kinds must also match.
Include entry, exit and skip bookkeeping stays outside signatures because prior includes cannot split otherwise identical header configurations.
Distinct signatures remain distinct obligations; conservative extra distinctions preserve coverage.
Associated sources take priority; other ties use dependency count, coverage, source path and command.
An associated source shares the header's directory and stem because separate modules can reuse names.
Path comparisons resolve aliases because lexical spelling cannot change source ownership or association.

Tie keys omit internal metadata because cache identities cannot choose compilation contexts.
Dependency count estimates preprocessing cost without executing an analyzer.
Managed LLVM preserves the original driver's installation directory because implicit standard-library paths belong to the compilation entry.

`context-cover.json` records context counts, selected indices and changed lines by file.
Each file records configuration count and covered lines from selected contexts.
Entered files exclude native skipped interiors when reporting active lines.
Lines no context preprocesses remain explicit by file and line.
Missing dependency files remain failures under the dependency coverage contract.
Generated sources provide compilation contexts but receive no changed-file ownership.

IWYU signatures retain the compilation entry's original diagnostics and language standard.
Its dependency probe resolves headers under that standard before cache lookup.
Those headers' contents enter signature keys; publication checks their contents again.
Native command expansion enters keys for response files, explicit compiler configuration and implicit defaults because unchanged argument paths can hide changed options.
Expanded time macros prevent cache reuse because their values change without file edits.
Preprocessing uses idle native workers and caches signatures against dependency contents.
Explicit output artifacts preserve arbitrary source bytes without lossy decoding.

Restored signatures require every requested file and valid line data.
Callback YAML streams one native record at a time through LibYAML because complete traces can exceed process memory budgets.
Trusted parser children share the native worker budget because Python threads cannot run callback parsing across cores.
The existing process supervisor measures parser CPU progress and reports stalled children by name.
Native pragma locations avoid recording unrelated macro expansions; expanded tokens preserve macro values.
Unused argument metadata receives no YAML decoding because LLVM emits invalid collections for empty C++ macro arguments.

Passing contexts remove native temporary traces after validation; failures retain reproduction inputs.
Marker paths share a bounded resolution cache within each analysis because preprocessing repeats header transitions.
Per-context signature artifacts expose completed work without trusting ordinal files as cache entries.
Only preprocessing adapters enter signature implementation keys; selection and reporting consume restored signatures.

Owner: `src/lintmax_cpp/context_cover.py`.
Native helper: `src/lintmax_cpp/trace_tool.py`.
Controls: `tests/test_context_cover.py`.
Inventory controls: `tests/test_native_dependency_inventory.py`.
Identical includers collapse; distinct macro branches survive; changed sources retain their own analysis.
Control adapters resolve the imported package's path because mutation runs import private copies.
