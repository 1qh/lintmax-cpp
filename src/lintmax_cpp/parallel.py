from __future__ import annotations

import os
from dataclasses import dataclass

from .process import Failure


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
    stages = min(3, cpus)
    return Parallelism(stages, min(8, cpus // stages), min(8, cpus))
