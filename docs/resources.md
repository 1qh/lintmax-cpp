# Native resources

Native stages share measured idle capacity because independent worker pools oversubscribe the host.
One analyzer stage runs at a time; each context pool receives all measured idle cores except one.
[Psutil](https://psutil.io/) samples system CPU use over 100 milliseconds; pool admission rounds available cores down.
The dependency scanner runs first and uses the same admission rule.
One worker permits progress when fewer than two cores remain idle.
Missing or invalid CPU metadata fails; project settings cannot replace the budget.

Capacity subtracts busy percent before multiplication because whole-core boundaries must survive floating-point rounding.

Context pools resample idle capacity after each bounded batch because host load changes during long stages.
Each batch submits at most its measured capacity.
Pools retain their capacity while the measurement stays unchanged.
Replacement drains the old batch and closes its pool before creating the new one.
Results stream in input order; empty input samples nothing.

Nine sites use this policy: seven pools, Cppcheck's job flag, and the dependency scanner's job flag.
Rules, severity, file scope, compilation contexts, and native completion requirements remain unchanged.
Real-engine controls require complete coverage with CPU budgets of one, two, and ten.
The twelve-context control observes nine simultaneous native calls on ten idle cores.
Source guards reject fixed or default worker counts, including aliased new pools.
Mutation controls restore source by copy before the green run.

Guards: `tests/test_parallel.py` and `test_real_native_concurrency_uses_shared_budget` in `tests/test_engines.py`.
Adaptive batch controls: `tests/test_ordered_map.py`.
`tests/test_parallel_mutations.py` plants five CPU defects and two style I/O defects in private copies.
Each assertion must fail on its defect.
Every copy restoration must pass the same real-engine or source guard; missing and skipped tests fail.
Nested control logs remain under `.work/` and enter CI failure artifacts.

Native verdict reuse: [cache inputs and controls](cache.md).

## Analyzer progress

During fix and check, each active clang-tidy, cppcheck or IWYU phase reports to stderr once per minute.
Each line gives completed contexts, selected contexts and elapsed seconds since the phase started.
Cppcheck confirms whole-program coverage after its batch returns. Counts can stay flat while a tool runs.
Short phases stay silent. Successful stdout remains one line, `ok`.

## Child progress

Every managed child uses a CPU progress window instead of a fixed wall deadline.
The default window spans 600 seconds; dependency scanning uses 1,200 seconds.
Cppcheck's window scales with its context batches.

User and kernel CPU seconds include live descendants because compiler drivers delegate work.
Samples retain observed descendants' CPU totals after they exit; process identity includes creation time to reject reused identifiers.
Any CPU increase renews the window; continued work never expires from elapsed wall time.
Missing process metrics fail analysis; they cannot grant completion.
Completed children retain their exit status when scheduling delays race with a progress deadline.

An expired runnable attempt on a busy host is killed and requeued.
Requeue waits for measured idle capacity with one core reserved; a single-core host admits work when idle capacity exists.
The replacement receives the same arguments, input, environment, and working directory.
A starved attempt yields neither findings nor cache results.
Without contention, an expired window fails with `no CPU progress`, its window, and a retained output log.
Failed or retried attempts kill descendants before collecting output because inherited pipes can otherwise block collection.

Guards: `tests/test_process.py` covers active, delegated, starved, sleeping, and delegated sleeping children.
Eight source mutations cover timing, retry, CPU accounting, hang reasons, exit races, and capacity boundaries.
A new module plants rounded capacity arithmetic because future allocation sites need the same guard.
Each defect fails its selected fixture; copy restoration must pass that exact fixture.
Evidence: `.work/progress-controls-*/verdict.json` and each control's red/restored logs.
Process APIs: [psutil](https://psutil.io/) and [subprocess communication](https://docs.python.org/3/library/subprocess.html#subprocess.Popen.communicate).

Style I/O has two guards: leave unrelated tracked files unmaterialized and check clean formatting with one Git probe.
The isolated clone contains committed floor assets and scoped source copies because other project files serve no formatting input.
One NUL-delimited diff covers every scoped path; findings name changed files without redundant patch probes.
