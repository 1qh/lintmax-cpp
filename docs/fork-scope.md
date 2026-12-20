# Fork scope

Existing files receive checks on surviving head lines changed against the upstream merge base.
Added files receive whole-file checks.
Deleted lines supply no diagnostic location.
Compile coverage requires a context per distinct active configuration of each changed file.
Deterministic [context selection](context-cover.md) retains changed sources and covers header configurations.
Cppcheck retains the full context inventory for whole-program checks.
Tool crashes, invalid reports, and compiler errors that prevent analysis remain failures.

## Layout

Clang-format receives explicit changed ranges.
Qt parses the complete QML file because ranges can depend on enclosing syntax.
Scoped QML layout aligns equivalent token lines before selecting edits because Qt normalization can reorder declarations.
String whitespace remains significant when matching tokens.
Normalization can reorder declarations within a changed range; untouched declarations retain their positions.
Added QML files receive Qt's complete normalized output.
Adjacent replacement lines receive independent scope checks.
Safe changed edits proceed even when another formatter difference lies outside scope.
QML alignment keeps upstream lines in place when Qt moves declarations and wraps other expressions.
Changed lines retain their own indentation and wrapping checks because each replacement keeps its original line position.
QML joins and wraps requiring untouched lines produce no finding or fix because the fork cannot edit those lines.
The same edit wholly inside changed lines remains mandatory.
Other formatters retain findings for edits spanning changed and untouched lines.
Partial formatter fixes preserve the token inventory because moved declarations and includes must never disappear.
Findings name a changed line, including when a replacement starts in untouched text.

Upstream style runs its committed formatter assets over isolated copies.
Only diffs intersecting changed ranges become findings or fixes.
A formatter refusal caused solely by untouched layout contributes no scoped finding.
Other child failures still fail the gate.
Upstream retains layout ownership on the files it judges; uncovered QML still receives qmlformat.

## Analyzers

Clang-tidy, Cppcheck, and qmllint retain findings only at changed source locations.
Clang-tidy compiler aborts block coverage until analysis completes.
An upstream bitwise operation mixing enum types can stop C++26 analysis despite compiling under the entry's standard.
Only this error on untouched lines permits replay with the entry's explicit standard and all strict warnings.
Keep scoped diagnostics from both runs. Require replay completion because a partial report cannot prove coverage.
Changed enum errors, unrelated compiler errors and crashes still fail.
The native Tooling failure marker comes from stderr; rendered diagnostic messages cannot supply that status.
Exported error severity alone cannot prove cancellation because warnings promoted to errors can accompany complete analysis.
Clang macro diagnostics use expansion sites; spelling locations inside upstream definitions cannot claim ownership of unchanged invocations.
An empty primary location uses valid source notes, excluding macro spelling notes.
A changed source note owns the finding even when an earlier note names an upstream line.
Compiler aborts report hard errors separately because promoted warnings can belong entirely to upstream.
Notes confined to generated or unchanged files contribute no finding.
Diagnostics without a usable note remain named failures.
Unattributable locations remain named tool failures; later diagnostics and contexts still run.
Each context retains its input database, exported report, and output log for reproduction.
Their replacements require every affected source line in scope.
IWYU receives `--verbose=3` because native use diagnostics identify the source locations requiring declarations and includes.
Include removals require a changed include line.
Additions require a symbol use on a changed line; unchanged uses cannot authorize unrelated additions.
Forward declaration suggestions follow the same use-location rule.
Suggestions without native use locations use changed include lines as anchors because those lines own include edits.
Unlocated suggestions without changed include anchors contribute no finding; they cannot authorize edits to untouched lines.
Added files retain every suggestion.
Scoped include additions retain their changed use location in reports.
An addition with no changed include insertion point remains a finding because fix cannot edit untouched include blocks.
A file's unplaceable additions prevent applying its removals because an incomplete include plan can break compilation.
Include insertion uses original line identities after removals because shifted upstream lines cannot become changed lines.
Identical additions from distinct context locations produce one directive because use locations do not create distinct include obligations.
Native gate runs use current-tree reports; baseline suggestions cannot authorize changes outside changed lines.
Comparison helpers retain original compilation diagnostics for explicit single-entry reproductions.
Native cache keys include tool adapters and resolved inputs; restored raw output receives current scope and attribution rules.

## Controls

Owner: `tests/test_fork_scope.py`.
Three QML fixtures cover BasicTableView.qml, FlatButton.qml, and StyledMenu.qml without altering adjacent upstream declarations.
NotationPage and PalettesPanel controls cover moved bindings, feature indentation and wrapping beside identical closing braces.
Lifetime controls separate note ownership from compiler completion.
PaletteTree joins require both lines in scope. The enum fixture in `tests/test_iwyu_diagnostics.py` checks completion and changed errors.
Upstream style controls retain untouched layout while detecting and fixing changed layout.
IWYU controls distinguish untouched symbol uses from changed uses and refuse edits to untouched include blocks.
Real clang-tidy, Cppcheck, and qmllint controls retain changed defects while filtering untouched defects.
Source mutations restore whole-file formatting or unrelated include findings; guards require red before copy restoration returns green.
