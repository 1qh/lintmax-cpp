# Strictness decision

Status: blocked by conflicting instructions; no checks disabled.

The task permits removing an individual rule with documented false-positive evidence and a gate-owned exception.
The lane's absolute rule prohibits disabling or weakening any lint rule to pass.
Both instructions apply to the checks below. Their precedence needs an owner decision.

## Evidence

LLVM 23.1.7, checked 2026-12-10.

```cpp
int main() { return 0; }
```

`clang-tidy --checks='*' --warnings-as-errors='*'` reports:

- `llvmlibc-implementation-in-namespace`: declaration must be enclosed within the `LIBC_NAMESPACE_DECL` namespace.
- `modernize-use-trailing-return-type`: use a trailing return type.

```cpp
auto probe() -> int { return 0; }
```

The same invocation reports `fuchsia-trailing-return`: a trailing return type is disallowed.
Thus the modernize and Fuchsia rules impose opposing syntax on ordinary function declarations.
The libc rule restricts application declarations to LLVM libc's implementation namespace.

The gate retains `Checks: '*'` and `WarningsAsErrors: '*'` without exceptions.
Its real-engine test requires the valid `main` fixture to pass; that assertion remains red.

## Decision required

1. Permit individually evidenced, gate-owned exceptions under the task's exception policy; recommended.
2. Keep every rule enabled and retain red results for incompatible declarations.

## Owed proof

- Resolve the instruction conflict without narrowing test assertions.
- Complete clang-tidy's red, copy restore, green control.
- Gate all five fork features on `lite`, using its successful CMake configure database.
- Resolve every scoped finding through feature commits.
- Verify runtime self-update from an installed Git package.
- Verify scheduled CI against real hosted tooling.

Release now targets a separate `lite` checkout. Migration remains active; final five-feature coverage and a successful compilation database remain unproven.
The older source checkout contains four feature commits on `main`.
Its fifth patch fails direct application and lacks blobs for some three-way merges.
That checkout's release configure fails because `musesounds_qml` is not a target.
Those source prerequisites remain distinct from the LLVM instruction conflict.

Preliminary counts cover the older checkout's four feature commits against `00acf424`; they do not cover all five features.

| Tool | Scoped findings | Analysis failures |
| --- | ---: | ---: |
| Upstream style | 4 | 0 |
| clang-format | 162 | 0 |
| clang-tidy | UNPROVEN | 1: missing database |
| cppcheck | UNPROVEN | 1: missing database |
| IWYU | UNPROVEN | 1: missing database |
| qmllint | 4 | 0 |
| qmlformat | 16 | 0 |

The 186 scoped findings remain owed through feature commits. Isolated format edits are unmerged; no source-fix claim applies.
