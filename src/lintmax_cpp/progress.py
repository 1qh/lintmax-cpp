from __future__ import annotations

import math
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Event, Thread
from time import monotonic
from typing import TYPE_CHECKING

import psutil

if TYPE_CHECKING:
    from collections.abc import Generator

PERCENT = 100
REPORT_INTERVAL = 60


@contextmanager
def phase_progress(name: str, completed: set[int], total: int) -> Generator[None]:
    start = monotonic()
    stopped = Event()

    def report() -> None:
        deadline = start + REPORT_INTERVAL
        while not stopped.wait(deadline - monotonic()):
            elapsed = monotonic() - start
            sys.stderr.write(f"lintmax-cpp: {name} {len(completed)}/{total} contexts, {int(elapsed)} s\n")
            sys.stderr.flush()
            deadline = start + (int(elapsed / REPORT_INTERVAL) + 1) * REPORT_INTERVAL

    reporter = Thread(target=report)
    reporter.start()
    try:
        yield
    finally:
        stopped.set()
        reporter.join()


def idle_capacity(cpus: int, busy: float) -> int:
    return math.floor(cpus * (PERCENT - busy) / PERCENT) - 1


def admitted() -> bool:
    cpus = os.cpu_count()
    busy = float(psutil.cpu_percent(interval=0.1))
    if cpus is None or cpus < 1 or not math.isfinite(busy) or not 0 <= busy <= PERCENT:
        msg = "cannot determine CPU admission for starved child"
        raise ValueError(msg)
    return idle_capacity(cpus, busy) > 0 or (cpus == 1 and busy < PERCENT)


@dataclass
class CpuProgress:
    process: psutil.Process
    window: float
    deadline: float = field(init=False)
    samples: dict[tuple[int, float], float] = field(default_factory=dict)
    total: float = 0
    runnable: bool = False

    def __post_init__(self) -> None:
        self.deadline = monotonic() + self.window

    def expired(self) -> bool:
        self.runnable = False
        try:
            children = [self.process, *self.process.children(recursive=True)]
        except psutil.NoSuchProcess:
            children = []
        for child in children:
            try:
                usage = child.cpu_times()
                key = (child.pid, child.create_time())
                self.samples[key] = max(self.samples.get(key, 0), usage.user + usage.system)
                self.runnable |= child.status() in {psutil.STATUS_RUNNING, psutil.STATUS_STOPPED}
            except psutil.NoSuchProcess:
                continue
        total = sum(self.samples.values())
        if total > self.total:
            self.total = total
            self.deadline = monotonic() + self.window
        return monotonic() >= self.deadline
