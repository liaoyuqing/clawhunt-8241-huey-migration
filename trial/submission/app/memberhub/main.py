"""FastAPI application factory (v2: SQLite/PostgreSQL runtime backends)."""
from __future__ import annotations

from fastapi import Body, FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

from . import service
from .runtime import BackendError, Runtime
from .service import ApiError


def _resp(result: tuple[int, dict | None]) -> Response:
    code, payload = result
    if code == 204 or payload is None:
        return Response(status_code=code)
    return JSONResponse(status_code=code, content=payload)


def create_app() -> FastAPI:
    runtime = Runtime()
    app = FastAPI(title="memberhub", version="2.0.0")
    # Keep the v1 attribute available for callers that used app.state.store.
    app.state.store = runtime.sqlite
    app.state.runtime = runtime

    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError):
        return JSONResponse(status_code=exc.status, content={"detail": exc.detail})

    def _guard(fn):
        """Resolve a store per request and map backend failures to clean errors."""
        try:
            return fn()
        except ApiError:
            raise
        except BackendError as exc:
            raise ApiError(503, exc.detail) from exc
        except OperationalError as exc:
            raise ApiError(503, "backend_unavailable") from exc

    @app.get("/healthz")
    def healthz():
        from .runtime import read_state

        ok, state, detail = runtime.health()
        if ok:
            return {
                "status": "ok",
                "service": "memberhub",
                "schema_version": "v2",
                "read_backend": state["read_backend"],
                "write_backend": state["write_backend"],
            }
        if state is None:
            try:
                state = read_state()
            except BackendError:
                state = {"read_backend": None, "write_backend": None}
        return JSONResponse(
            status_code=503,
            content={
                "status": "error",
                "service": "memberhub",
                "schema_version": "v2",
                "read_backend": state.get("read_backend"),
                "write_backend": state.get("write_backend"),
                "detail": detail,
            },
        )

    @app.post("/members")
    def create_member(body: dict = Body(...), x_actor: str | None = Header(default=None)):
        return _resp(
            _guard(lambda: service.create_member(runtime.write_store(), x_actor, body))
        )

    @app.get("/members/{member_id}")
    def get_member(member_id: str):
        return _resp(
            _guard(lambda: service.get_member(runtime.read_store(), member_id))
        )

    @app.patch("/members/{member_id}")
    def update_member(
        member_id: str,
        body: dict = Body(...),
        x_actor: str | None = Header(default=None),
    ):
        return _resp(
            _guard(
                lambda: service.update_member(
                    runtime.write_store(), x_actor, member_id, body
                )
            )
        )

    @app.delete("/members/{member_id}")
    def delete_member(member_id: str, x_actor: str | None = Header(default=None)):
        return _resp(
            _guard(
                lambda: service.delete_member(runtime.write_store(), x_actor, member_id)
            )
        )

    @app.post("/leases")
    def create_lease(body: dict = Body(...), x_actor: str | None = Header(default=None)):
        return _resp(
            _guard(lambda: service.create_lease(runtime.write_store(), x_actor, body))
        )

    @app.get("/leases/{lease_id}")
    def get_lease(lease_id: str):
        return _resp(_guard(lambda: service.get_lease(runtime.read_store(), lease_id)))

    @app.post("/leases/{lease_id}/cancel")
    def cancel_lease(lease_id: str, x_actor: str | None = Header(default=None)):
        return _resp(
            _guard(lambda: service.cancel_lease(runtime.write_store(), x_actor, lease_id))
        )

    @app.get("/leases/{lease_id}/preview")
    def preview_lease(lease_id: str, period_start: str, period_end: str):
        return _resp(
            _guard(
                lambda: service.preview_lease(
                    runtime.read_store(), lease_id, period_start, period_end
                )
            )
        )

    @app.post("/leases/{lease_id}/invoices")
    def issue_invoice(
        lease_id: str,
        period_start: str,
        period_end: str,
        x_actor: str | None = Header(default=None),
    ):
        return _resp(
            _guard(
                lambda: service.issue_invoice(
                    runtime.write_store(),
                    x_actor,
                    lease_id,
                    period_start,
                    period_end,
                )
            )
        )

    @app.get("/invoices/{invoice_id}")
    def get_invoice(invoice_id: str):
        return _resp(
            _guard(lambda: service.get_invoice(runtime.read_store(), invoice_id))
        )

    @app.post("/invoices/{invoice_id}/pay")
    def pay_invoice(invoice_id: str, x_actor: str | None = Header(default=None)):
        return _resp(
            _guard(lambda: service.pay_invoice(runtime.write_store(), x_actor, invoice_id))
        )

    return app


app = create_app()
