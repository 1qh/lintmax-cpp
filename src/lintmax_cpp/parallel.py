from __future__ import annotations

import math
import os
from dataclasses import dataclass

import psutil

from .process import Failure
from .progress import idle_capacity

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
