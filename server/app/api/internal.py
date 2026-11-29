import logging
import os
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.common import BodyLimitMiddleware, SecurityHeadersMiddleware, client_ip, install_error_handlers
from app.config import InternalSettings, load_internal
from app.db import Database
from app.security import Crypto, SlidingWindowLimiter, constant_time_equals
from app.services import messages, outbox

logger = logging.getLogger(__name__)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class IdentityIn(Strict):
    kind: Literal["pn", "lid"]
    value: str = Field(min_length=5, max_length=20)


class InboundIn(Strict):
    ids: list[IdentityIn] = Field(min_length=1, max_length=4)
    reply_jid: str = Field(min_length=8, max_length=60)
    message_id: str = Field(min_length=3, max_length=120)
    text: str = Field(max_length=2000)


class ClaimIn(Strict):
    limit: int = Field(default=5, ge=1, le=20)


class AckIn(Strict):
    delivered: bool


def create_internal_app(settings: InternalSettings | None = None, db: Database | None = None,
                        allowed_hosts: list[str] | None = None, route_fn=None) -> FastAPI:
    settings = settings or load_internal()
    database = db or Database(settings.db)
    owns_db = db is None
    crypto = Crypto(settings.encryption_key, settings.hmac_key)
    fail_limiter = SlidingWindowLimiter(10, 60)
    hosts = allowed_hosts or [h.strip() for h in os.environ.get("PP_INTERNAL_ALLOWED_HOSTS", "core,localhost,127.0.0.1").split(",") if h.strip()]

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if owns_db:
            database.open()
        yield
        if owns_db:
            database.close()

    app = FastAPI(title="PesaPilot- internal API", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    install_error_handlers(app)
    app.add_middleware(BodyLimitMiddleware, default_limit=8192)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    app.add_middleware(SecurityHeadersMiddleware)

    def require_internal(request: Request) -> None:
        ip = client_ip(request)
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not constant_time_equals(token.strip(), settings.internal_token):
            if not fail_limiter.hit(ip):
                raise HTTPException(status_code=429, detail="Too many requests") from None
            raise HTTPException(status_code=401, detail="Unauthorized") from None

    @app.get("/healthz")
    def healthz():
        if not database.ping():
            return JSONResponse(status_code=503, content={"ok": False})
        return {"ok": True}

    @app.post("/internal/inbound", dependencies=[Depends(require_internal)])
    def inbound(body: InboundIn):
        try:
            replies = messages.process_inbound(
                database, crypto, settings,
                [i.model_dump() for i in body.ids], body.reply_jid, body.message_id, body.text,
                route_fn=route_fn,
            )
        except messages.InboundError:
            raise HTTPException(status_code=422, detail="Invalid request") from None
        return {"replies": replies}

    @app.post("/internal/outbox/claim", dependencies=[Depends(require_internal)])
    def claim(body: ClaimIn):
        items = []
        with database.tx() as conn:
            rows = outbox.claim(conn, body.limit, lease_seconds=120)
            if rows:
                jids = {
                    str(r["id"]): r["wa_jid_enc"]
                    for r in conn.execute(
                        "SELECT id, wa_jid_enc FROM users WHERE id = ANY(%s::uuid[])",
                        ([str(r["user_id"]) for r in rows],),
                    ).fetchall()
                }
            for row in rows:
                encrypted = jids.get(str(row["user_id"]))
                try:
                    jid = crypto.decrypt(encrypted) if encrypted else None
                except ValueError:
                    jid = None
                if jid is None:
                    conn.execute("UPDATE outbox SET status = 'failed', lease_until = NULL WHERE id = %s", (row["id"],))
                    continue
                items.append({"id": row["id"], "jid": jid, "body": row["body"]})
        return {"items": items}

    @app.post("/internal/outbox/{outbox_id}/ack", dependencies=[Depends(require_internal)])
    def ack(outbox_id: int, body: AckIn):
        if outbox_id < 1 or outbox_id > 2**62:
            raise HTTPException(status_code=404, detail="Not found") from None
        with database.tx() as conn:
            ok = outbox.acknowledge(conn, outbox_id, body.delivered)
        if not ok:
            raise HTTPException(status_code=409, detail="Not in a state that can be acknowledged") from None
        return {"ok": True}

    return app


def app_factory() -> FastAPI:
    return create_internal_app()
