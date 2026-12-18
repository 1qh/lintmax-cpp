from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .context_cover import trace_configurations, trace_data
from .process import Failure


def parse_request(path: Path) -> None:
    request = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(request, dict):
        msg = "invalid preprocessing parser request"
        raise Failure(msg)
    for key in ("trace", "directory", "mainfile", "output"):
        if not isinstance(request.get(key), str) or not request[key]:
            msg = f"invalid preprocessing parser request field: {key}"
            raise Failure(msg)
    files = request.get("files")
    if not isinstance(files, list) or any(not isinstance(name, str) for name in files):
        msg = "invalid preprocessing parser file inventory"
        raise Failure(msg)
    signatures = trace_configurations(
        trace_data(Path(request["trace"])),
        Path(request["directory"]),
        set(files),
        request["mainfile"],
    )
    Path(request["output"]).write_text(
        json.dumps({name: (value[0], sorted(value[1])) for name, value in signatures.items()}),
        encoding="utf-8",
    )


def request_path() -> Path:
    parser = argparse.ArgumentParser(description="Parse one native preprocessing trace")
    parser.add_argument("request", type=Path)
    return Path(parser.parse_args().request)


def main() -> None:
    path = request_path()
    try:
        parse_request(path)
    except (Failure, OSError, ValueError, KeyError, TypeError) as error:
        sys.stderr.write(f"preprocessing parser failed: {error}\n")
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()
