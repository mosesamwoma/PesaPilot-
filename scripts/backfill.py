#!/usr/bin/env python3
"""Backfill the legacy single-user database into the multi-user app schema.

Example:
    python scripts/backfill.py --jid 2547xxxxxxx@s.whatsapp.net \
        --lid 115831308570778 --pin '<user-chosen PIN>'

Source:  PP_BACKFILL_SOURCE_DB (default pesapilot_db), public schema.
Target:  PP_DB_NAME (the configured multi-user database).
Nothing is deleted from the source.  Re-running is safe.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import os
import socket
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
for _line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
    if "=" in _line and not _line.strip().startswith("#"):
        _key, _value = _line.split("=", 1)
        os.environ.setdefault(_key.strip(), _value.strip())

sys.path.insert(0, str(ROOT))
from src.crypto import encrypt_jid, hash_pin, identity_hash  # noqa: E402

NAIROBI = ZoneInfo('Africa/Nairobi')


def db_host() -> str:
    host = os.getenv("PP_DB_HOST", os.getenv("POSTGRES_HOST", "auto")).strip().lower()
    if host in ("", "auto"):
        if Path("/.dockerenv").exists():
            try:
                socket.gethostbyname("host.docker.internal")
                return "host.docker.internal"
            except OSError:
                return "172.17.0.1"
        return "127.0.0.1"
    return host


def connect(dbname: str, user: str, password: str) -> Any:
    params = {
        "host": db_host(),
        "port": os.getenv("PP_DB_PORT", os.getenv("POSTGRES_PORT", "5432")),
        "dbname": dbname,
        "user": user,
        "password": password,
        "connect_timeout": 10,
    }
    try:
        import psycopg2  # type: ignore

        return psycopg2.connect(**params)
    except ImportError:
        import psycopg  # type: ignore

        return psycopg.connect(**params)


def context_key() -> bytes:
    raw = os.getenv('PP_CONTEXT_KEY', '').strip()
    if not raw:
        raise RuntimeError('PP_CONTEXT_KEY is required')
    try:
        if len(raw) == 64 and all(c in '0123456789abcdefABCDEF' for c in raw):
            return bytes.fromhex(raw)
        return base64.b64decode(raw + '=' * (-len(raw) % 4), validate=True)
    except Exception as exc:
        raise RuntimeError('PP_CONTEXT_KEY must be base64 or hex') from exc
    if len(key) != 32:
        raise RuntimeError(f'PP_CONTEXT_KEY must decode to 32 bytes (got {len(key)})')
    return key


def signature(user_id: str, key: bytes) -> str:
    return hmac.new(key, user_id.encode('utf-8'), hashlib.sha256).hexdigest()


def jid_number(jid: str) -> str:
    local = jid.split('@', 1)[0].split(':', 1)[0]
    if not local.isdigit() or len(local) < 8:
        raise ValueError('--jid must be a real WhatsApp JID such as 2547xxxxxxx@s.whatsapp.net')
    return local


def one(cur: Any, sql: str, params: tuple = ()) -> Any:
    cur.execute(sql, params)
    row = cur.fetchone()
    return None if row is None else row[0]


def mask_phone(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    value = str(raw).strip()
    if '*' in value or len(value) < 8:
        return value[:20]
    return (value[:4] + '***' + value[-3:])[:20]


def as_aware(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=NAIROBI) if value.tzinfo is None else value
    try:
        return datetime.fromisoformat(str(value)).replace(tzinfo=NAIROBI)
    except ValueError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--jid', required=True, help='owner WhatsApp JID')
    parser.add_argument('--lid', default='', help='owner LID (digits), if known')
    parser.add_argument('--pin', required=True, help='owner PIN (never printed)')
    parser.add_argument('--source-db', default=os.getenv('PP_BACKFILL_SOURCE_DB', 'pesapilot_db'))
    args = parser.parse_args()

    target_db = os.getenv('PP_DB_NAME', 'pesapilot-_db')
    if target_db == args.source_db:
        raise RuntimeError('Source and target databases must differ')
    superuser = os.getenv('PP_DB_SUPERUSER', 'postgres')
    super_pw = os.getenv('PP_DB_SUPERUSER_PASSWORD', '')
    key = context_key()
    jid = args.jid.strip()
    number = jid_number(jid)
    identities = [('pn', number)]
    if args.lid.strip():
        identities.append(('lid', args.lid.strip()))
    if len(args.pin) < 4 or len(args.pin) > 12 or not args.pin.isdigit():
        raise RuntimeError('--pin must be 4 to 12 digits')

    source = connect(args.source_db, superuser, super_pw)
    target = connect(target_db, superuser, super_pw)
    try:
        with source.cursor() as cur:
            cur.execute("SELECT count(*), count(DISTINCT transaction_id) FROM public.transactions")
            src_total, src_distinct = cur.fetchone()
            cur.execute("SELECT transaction_id, amount, balance, transaction_cost, type, "
                        "recipient, phone, merchant_category, timestamp FROM public.transactions "
                        "ORDER BY timestamp")
            transactions = cur.fetchall()
            cur.execute("SELECT merchant_category, mean_amount, std_amount, median_amount, "
                        "mad_amount, sample_size FROM public.spending_baselines")
            baselines = cur.fetchall()
            cur.execute("SELECT t.transaction_id, a.model, a.score, a.created_at, "
                        "t.amount, t.recipient, t.merchant_category, t.timestamp "
                        "FROM public.anomalies a JOIN public.transactions t "
                        "ON t.id = a.transaction_id")
            anomalies = cur.fetchall()
        source.close()

        target.autocommit = False
        with target.cursor() as cur:
            cur.execute("SET search_path = app, pg_catalog, public")
            hashes = [identity_hash(kind, value) for kind, value in identities]
            found = one(
                cur,
                "SELECT user_id FROM user_identities WHERE wa_hash = ANY(%s) LIMIT 1",
                (hashes,),
            )
            if found:
                user_id = str(found)
            else:
                user_id = str(uuid.uuid4())
                cur.execute(
                    "INSERT INTO users (id, wa_jid_enc, status, consent_version, consent_at, pin_hash) "
                    "VALUES (%s, %s, 'active', %s, now(), %s)",
                    (user_id, encrypt_jid(jid),
                     os.getenv('PP_CONSENT_VERSION', '2026-11-v1'), hash_pin(args.pin)),
                )
                for value in hashes:
                    cur.execute(
                        "INSERT INTO user_identities (wa_hash, user_id) VALUES (%s, %s) "
                        "ON CONFLICT (wa_hash) DO NOTHING",
                        (value, user_id),
                    )

            # Use the runtime role from here on: the backfill exercises the same
            # RLS policies as the API.
            cur.execute("SET LOCAL ROLE pp_worker")
            cur.execute("SELECT app.set_user_context(%s, %s)", (user_id, signature(user_id, key)))

            inserted = 0
            for (tx_id, amount, balance, cost, tx_type, recipient, phone, category, when) in transactions:
                occurred = as_aware(when)
                if not tx_id or occurred is None:
                    continue
                cur.execute(
                    "INSERT INTO transactions (user_id, transaction_id, occurred_at, type, amount, "
                    "balance, fee, counterparty, counterparty_phone_masked, category) "
                    "VALUES (%s::uuid, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (user_id, transaction_id) DO NOTHING",
                    (user_id, str(tx_id).upper(), occurred, tx_type, amount, balance,
                     cost or 0, recipient or 'Unknown', mask_phone(phone), category or 'other'),
                )
                inserted += cur.rowcount

            cur.execute("SELECT id, transaction_id FROM transactions WHERE user_id = %s::uuid", (user_id,))
            tx_ids = {row[1]: row[0] for row in cur.fetchall()}

            for category, mean, std, median, mad, sample in baselines:
                cur.execute(
                    "INSERT INTO anomaly_baselines (user_id, merchant_category, mean_amount, "
                    "std_amount, median_amount, mad_amount, sample_size) "
                    "VALUES (%s::uuid, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (user_id, merchant_category) DO UPDATE SET "
                    "mean_amount = excluded.mean_amount, std_amount = excluded.std_amount, "
                    "median_amount = excluded.median_amount, mad_amount = excluded.mad_amount, "
                    "sample_size = excluded.sample_size, computed_at = now()",
                    (user_id, category, mean, std or 0, median, mad or 0, sample),
                )

            saved_anomalies = 0
            for tx_ref, model, score, created, amount, recipient, category, when in anomalies:
                tx_uuid = tx_ids.get(tx_ref)
                if tx_uuid is None:
                    continue
                occurred = as_aware(when) or datetime.now(NAIROBI)
                cur.execute(
                    "INSERT INTO anomalies (user_id, tx_id, model, score, reasons, amount, "
                    "recipient, merchant_category, occurred_at, created_at) "
                    "VALUES (%s::uuid, %s::uuid, %s, %s, %s::jsonb, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (user_id, tx_id, model) DO UPDATE SET "
                    "score = excluded.score, reasons = excluded.reasons, created_at = excluded.created_at",
                    (user_id, tx_uuid, model or 'legacy', score or 0,
                     '["migrated from legacy database"]', amount, recipient or 'Unknown',
                     category or 'other', occurred, created or occurred),
                )
                saved_anomalies += cur.rowcount

            file_hash = hashlib.sha256(f'legacy-backfill:{args.source_db}'.encode()).digest()
            cur.execute(
                "INSERT INTO imports (user_id, status, file_name, file_hash, bytes_total, "
                "bytes_done, inserted, completed_at) VALUES (%s::uuid, 'done', %s, %s, %s, %s, %s, now()) "
                "ON CONFLICT (user_id, file_hash) WHERE file_hash IS NOT NULL DO UPDATE SET status = 'done', "
                "bytes_done = excluded.bytes_done, inserted = excluded.inserted, completed_at = now(), "
                "updated_at = now()",
                (user_id, args.source_db, file_hash, src_total, src_total, inserted),
            )
            cur.execute("UPDATE users SET last_ingest_at = now() WHERE id = %s::uuid", (user_id,))
        target.commit()

        with target.cursor() as cur:
            cur.execute("SELECT count(*) FROM transactions WHERE user_id = %s::uuid", (user_id,))
            got_tx = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM anomaly_baselines WHERE user_id = %s::uuid", (user_id,))
            got_baselines = cur.fetchone()[0]
        target.close()
    finally:
        if source.closed is False:
            source.close()
        if target.closed is False:
            target.close()

    if got_tx != src_distinct:
        raise RuntimeError(f'transaction count mismatch: source={src_distinct} target={got_tx}')
    print(
        f"PASS: user={user_id} transactions={got_tx} (source distinct={src_distinct}) "
        f"baselines={got_baselines} anomalies={saved_anomalies}"
    )
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        print(f'backfill: {exc}', file=sys.stderr)
        sys.exit(1)
