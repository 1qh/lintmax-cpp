from __future__ import annotations

import shlex
from typing import TYPE_CHECKING, Any

from .process import Failure

if TYPE_CHECKING:
    from pathlib import Path


def normalize_entry(entry: dict[str, Any], build: Path) -> dict[str, Any]:
    directory = entry.get("directory")
    filename = entry.get("file")
    if not isinstance(directory, str) or not directory or not isinstance(filename, str) or not filename:
        msg = f"invalid compilation entry paths: {entry}"
        raise Failure(msg)
    arguments = entry.get("arguments")
    if arguments is None:
        command = entry.get("command")
        if not isinstance(command, str):
            msg = f"missing compilation entry command: {entry}"
            raise Failure(msg)
        arguments = shlex.split(command)
    if (
        not isinstance(arguments, list)
        or not arguments
        or any(not isinstance(argument, str) for argument in arguments)
        or not arguments[0]
    ):
        msg = f"invalid compilation entry arguments: {entry}"
        raise Failure(msg)
    working = build.absolute() / directory
    normalized = {**entry, "directory": str(working), "file": str(working / filename), "arguments": arguments}
    normalized.pop("command", None)
    return normalized
