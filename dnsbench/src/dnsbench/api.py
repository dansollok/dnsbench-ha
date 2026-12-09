"""HTTP API and static UI (FastAPI/Starlette).

Security model:

* Only clients in ``allowed_clients`` may connect. In Home Assistant that is the
  Ingress proxy 172.30.32.2 only (the app opens no host port).
* Writing requests need the per-process CSRF token from the page
  (``X-DNSBench-CSRF``), a JSON body and must not be cross-site
  (``Sec-Fetch-Site``). Browsers cannot add that header cross-origin without a
  CORS preflight, which this app never allows.
* All URLs in the UI are relative so the app works under any Ingress prefix.
"""

from __future__ import annotations

import hmac
import ipaddress
import logging
import os
import re
import secrets
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from importlib import resources
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import __version__
from .analysis import is_success
from .config import DomainCheck, EndpointImport, ReplayRequest, RunRequest, Settings
from .domains import REGIONS, builtin_domains, parse_custom
from .endpoints import endpoint_from_dict, parse_import, presets_as_dicts
from .export import anonymize, to_csv, to_json
from .plan import MAX_LOOKUPS, MAX_SERVERS, PROFILES, Limits
from .service import BenchmarkService, ServiceError
from .storage import StorageError, Store

log = logging.getLogger("dnsbench")

RUN_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'self'"
)


def _networks(spec: list[str]) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    return [ipaddress.ip_network(s.strip(), strict=False) for s in spec if s.strip()]


def _check_run_id(run_id: str) -> str:
    if not RUN_ID.match(run_id):
        raise HTTPException(404, detail={"code": "not_found", "message": "Run not found."})
    return run_id


def create_app(
    data_dir: str | Path,
    *,
    allowed_clients: list[str],
    limits: Limits | None = None,
) -> FastAPI:
    store = Store(Path(data_dir) / "dnsbench.sqlite3")
    service = BenchmarkService(store, limits=limits or Limits())
    csrf_token = secrets.token_urlsafe(32)
    nets = _networks(allowed_clients)
    static_dir = resources.files("dnsbench") / "web" / "static"
    index_tpl = (static_dir / "index.html").read_text("utf-8")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        await run_in_threadpool(service.shutdown)
        store.close()

    app = FastAPI(
        title="DNSBench",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.service = service
    app.state.csrf = csrf_token

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        client = request.client.host if request.client else ""
        try:
            ip = ipaddress.ip_address(client)
            if ip.version == 6 and ip.ipv4_mapped is not None:
                ip = ip.ipv4_mapped
            allowed = any(ip in n for n in nets)
        except ValueError:
            allowed = False
        if not allowed:
            log.warning("rejected request from %s", client or "unknown")
            return JSONResponse({"detail": {"code": "forbidden", "message": "Forbidden"}}, 403)
        if request.method in WRITE_METHODS:
            sent = request.headers.get("x-dnsbench-csrf", "")
            if not hmac.compare_digest(sent.encode("utf-8", "replace"), csrf_token.encode()):
                return JSONResponse(
                    {
                        "detail": {
                            "code": "csrf",
                            "message": "Missing or invalid CSRF token. Reload the page.",
                        }
                    },
                    403,
                )
            site = request.headers.get("sec-fetch-site")
            if site not in (None, "same-origin", "none"):
                return JSONResponse(
                    {"detail": {"code": "csrf", "message": "Cross-site request"}}, 403
                )
            ctype = request.headers.get("content-type", "")
            if request.method in {"POST", "PUT", "PATCH"} and not ctype.startswith(
                "application/json"
            ):
                return JSONResponse(
                    {"detail": {"code": "content_type", "message": "JSON body required"}}, 415
                )
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ServiceError)
    async def service_error(_r: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse(
            {"detail": {"code": exc.code, "message": exc.message, **exc.extra}},
            status_code=exc.status_code,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(_r: Request, exc: RequestValidationError) -> JSONResponse:
        errs = [
            {"loc": [str(x) for x in e.get("loc", [])], "msg": str(e.get("msg", ""))}
            for e in exc.errors()
        ]
        msg = "; ".join(f"{'.'.join(e['loc'][1:]) or 'body'}: {e['msg']}" for e in errs[:5])
        return JSONResponse(
            {"detail": {"code": "invalid", "message": msg or "Invalid input", "errors": errs}},
            status_code=422,
        )

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html = index_tpl.replace("__CSRF_TOKEN__", csrf_token).replace("__VERSION__", __version__)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/api/info")
    def info() -> dict[str, Any]:
        counts = {r: 0 for r in REGIONS}
        for d in builtin_domains():
            counts[d.region] += 1
        lim = service.limits
        return {
            "version": __version__,
            "hostname": os.environ.get("DNSBENCH_DISPLAY_HOSTNAME") or socket.gethostname(),
            "presets": presets_as_dicts(),
            "profiles": PROFILES,
            "regions": counts,
            "limits": lim.as_dict(),
            "max_servers": MAX_SERVERS,
            "max_lookups": MAX_LOOKUPS,
        }

    @app.get("/api/settings")
    def get_settings() -> dict[str, Any]:
        return _settings_out(service.settings())

    @app.put("/api/settings")
    def put_settings(body: Settings) -> dict[str, Any]:
        return _settings_out(service.save_settings(body))

    @app.post("/api/endpoints/import")
    def import_endpoints(body: EndpointImport) -> dict[str, Any]:
        s = service.settings()
        existing = [endpoint_from_dict(e) for e in s.endpoints]
        rep = parse_import(body.text, existing)
        room = 64 - len(existing)
        added = rep.added[:room]
        if len(rep.added) > room:
            rep.invalid.append({"line": 0, "text": "", "error": "endpoint list is full (64)"})
        s.endpoints = s.endpoints + [
            {
                "id": e.id,
                "name": e.name,
                "ip": e.ip,
                "port": e.port,
                "enabled": True,
                "preset": None,
            }
            for e in added
        ]
        saved = service.save_settings(Settings.model_validate(s.model_dump()))
        return {
            "added": len(added),
            "duplicates": rep.duplicates,
            "invalid": rep.invalid,
            "settings": _settings_out(saved),
        }

    @app.post("/api/domains/check")
    def check_domains(body: DomainCheck) -> dict[str, Any]:
        rep = parse_custom(body.text)
        return {**rep.as_dict(), "names": [d.name for d in rep.domains[:50]]}

    @app.get("/api/domains/builtin")
    def builtin() -> dict[str, Any]:
        return {
            "domains": [
                {"name": d.name, "region": d.region, "category": d.category}
                for d in builtin_domains()
            ]
        }

    @app.post("/api/preview")
    def preview(body: RunRequest) -> dict[str, Any]:
        """A check, not an action: blockers come back as ``problem`` with HTTP 200."""
        try:
            return {"ok": True, **service.preview(body)}
        except ServiceError as exc:
            if exc.status_code != 400:
                raise
            return {"ok": False, "problem": {"code": exc.code, "message": exc.message, **exc.extra}}

    @app.post("/api/runs", status_code=201)
    def start(body: RunRequest) -> dict[str, Any]:
        return service.start(body)

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        return service.status()

    @app.post("/api/stop")
    def stop_active() -> dict[str, Any]:
        return service.stop()

    @app.get("/api/runs")
    def runs() -> dict[str, Any]:
        return {"runs": service.store.list_runs()}

    @app.get("/api/runs/{run_id}")
    def run_detail(run_id: str) -> dict[str, Any]:
        return service.details(_check_run_id(run_id))

    @app.post("/api/runs/{run_id}/stop")
    def stop(run_id: str) -> dict[str, Any]:
        return service.stop(_check_run_id(run_id))

    @app.post("/api/runs/{run_id}/replay", status_code=201)
    def replay(run_id: str, body: ReplayRequest | None = None) -> dict[str, Any]:
        consent = body.consent_custom_public if body else False
        return service.replay(_check_run_id(run_id), consent_custom_public=consent)

    @app.delete("/api/runs/{run_id}")
    def delete(run_id: str) -> dict[str, Any]:
        try:
            ok = service.store.delete_run(_check_run_id(run_id))
        except StorageError as exc:
            raise ServiceError(str(exc), "active") from exc
        if not ok:
            raise HTTPException(404, detail={"code": "not_found", "message": "Run not found."})
        return {"deleted": run_id}

    @app.get("/api/runs/{run_id}/export")
    def export(
        run_id: str,
        format: str = Query("json", pattern="^(json|csv)$"),
        anonymized: bool = False,
    ) -> Response:
        _check_run_id(run_id)
        det = service.details(run_id)
        results = service.store.results(run_id)
        for r in results:
            r["success"] = is_success(r["series"], r["status"])
        if anonymized:
            det, results = anonymize(det, results)
        suffix = "-anonymized" if anonymized else ""
        fname = f"dnsbench-{run_id}{suffix}.{format}"
        headers = {"Content-Disposition": f'attachment; filename="{fname}"'}
        if format == "csv":
            return Response(
                to_csv(det, results), media_type="text/csv; charset=utf-8", headers=headers
            )
        return Response(to_json(det, results), media_type="application/json", headers=headers)

    @app.get("/api/compare")
    def compare(a: str, b: str) -> dict[str, Any]:
        return service.compare(_check_run_id(a), _check_run_id(b))

    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    return app


def _settings_out(s: Settings) -> dict[str, Any]:
    d = s.model_dump()
    d["endpoints"] = [endpoint_from_dict(e).as_dict() for e in s.endpoints]
    rep = parse_custom(s.custom_domains)
    d["custom_report"] = rep.as_dict()
    return d
