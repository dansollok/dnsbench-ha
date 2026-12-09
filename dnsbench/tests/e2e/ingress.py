"""A minimal stand-in for the Home Assistant Ingress proxy (tests only).

Serves ``/api/hassio_ingress/<token>/...`` and forwards to the app with the
prefix removed and ``X-Ingress-Path`` set, like the Supervisor does. This
checks that the UI only uses relative URLs. It does not prove an HA install.
"""

from __future__ import annotations

import socket
import threading
import time

import httpx2 as httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

HOP = {
    "connection",
    "keep-alive",
    "transfer-encoding",
    "content-length",
    "content-encoding",
    "host",
    "upgrade",
}


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def make_proxy(backend: str, token: str) -> Starlette:
    prefix = f"/api/hassio_ingress/{token}"
    client = httpx.AsyncClient(base_url=backend, timeout=30)

    async def forward(request: Request) -> Response:
        path = request.url.path
        if path == prefix:
            return RedirectResponse(prefix + "/")
        if not path.startswith(prefix + "/"):
            return Response("not found", 404)
        sub = path[len(prefix) :]
        headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP}
        headers["X-Ingress-Path"] = prefix
        upstream = await client.request(
            request.method,
            sub,
            params=request.query_params,
            headers=headers,
            content=await request.body(),
        )
        out = {k: v for k, v in upstream.headers.items() if k.lower() not in HOP}
        return Response(upstream.content, upstream.status_code, headers=out)

    methods = ["GET", "POST", "PUT", "DELETE", "PATCH"]
    return Starlette(routes=[Route("/{path:path}", forward, methods=methods)])


class ServerThread:
    def __init__(self, app: object, port: int) -> None:
        self.server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
        )
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.port = port

    def __enter__(self) -> ServerThread:
        self.thread.start()
        end = time.time() + 15
        while not self.server.started:
            if time.time() > end:
                raise RuntimeError("server did not start")
            time.sleep(0.02)
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(15)
