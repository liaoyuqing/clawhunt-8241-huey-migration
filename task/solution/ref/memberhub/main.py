"""FastAPI application factory (v2: SQLite, dual-write and PostgreSQL backends)."""
from __future__ import annotations

import os

from fastapi import Body, FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse

from . import service
from .service import ApiError
from .stores import StoreManager


def _resp(result: tuple[int, dict | None]) -> Response:
    code, payload = result
    if code == 204 or payload is None:
        return Response(status_code=code)
    return JSONResponse(status_code=code, content=payload)


def create_app() -> FastAPI:
    manager = StoreManager(pg_url=os.environ.get("MEMBERHUB_PG_URL"))
    app = FastAPI(title="memberhub", version="2.0.0")
    app.state.manager = manager

    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError):
        return JSONResponse(status_code=exc.status, content={"detail": exc.detail})

    @app.get("/healthz")
    def healthz():
        try:
            state, read_store, _write_store = manager.resolve()
            if hasattr(read_store, "ping") and not read_store.ping():
                raise RuntimeError("read backend ping failed")
        except Exception as exc:  # noqa: BLE001 - reported to the caller
            return JSONResponse(
                status_code=503,
                content={"status": "error", "service": "memberhub", "detail": str(exc) or type(exc).__name__},
            )
        return {
            "status": "ok",
            "service": "memberhub",
            "schema_version": "v2",
            "read_backend": state["read_backend"],
            "write_backend": state["write_backend"],
        }

    @app.post("/members")
    def create_member(body: dict = Body(...), x_actor: str | None = Header(default=None)):
        _state, _read, write_store = manager.resolve()
        return _resp(service.create_member(write_store, x_actor, body))

    @app.get("/members/{member_id}")
    def get_member(member_id: str):
        _state, read_store, _write = manager.resolve()
        return _resp(service.get_member(read_store, member_id))

    @app.patch("/members/{member_id}")
    def update_member(
        member_id: str,
        body: dict = Body(...),
        x_actor: str | None = Header(default=None),
    ):
        _state, _read, write_store = manager.resolve()
        return _resp(service.update_member(write_store, x_actor, member_id, body))

    @app.delete("/members/{member_id}")
    def delete_member(member_id: str, x_actor: str | None = Header(default=None)):
        _state, _read, write_store = manager.resolve()
        return _resp(service.delete_member(write_store, x_actor, member_id))

    @app.post("/leases")
    def create_lease(body: dict = Body(...), x_actor: str | None = Header(default=None)):
        _state, _read, write_store = manager.resolve()
        return _resp(service.create_lease(write_store, x_actor, body))

    @app.get("/leases/{lease_id}")
    def get_lease(lease_id: str):
        _state, read_store, _write = manager.resolve()
        return _resp(service.get_lease(read_store, lease_id))

    @app.get("/leases/{lease_id}/preview")
    def preview_lease(lease_id: str, period_start: str, period_end: str):
        _state, read_store, _write = manager.resolve()
        return _resp(service.preview_lease(read_store, lease_id, period_start, period_end))

    @app.post("/leases/{lease_id}/cancel")
    def cancel_lease(lease_id: str, x_actor: str | None = Header(default=None)):
        _state, _read, write_store = manager.resolve()
        return _resp(service.cancel_lease(write_store, x_actor, lease_id))

    @app.post("/leases/{lease_id}/invoices")
    def issue_invoice(
        lease_id: str,
        period_start: str,
        period_end: str,
        x_actor: str | None = Header(default=None),
    ):
        _state, _read, write_store = manager.resolve()
        return _resp(
            service.issue_invoice(write_store, x_actor, lease_id, period_start, period_end)
        )

    @app.get("/invoices/{invoice_id}")
    def get_invoice(invoice_id: str):
        _state, read_store, _write = manager.resolve()
        return _resp(service.get_invoice(read_store, invoice_id))

    @app.post("/invoices/{invoice_id}/pay")
    def pay_invoice(invoice_id: str, x_actor: str | None = Header(default=None)):
        _state, _read, write_store = manager.resolve()
        return _resp(service.pay_invoice(write_store, x_actor, invoice_id))

    return app


app = create_app()