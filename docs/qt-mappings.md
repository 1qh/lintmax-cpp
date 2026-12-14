# Qt include mappings

IWYU receives generated Qt mappings for each Qt compilation context, including baseline comparisons.
The compiler discovers Qt through the entry's own includes; ambient include variables remain excluded.
Non-Qt entries need no Qt mapping. Discovery failures block analysis.

Owner: `src/lintmax_cpp/qt.py`. Caller: `src/lintmax_cpp/includes.py::suggestions`.

## Generator

[IWYU's generator](https://github.com/include-what-you-use/include-what-you-use/blob/0.27/mapgen/iwyu-mapgen-qt.py) supplies symbol and include mappings.
Use the installed script when available; otherwise fetch that script from the installed IWYU release tag.
Homebrew's bottle omits the generator; its release source supplies the same upstream implementation.
Generator absence or failure blocks analysis.

The compiler's preprocessor line markers identify the selected QtCore installation, including forced includes.
Root extraction stops at the first QtCore directory because versioned private paths belong to that installation.
Its `qtcoreversion.h` identifies Qt's version; mappings never use the gate's unrelated Qt tooling installation.
Framework headers receive the module directory structure expected by IWYU's generator.
Runtime frameworks without headers contribute no mapping input.

Qt wrappers directly own implementation headers.
Implementation headers without a direct public wrapper inherit ownership through their transitive Qt includes.
Direct public ownership takes precedence because an incidental transitive include does not establish the canonical public provider.
Private API directories remain excluded from public ownership inference.
The generator reads derived wrapper inputs; no hand-written mapping table or project mapping enters analysis.

Cache identity includes Qt version, installation path, generator contents, adapter contents, and derived wrapper inputs.
Atomic publication prevents concurrent readers seeing partial scripts or mappings.
All generated inputs and caches remain beneath the gate's artifact root.

## Controls

`tests/test_qt.py` runs real IWYU against Qt's installed headers.
Unmapped Qt implementation headers produce suggestions; mappings select public headers while a missing `<vector>` remains a finding.
Restoration by copy proves the public include clears its finding.
Cache controls prove reuse and bind the mapping to the compilation context's Qt version.
Ownership controls retain direct providers while resolving cycles and inherited implementation headers.

The fork's Qt 6.10.2 control exercises `qobjectdefs_impl.h` through one compilation entry.
The floating fixture exercises `qminmax.h`; Qt versions can change the compiler's attributed declaration provider.
Fork-wide coverage and finding counts remain UNPROVEN; this run permits no full fork gate.
