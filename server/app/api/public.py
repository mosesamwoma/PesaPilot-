import json
import logging
import os
import re
from contextlib import asynccontextmanager
from typing import Literal
from collections.abc import Iterator
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.common import BodyLimitMiddleware, SecurityHeadersMiddleware, client_ip, install_error_handlers
from app.config import PublicSettings, load_public
from app.db import Database, audit
from app.security import SlidingWindowLimiter
from app.services import auth, imports

logger = logging.getLogger(__name__)

UUID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExchangeIn(Strict):
    token: str = Field(min_length=43, max_length=43)


class MessageIn(Strict):
    t: int = Field(ge=0, le=4_102_444_800_000)
    b: str = Field(min_length=10, max_length=1000)


class BatchIn(Strict):
    seq: int = Field(ge=0, le=100_000)
    messages: list[MessageIn] = Field(min_length=1, max_length=2000)


class DeleteIn(Strict):
    confirm: Literal["DELETE"]


def _import_id(raw: str) -> UUID:
    if not UUID_RE.fullmatch(raw):
        raise HTTPException(status_code=404, detail="Not found") from None
    try:
        return UUID(raw)
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found") from None


def create_public_app(settings: PublicSettings | None = None, db: Database | None = None) -> FastAPI:
    settings = settings or load_public()
    database = db or Database(settings.db)
    owns_db = db is None
    ip_limiter = SlidingWindowLimiter(settings.rate_per_minute, 60)
    exchange_limiter = SlidingWindowLimiter(settings.exchange_per_minute, 60)
    user_batch_limiter = SlidingWindowLimiter(600, 60)
    user_limiter = SlidingWindowLimiter(settings.rate_per_minute * 5, 60)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if owns_db:
            database.open()
        yield
        if owns_db:
            database.close()

    app = FastAPI(title="PesaPilot- public API", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    install_error_handlers(app)
    app.add_middleware(
        BodyLimitMiddleware,
        default_limit=4096,
        path_limits={"/batches": settings.limits.max_batch_bytes + 20_000},
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))
    app.add_middleware(SecurityHeadersMiddleware)

    def rate_limit(request: Request) -> None:
        if not ip_limiter.hit(client_ip(request)):
            raise HTTPException(status_code=429, detail="Too many requests") from None

    def current_user(request: Request) -> UUID:
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        user_id = None
        if scheme.lower() == "bearer" and token:
            user_id = auth.resolve_session(database, token.strip(), settings.limits.session_ttl_seconds)
        if user_id is None:
            if not ip_limiter.hit(client_ip(request)):
                raise HTTPException(status_code=429, detail="Too many requests") from None
            raise HTTPException(status_code=401, detail="Unauthorized") from None
        if not user_limiter.hit(str(user_id)):
            raise HTTPException(status_code=429, detail="Too many requests") from None
        return user_id

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/readyz")
    def readyz():
        if not database.ping():
            raise HTTPException(status_code=503, detail="Not ready") from None
        return {"ok": True}

    @app.post("/v1/session/exchange")
    def exchange(body: ExchangeIn, request: Request, _rl: None = Depends(rate_limit)):
        if not exchange_limiter.hit(client_ip(request)):
            raise HTTPException(status_code=429, detail="Too many requests") from None
        result = auth.exchange_link(database, body.token, settings.limits)
        if result is None:
            raise HTTPException(status_code=401, detail="This link is invalid or has expired. Ask the bot for a new one.") from None
        session_token, _user = result
        return {"session_token": session_token, "expires_in": settings.limits.session_ttl_seconds}

    @app.get("/v1/me")
    def me(user_id: UUID = Depends(current_user)):
        summary = imports.me_summary(database, user_id)
        if summary is None:
            raise HTTPException(status_code=401, detail="Unauthorized") from None
        return summary

    @app.post("/v1/imports", status_code=201)
    def create_import(user_id: UUID = Depends(current_user)):
        try:
            return imports.create_import(database, user_id, settings.limits)
        except imports.LimitError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from None

    @app.post("/v1/imports/{import_id}/batches", status_code=202)
    def add_batch(import_id: str, body: BatchIn, request: Request, user_id: UUID = Depends(current_user)):
        if not user_batch_limiter.hit(str(user_id)):
            raise HTTPException(status_code=429, detail="Too many requests") from None
        if len(body.messages) > settings.limits.max_batch_messages:
            raise HTTPException(status_code=413, detail="Batch has too many messages") from None
        try:
            return imports.add_batch(
                database, user_id, _import_id(import_id), body.seq,
                [m.model_dump() for m in body.messages], settings.limits,
            )
        except imports.NotFoundError:
            raise HTTPException(status_code=404, detail="Not found") from None
        except imports.ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except imports.LimitError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from None

    @app.post("/v1/imports/{import_id}/complete")
    def complete_import(import_id: str, user_id: UUID = Depends(current_user)):
        try:
            return imports.complete_import(database, user_id, _import_id(import_id))
        except imports.NotFoundError:
            raise HTTPException(status_code=404, detail="Not found") from None

    @app.get("/v1/imports/{import_id}")
    def get_import(import_id: str, user_id: UUID = Depends(current_user)):
        try:
            return imports.get_import(database, user_id, _import_id(import_id))
        except imports.NotFoundError:
            raise HTTPException(status_code=404, detail="Not found") from None

    @app.get("/v1/me/export")
    def export(user_id: UUID = Depends(current_user)):
        columns = (
            "id, transaction_id, occurred_at, type, amount, balance, fee, counterparty, "
            "counterparty_phone_masked, category"
        )

        def generate() -> Iterator[bytes]:
            with database.tx(user_id) as conn:
                audit(conn, "export_requested", user_id)
            yield b'{"transactions":['
            first = True
            remaining = settings.limits.max_export_rows
            cursor_key = None
            while remaining > 0:
                page = min(1000, remaining)
                with database.tx(user_id) as conn:
                    if cursor_key is None:
                        rows = conn.execute(
                            f"SELECT {columns} FROM transactions ORDER BY occurred_at, id LIMIT %s", (page,)
                        ).fetchall()
                    else:
                        rows = conn.execute(
                            f"SELECT {columns} FROM transactions WHERE (occurred_at, id) > (%s, %s) "
                            "ORDER BY occurred_at, id LIMIT %s",
                            (cursor_key[0], cursor_key[1], page),
                        ).fetchall()
                if not rows:
                    break
                chunk = []
                for row in rows:
                    item = {
                        "transaction_id": row["transaction_id"],
                        "occurred_at": row["occurred_at"].isoformat(),
                        "type": row["type"],
                        "amount": str(row["amount"]),
                        "balance": str(row["balance"]) if row["balance"] is not None else None,
                        "fee": str(row["fee"]),
                        "counterparty": row["counterparty"],
                        "counterparty_phone_masked": row["counterparty_phone_masked"],
                        "category": row["category"],
                    }
                    chunk.append(json.dumps(item, ensure_ascii=False))
                yield ((b"" if first else b",") + ",".join(chunk).encode("utf-8"))
                first = False
                last = rows[-1]
                cursor_key = (last["occurred_at"], last["id"])
                remaining -= len(rows)
                if len(rows) < page:
                    break
            yield b"]}"

        return StreamingResponse(
            generate(), media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="pesapilot-export.json"'},
        )

    @app.delete("/v1/me")
    def delete_me(body: DeleteIn, user_id: UUID = Depends(current_user)):
        with database.tx(user_id) as conn:
            audit(conn, "user_deleted", user_id)
            deleted = conn.execute("SELECT delete_current_user() AS ok").fetchone()["ok"]
        if not deleted:
            raise HTTPException(status_code=404, detail="Not found") from None
        return {"deleted": True}

    @app.get("/", include_in_schema=False)
    def root():
        return JSONResponse({"service": "PesaPilot-"})

    web_dir = settings.web_dir
    if os.path.isdir(web_dir):
        index_path = os.path.join(web_dir, "index.html")
        static_dir = os.path.join(web_dir, "static")

        if os.path.isfile(index_path):
            @app.get("/u", include_in_schema=False)
            def upload_page():
                return FileResponse(index_path, media_type="text/html; charset=utf-8")

        if os.path.isdir(static_dir):
            app.mount("/static", StaticFiles(directory=static_dir), name="static")

    return app


def app_factory() -> FastAPI:
    return create_public_app()
