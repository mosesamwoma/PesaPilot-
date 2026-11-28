from uuid import UUID

from app.config import Limits
from app.db import Database, audit
from app.security import hash_token, new_token, valid_token_shape


def exchange_link(db: Database, link_token: str, limits: Limits) -> tuple[str, UUID] | None:
    if not valid_token_shape(link_token):
        return None
    session_token = new_token()
    with db.tx() as conn:
        row = conn.execute(
            "SELECT exchange_link(%s, %s, %s) AS user_id",
            (hash_token(link_token), hash_token(session_token), limits.session_ttl_seconds),
        ).fetchone()
        user_id = row["user_id"]
        if user_id is None:
            audit(conn, "link_exchange_failed")
            return None
        audit(conn, "session_started", user_id)
    return session_token, user_id


def resolve_session(db: Database, session_token: str, ttl_seconds: int) -> UUID | None:
    if not valid_token_shape(session_token):
        return None
    with db.tx() as conn:
        row = conn.execute("SELECT resolve_session(%s, %s) AS user_id", (hash_token(session_token), ttl_seconds)).fetchone()
    return row["user_id"]
