import logging
from datetime import datetime, timezone

from app.db import Database
from app.mpesa.parser import ParsedTransaction, parse_message
from app.services import budgets, outbox

logger = logging.getLogger(__name__)

LEASE_SECONDS = 120
MAX_BATCH_ATTEMPTS = 4


def _claim(db: Database) -> dict | None:
    with db.tx() as conn:
        row = conn.execute(
            "UPDATE import_batches SET status = 'processing', attempts = attempts + 1, "
            "lease_until = now() + make_interval(secs => %s) "
            "WHERE id = ("
            "  SELECT id FROM import_batches "
            "  WHERE status = 'pending' OR (status = 'processing' AND lease_until < now()) "
            "  ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED"
            ") RETURNING id, import_id, user_id, message_count, payload, attempts",
            (LEASE_SECONDS,),
        ).fetchone()
    return dict(row) if row else None


def _fail_batch(db: Database, batch: dict) -> None:
    with db.tx() as conn:
        conn.execute(
            "UPDATE import_batches SET status = 'failed', payload = NULL, lease_until = NULL WHERE id = %s",
            (str(batch["id"]),),
        )
        conn.execute(
            "UPDATE imports SET batches_done = batches_done + 1, rejected = rejected + %s, updated_at = now() "
            "WHERE id = %s",
            (batch["message_count"], str(batch["import_id"])),
        )


def _dedupe(parsed: list[ParsedTransaction]) -> list[ParsedTransaction]:
    best: dict[str, ParsedTransaction] = {}
    for tx in parsed:
        current = best.get(tx.transaction_id)
        if current is None or (current.balance is None and tx.balance is not None):
            best[tx.transaction_id] = tx
    return list(best.values())


def _parse_payload(payload: object, now: datetime) -> list[ParsedTransaction]:
    parsed: list[ParsedTransaction] = []
    if not isinstance(payload, list):
        return parsed
    for item in payload:
        if not isinstance(item, dict):
            continue
        tx = parse_message(item.get("b"), item.get("t"), now)
        if tx is not None:
            parsed.append(tx)
    return parsed


def process_next_batch(db: Database, max_transactions: int = 100_000) -> bool:
    batch = _claim(db)
    if batch is None:
        return False
    if batch["attempts"] > MAX_BATCH_ATTEMPTS or batch["payload"] is None:
        _fail_batch(db, batch)
        return True

    now = datetime.now(timezone.utc)
    messages = batch["payload"]
    all_parsed = _parse_payload(messages, now)
    unique = _dedupe(all_parsed)
    rejected = (len(messages) if isinstance(messages, list) else batch["message_count"]) - len(all_parsed)
    within_batch_duplicates = len(all_parsed) - len(unique)
    inserted = updated = 0

    with db.tx(batch["user_id"]) as conn:
        returned = 0
        stored = conn.execute("SELECT count(*) AS n FROM transactions").fetchone()["n"]
        room = max(0, max_transactions - stored)
        if len(unique) > room:
            rejected += len(unique) - room
            unique = unique[:room]
        if unique:
            rows = conn.execute(
                "INSERT INTO transactions (user_id, transaction_id, occurred_at, type, amount, balance, fee, "
                "counterparty, counterparty_phone_masked, category, import_id) "
                "SELECT %s::uuid, t.tid, t.ts, t.typ, t.amt, t.bal, t.fee, t.cp, t.ph, t.cat, %s::uuid "
                "FROM unnest(%s::text[], %s::timestamptz[], %s::text[], %s::numeric[], %s::numeric[], "
                "%s::numeric[], %s::text[], %s::text[], %s::text[]) "
                "AS t(tid, ts, typ, amt, bal, fee, cp, ph, cat) "
                "ON CONFLICT (user_id, transaction_id) DO UPDATE SET balance = EXCLUDED.balance "
                "WHERE transactions.balance IS NULL AND EXCLUDED.balance IS NOT NULL "
                "RETURNING (xmax = 0) AS inserted",
                (
                    str(batch["user_id"]),
                    str(batch["import_id"]),
                    [t.transaction_id for t in unique],
                    [t.occurred_at for t in unique],
                    [t.type for t in unique],
                    [t.amount for t in unique],
                    [t.balance for t in unique],
                    [t.fee for t in unique],
                    [t.counterparty for t in unique],
                    [t.counterparty_phone_masked for t in unique],
                    [t.category for t in unique],
                ),
            ).fetchall()
            returned = len(rows)
            inserted = sum(1 for r in rows if r["inserted"])
            updated = returned - inserted
        duplicates = len(unique) - returned
        conn.execute(
            "UPDATE import_batches SET status = 'done', payload = NULL, lease_until = NULL WHERE id = %s",
            (str(batch["id"]),),
        )
        conn.execute(
            "UPDATE imports SET batches_done = batches_done + 1, inserted = inserted + %s, updated = updated + %s, "
            "duplicates = duplicates + %s, rejected = rejected + %s, updated_at = now() WHERE id = %s",
            (inserted, updated, duplicates + within_batch_duplicates, rejected, str(batch["import_id"])),
        )
    return True


def finalize_imports(db: Database) -> int:
    with db.tx() as conn:
        rows = conn.execute(
            "UPDATE imports SET status = 'done', completed_at = now(), updated_at = now() "
            "WHERE status = 'closed' AND batches_done >= batches_received "
            "RETURNING id, user_id, inserted, updated, duplicates, rejected, messages_received"
        ).fetchall()
    for row in rows:
        if row["messages_received"] > 0:
            _announce(db, row)
    return len(rows)


def _announce(db: Database, row: dict) -> None:
    body = (
        f"✅ Import finished: *{row['inserted']}* new transactions added"
        f" ({row['duplicates']} already stored, {row['rejected']} messages skipped)."
        " Try *summary* or *help*."
    )
    with db.tx(row["user_id"]) as conn:
        outbox.enqueue(conn, row["user_id"], "import_done", body, dedupe_key=f"import:{row['id']}")
        budgets.evaluate_alerts(conn, row["user_id"])

