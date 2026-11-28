import json
from uuid import UUID

from app.config import Limits
from app.db import Database, audit
from app.mpesa.parser import sanitize_text


class LimitError(Exception):
    pass


class NotFoundError(Exception):
    pass


class ConflictError(Exception):
    pass


def create_import(db: Database, user_id: UUID, limits: Limits) -> dict:
    with db.tx(user_id) as conn:
        conn.execute(
            "UPDATE imports SET status = 'closed', updated_at = now() "
            "WHERE status = 'open' AND updated_at < now() - interval '10 minutes'"
        )
    with db.tx(user_id) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 7))", (str(user_id),))
        open_count = conn.execute(
            "SELECT count(*) AS n FROM imports WHERE status IN ('open', 'closed')"
        ).fetchone()["n"]
        if open_count >= limits.max_open_imports:
            raise LimitError("Too many imports in progress. Wait for them to finish.")
        day_count = conn.execute(
            "SELECT count(*) AS n FROM imports WHERE created_at > now() - interval '1 day'"
        ).fetchone()["n"]
        if day_count >= limits.max_imports_per_day:
            raise LimitError("Daily import limit reached. Try again tomorrow.")
        row = conn.execute(
            "INSERT INTO imports (user_id) VALUES (%s) RETURNING id", (str(user_id),)
        ).fetchone()
        audit(conn, "import_created", user_id)
    return {
        "import_id": str(row["id"]),
        "max_batch_messages": limits.max_batch_messages,
        "max_batch_bytes": limits.max_batch_bytes,
        "max_import_messages": limits.max_import_messages,
    }


def add_batch(db: Database, user_id: UUID, import_id: UUID, seq: int, messages: list[dict], limits: Limits) -> dict:
    cleaned = [{"t": m["t"], "b": sanitize_text(m["b"]).strip()} for m in messages]
    payload = json.dumps(cleaned, separators=(",", ":"), ensure_ascii=True)
    with db.tx(user_id) as conn:
        imp = conn.execute(
            "SELECT status, messages_received FROM imports WHERE id = %s FOR UPDATE", (str(import_id),)
        ).fetchone()
        if imp is None:
            raise NotFoundError("import not found")
        existing = conn.execute(
            "SELECT 1 FROM import_batches WHERE import_id = %s AND seq = %s", (str(import_id), seq)
        ).fetchone()
        if existing:
            return {"accepted": 0, "duplicate": True}
        if imp["status"] != "open":
            raise ConflictError("import is not accepting batches")
        if imp["messages_received"] + len(messages) > limits.max_import_messages:
            raise LimitError("Import is larger than the allowed maximum.")
        conn.execute(
            "INSERT INTO import_batches (import_id, user_id, seq, message_count, payload) "
            "VALUES (%s, %s, %s, %s, %s::jsonb)",
            (str(import_id), str(user_id), seq, len(messages), payload),
        )
        conn.execute(
            "UPDATE imports SET batches_received = batches_received + 1, "
            "messages_received = messages_received + %s, updated_at = now() WHERE id = %s",
            (len(messages), str(import_id)),
        )
    return {"accepted": len(messages), "duplicate": False}


def complete_import(db: Database, user_id: UUID, import_id: UUID) -> dict:
    with db.tx(user_id) as conn:
        imp = conn.execute("SELECT status FROM imports WHERE id = %s FOR UPDATE", (str(import_id),)).fetchone()
        if imp is None:
            raise NotFoundError("import not found")
        if imp["status"] == "open":
            conn.execute("UPDATE imports SET status = 'closed', updated_at = now() WHERE id = %s", (str(import_id),))
            audit(conn, "import_closed", user_id)
    return get_import(db, user_id, import_id)


def get_import(db: Database, user_id: UUID, import_id: UUID) -> dict:
    with db.tx(user_id) as conn:
        row = conn.execute(
            "SELECT id, status, batches_received, batches_done, messages_received, inserted, updated, "
            "duplicates, rejected FROM imports WHERE id = %s",
            (str(import_id),),
        ).fetchone()
    if row is None:
        raise NotFoundError("import not found")
    result = dict(row)
    result["import_id"] = str(result.pop("id"))
    return result


def me_summary(db: Database, user_id: UUID) -> dict | None:
    with db.tx(user_id) as conn:
        user = conn.execute("SELECT status, weekly_summary, created_at FROM users WHERE id = %s", (str(user_id),)).fetchone()
        if user is None:
            return None
        counts = conn.execute(
            "SELECT count(*) AS transactions, min(occurred_at) AS first, max(occurred_at) AS last FROM transactions"
        ).fetchone()
    return {
        "status": user["status"],
        "weekly_summary": user["weekly_summary"],
        "transactions": counts["transactions"],
        "first_transaction": counts["first"].isoformat() if counts["first"] else None,
        "last_transaction": counts["last"].isoformat() if counts["last"] else None,
    }
