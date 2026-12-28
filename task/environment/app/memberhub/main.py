"""FastAPI application factory (v1 baseline: SQLite store)."""
from __future__ import annotations

from fastapi import Body, FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse

from . import service
from .config import sqlite_db_url
from .service import ApiError
from .v1_store import SqliteStore


def _resp(result: tuple[int, dict | None]) -> Response:
    code, payload = result
    if code == 204 or payload is None:
        return Response(status_code=code)
    return JSONResponse(status_code=code, content=payload)


def create_app() -> FastAPI:
    store = SqliteStore(sqlite_db_url())
    app = FastAPI(title="memberhub", version="1.1.0")
    app.state.store = store

    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError):
        return JSONResponse(status_code=exc.status, content={"detail": exc.detail})

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", "service": "memberhub"}

    @app.post("/members")
    def create_member(body: dict = Body(...), x_actor: str | None = Header(default=None)):
        return _resp(service.create_member(store, x_actor, body))

    @app.get("/members/{member_id}")
    def get_member(member_id: str):
        return _resp(service.get_member(store, member_id))

    @app.patch("/members/{member_id}")
    def update_member(
        member_id: str,
        body: dict = Body(...),
        x_actor: str | None = Header(default=None),
    ):
        return _resp(service.update_member(store, x_actor, member_id, body))

    @app.delete("/members/{member_id}")
    def delete_member(member_id: str, x_actor: str | None = Header(default=None)):
        return _resp(service.delete_member(store, x_actor, member_id))

    @app.post("/leases")
    def create_lease(body: dict = Body(...), x_actor: str | None = Header(default=None)):
        return _resp(service.create_lease(store, x_actor, body))

    @app.get("/leases/{lease_id}")
    def get_lease(lease_id: str):
        return _resp(service.get_lease(store, lease_id))

    @app.post("/leases/{lease_id}/cancel")
    def cancel_lease(lease_id: str, x_actor: str | None = Header(default=None)):
        return _resp(service.cancel_lease(store, x_actor, lease_id))

    @app.get("/leases/{lease_id}/preview")
    def preview_lease(lease_id: str, period_start: str, period_end: str):
        return _resp(service.preview_lease(store, lease_id, period_start, period_end))

    @app.post("/leases/{lease_id}/invoices")
    def issue_invoice(
        lease_id: str,
        period_start: str,
        period_end: str,
        x_actor: str | None = Header(default=None),
    ):
        return _resp(
            service.issue_invoice(store, x_actor, lease_id, period_start, period_end)
        )

    @app.get("/invoices/{invoice_id}")
    def get_invoice(invoice_id: str):
        return _resp(service.get_invoice(store, invoice_id))

    @app.post("/invoices/{invoice_id}/pay")
    def pay_invoice(invoice_id: str, x_actor: str | None = Header(default=None)):
        return _resp(service.pay_invoice(store, x_actor, invoice_id))

    return app


app = create_app()
