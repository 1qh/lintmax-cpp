from __future__ import annotations

import math
import os
from concurrent.futures import FIRST_COMPLETED, wait
from contextlib import ExitStack
from contextvars import copy_context
from dataclasses import dataclass
from itertools import islice
from typing import TYPE_CHECKING

import psutil

from .process import Failure
from .progress import idle_capacity

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable
    from concurrent.futures import Future, ThreadPoolExecutor

PERCENT = 100


@dataclass(frozen=True)
class Parallelism:
    stages: int
    contexts: int
    scanner: int


def native_capacity() -> tuple[int, int]:
    cpus = os.cpu_count()
    if cpus is None or cpus < 1:
        msg = "cannot determine the native CPU budget"
        raise Failure(msg)
    busy = psutil.cpu_percent(interval=0.1)
    if not math.isfinite(busy) or not 0 <= busy <= PERCENT:
        msg = "cannot determine idle native CPUs"
        raise Failure(msg)
    return max(1, cpus - 1), idle_capacity(cpus, busy)


def parallelism() -> Parallelism:
    _, available = native_capacity()
    idle = max(1, available)
    return Parallelism(1, idle, idle)


def rolling_map[Item, Result](
    action: Callable[[Item], Result],
    items: list[Item],
    factory: Callable[[int], ThreadPoolExecutor],
) -> Generator[Result]:
    if not items:
        return
    ceiling, available = native_capacity()
    width = max(1, available)
    remaining = width
    context = copy_context()
    submitted = 0
    with factory(ceiling) as workers:
        pending: set[Future[Result]] = set()
        while submitted < len(items) or pending:
            if remaining <= 0 and submitted < len(items):
                limit, available = native_capacity()
                active = sum(not task.done() for task in pending)
                width = min(ceiling, limit, max(1, active + available))
                remaining = width
            while submitted < len(items) and len(pending) < width:
                pending.add(workers.submit(context.copy().run, action, items[submitted]))
                submitted += 1
            finished, pending = wait(pending, return_when=FIRST_COMPLETED)
            remaining -= len(finished)
            for task in finished:
                yield task.result()


def ordered_map[Item, Result](
    action: Callable[[Item], Result],
    items: Iterable[Item],
    factory: Callable[[int], ThreadPoolExecutor],
    capacity: Callable[[], int],
) -> Generator[Result]:
    iterator = iter(items)
    pending = list(islice(iterator, 1))
    workers = None
    admitted = 0
    context = copy_context()
    with ExitStack() as stack:
        while pending:
            width = capacity()
            if width < 1:
                msg = "native worker capacity must be positive"
                raise Failure(msg)
            if workers is None or width != admitted:
                stack.close()
                workers = stack.enter_context(factory(width))
                admitted = width
            batch = [*pending, *islice(iterator, width - 1)]
            yield from workers.map(lambda item: context.copy().run(action, item), batch)
            pending = list(islice(iterator, 1))
