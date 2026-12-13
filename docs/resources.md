# Native resources

Native stages share measured idle capacity because independent worker pools oversubscribe the host.
One analyzer stage runs at a time; each context pool receives all measured idle cores except one.
[Psutil](https://psutil.io/) samples system CPU use over 100 milliseconds; pool admission rounds available cores down.
The dependency scanner runs first and uses the same admission rule.
One worker permits progress when fewer than two cores remain idle.
Missing or invalid CPU metadata fails; project settings cannot replace the budget.

Seven sites use this policy: five worker pools, Cppcheck's job flag, and the dependency scanner's job flag.
Rules, severity, file scope, compilation contexts, and native completion requirements remain unchanged.
Real-engine controls require complete coverage with CPU budgets of one, two, and ten.
The twelve-context control observes nine simultaneous native calls on ten idle cores.
Source guards reject fixed or default worker counts, including aliased new pools.
Mutation controls restore source by copy before the green run.

Guards: `tests/test_parallel.py` and `test_real_native_concurrency_uses_shared_budget` in `tests/test_engines.py`.
`tests/test_parallel_mutations.py` plants five CPU defects and two style I/O defects in private copies.
Each assertion must fail on its defect.
Every copy restoration must pass the same real-engine or source guard; missing and skipped tests fail.
Nested control logs remain under `.work/` and enter CI failure artifacts.

Native verdict reuse: [cache inputs and controls](cache.md).

Style I/O has two guards: leave unrelated tracked files unmaterialized and check clean formatting with one Git probe.
The isolated clone contains committed floor assets and scoped source copies because other project files serve no formatting input.
One NUL-delimited diff covers every scoped path; findings name changed files without redundant patch probes.
