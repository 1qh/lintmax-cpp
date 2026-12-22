from __future__ import annotations

import math
import os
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
    from concurrent.futures import ThreadPoolExecutor

PERCENT = 100


@dataclass(frozen=True)
class Parallelism:
    stages: int
    contexts: int
    scanner: int


def parallelism() -> Parallelism:
    cpus = os.cpu_count()
    if cpus is None or cpus < 1:
        msg = "cannot determine the native CPU budget"
        raise Failure(msg)
    busy = psutil.cpu_percent(interval=0.1)
    if not math.isfinite(busy) or not 0 <= busy <= PERCENT:
        msg = "cannot determine idle native CPUs"
        raise Failure(msg)
    idle = max(1, idle_capacity(cpus, busy))
    return Parallelism(1, idle, idle)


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
