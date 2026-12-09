"""Entry point: ``python -m dnsbench``.

Environment:

* ``DNSBENCH_DATA_DIR`` (default ``/data``) - SQLite database and options.json.
* ``DNSBENCH_HOST`` (default ``127.0.0.1``) / ``DNSBENCH_PORT`` (default 8099).
* ``DNSBENCH_ALLOWED_CLIENTS`` - comma separated IPs/CIDRs allowed to connect
  (default ``127.0.0.1,::1``; the Home Assistant image sets ``172.30.32.2``).
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import uvicorn

from . import __version__
from .api import create_app

LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
}


def read_options(data_dir: Path) -> dict[str, object]:
    path = data_dir / "options.json"
    try:
        return dict(json.loads(path.read_text("utf-8")))
    except (OSError, ValueError):
        return {}


def main() -> None:
    data_dir = Path(os.environ.get("DNSBENCH_DATA_DIR", "/data"))
    opts = read_options(data_dir)
    level = LEVELS.get(str(opts.get("log_level", "info")).lower(), logging.INFO)
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    host = os.environ.get("DNSBENCH_HOST", "127.0.0.1")
    port = int(os.environ.get("DNSBENCH_PORT", "8099"))
    allowed = os.environ.get("DNSBENCH_ALLOWED_CLIENTS", "127.0.0.1,::1").split(",")
    logging.getLogger("dnsbench").info(
        "DNSBench %s listening on %s:%d, data in %s, allowed clients: %s",
        __version__,
        host,
        port,
        data_dir,
        ", ".join(allowed),
    )
    app = create_app(data_dir, allowed_clients=allowed)
    uvicorn.run(
        app,
        host=host,
        port=port,
        proxy_headers=False,
        server_header=False,
        access_log=level <= logging.DEBUG,
        log_level=logging.getLevelName(level).lower(),
        timeout_graceful_shutdown=10,
    )


if __name__ == "__main__":
    main()
