import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import tempfile
import threading
import uuid
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
from dotenv import load_dotenv

from src.category_rules import RuleStore, apply_rules
from src.constants import ALL_TYPES, SPENDING_TYPES
from src.frames import build_frame, newest_balance, recipient_key
from src.security import is_placeholder
from src.sql_guard import is_safe_select_sql
from src.timeutil import NAIROBI, now_nairobi, since_nairobi, today_nairobi

try:
    import psycopg2
    import psycopg2.extensions
    from psycopg2 import pool as pg_pool
    from psycopg2.extras import RealDictCursor

    _DEC2FLOAT = psycopg2.extensions.new_type(
        psycopg2.extensions.DECIMAL.values,
        'DEC2FLOAT',
        lambda value, curs: float(value) if value is not None else None,
    )
    psycopg2.extensions.register_type(_DEC2FLOAT)
    _HAS_PSYCOPG2 = True
except ImportError:
    psycopg2 = None
    pg_pool = None
    RealDictCursor = None
    _HAS_PSYCOPG2 = False

try:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    _HAS_PSYCOPG3 = True
except ImportError:
    psycopg = None
    dict_row = None
    ConnectionPool = None
    _HAS_PSYCOPG3 = False

load_dotenv()
logger = logging.getLogger(__name__)

_QUERY_ROW_LIMIT = 500
_QUERY_TIMEOUT_MS = 10000
_VALID_TYPES = frozenset(ALL_TYPES)
_TX_ID_RE = re.compile(r'^[A-Z0-9]{10}$')

_TX_SELECT = """
    id,
    user_id,
    transaction_id,
    amount::float8 AS amount,
    balance::float8 AS balance,
    fee::float8 AS transaction_cost,
    type,
    counterparty AS recipient,
    category AS merchant_category,
    counterparty_phone_masked AS phone,
    (occurred_at AT TIME ZONE 'Africa/Nairobi') AS timestamp,
    occurred_at,
    created_at
"""


def _serialize_value(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, uuid.UUID):
        return str(v)
    return v


def _serialize_row(row: dict) -> dict:
    return {k: _serialize_value(v) for k, v in row.items()}


def _aware_nairobi(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=NAIROBI)
    return dt.astimezone(NAIROBI)


def _coerce_occurred_at(raw: Any) -> Optional[datetime]:
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return None
    if isinstance(raw, pd.Timestamp):
        if pd.isna(raw):
            return None
        dt = raw.to_pydatetime()
        return _aware_nairobi(dt)
    if isinstance(raw, datetime):
        return _aware_nairobi(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if text.isdigit():
            try:
                millis = int(text)
                if millis > 0:
                    return _aware_nairobi(datetime.fromtimestamp(millis / 1000, timezone.utc))
            except (OverflowError, OSError, ValueError):
                pass
        try:
            return _aware_nairobi(datetime.fromisoformat(text))
        except ValueError:
            parsed = pd.to_datetime(text, errors='coerce')
            if pd.notna(parsed):
                return _aware_nairobi(parsed.to_pydatetime())
    return None


def _mask_phone(raw: Any) -> Optional[str]:
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return None
    phone = str(raw).strip()
    if not phone or phone.lower() in ('none', 'nan', 'null'):
        return None
    if '*' in phone or len(phone) < 8:
        return phone[:20]
    return (phone[:4] + '***' + phone[-3:])[:20]


def _running_in_docker() -> bool:
    return os.path.exists('/.dockerenv')


def _resolves(hostname: str) -> bool:
    import socket
    try:
        socket.gethostbyname(hostname)
        return True
    except OSError:
        return False


def _detect_postgres_host() -> str:
    if _running_in_docker():
        if _resolves('host.docker.internal'):
            return 'host.docker.internal'
        logger.warning(
            "host.docker.internal did not resolve; falling back to 172.17.0.1 "
            "(Docker's default bridge gateway). If Postgres still isn't reachable, "
            "set PP_DB_HOST or POSTGRES_HOST explicitly."
        )
        return '172.17.0.1'
    return '127.0.0.1'


def _valid_secret(name: str) -> Optional[str]:
    val = (os.getenv(name) or '').strip()
    if not val or is_placeholder(val):
        return None
    return val


_CONTEXT_KEY_CACHE: Dict[str, bytes] = {}


def _context_key() -> Optional[bytes]:
    raw = (os.getenv('PP_CONTEXT_KEY') or '').strip()
    if not raw:
        return None
    cached = _CONTEXT_KEY_CACHE.get(raw)
    if cached is not None:
        return cached
    try:
        if len(raw) == 64 and re.fullmatch(r'[0-9a-fA-F]{64}', raw):
            key = bytes.fromhex(raw)
        else:
            padded = raw + '=' * (-len(raw) % 4)
            try:
                key = base64.b64decode(padded, validate=True)
            except (ValueError, binascii.Error):
                key = base64.urlsafe_b64decode(padded)
    except (ValueError, binascii.Error) as exc:
        raise RuntimeError("PP_CONTEXT_KEY must be 32 random bytes in base64 or hex") from exc
    if len(key) != 32:
        raise RuntimeError("PP_CONTEXT_KEY must decode to exactly 32 bytes")
    _CONTEXT_KEY_CACHE.clear()
    _CONTEXT_KEY_CACHE[raw] = key
    return key


def _context_signature(user_id: str) -> Optional[str]:
    key = _context_key()
    if key is None:
        return None
    return hmac.new(key, str(uuid.UUID(str(user_id))).encode('utf-8'), hashlib.sha256).hexdigest()


def _pg_connection_kwargs() -> Dict[str, Any]:
    host_setting = (os.getenv('PP_DB_HOST') or os.getenv('POSTGRES_HOST') or 'auto').strip()
    if host_setting.lower() == 'auto' or not host_setting:
        host = _detect_postgres_host()
    elif host_setting == 'db' and not _running_in_docker() and not _resolves('db'):
        host = '127.0.0.1'
    else:
        host = host_setting

    port = (os.getenv('PP_DB_PORT') or os.getenv('POSTGRES_PORT') or '5432').strip()
    dbname = (os.getenv('PP_DB_NAME') or os.getenv('POSTGRES_DB') or 'pesapilot-_db').strip()
    sslmode = (
        os.getenv('PP_DB_SSLMODE')
        or os.getenv('POSTGRES_SSLMODE')
        or ('require' if _running_in_docker() else '')
    ).strip().lower()
    sslrootcert = (os.getenv('PP_DB_SSLROOTCERT') or os.getenv('PGSSLROOTCERT') or '').strip()
    valid_ssl_modes = {'disable', 'allow', 'prefer', 'require', 'verify-ca', 'verify-full'}
    if sslmode and sslmode not in valid_ssl_modes:
        raise ValueError(
            "Invalid PP_DB_SSLMODE. Use disable, allow, prefer, require, verify-ca or verify-full."
        )
    if sslmode in {'verify-ca', 'verify-full'} and not sslrootcert:
        raise ValueError(
            f"{sslmode} requires PP_DB_SSLROOTCERT or PGSSLROOTCERT."
        )

    role_override = (os.getenv('PP_DB_ROLE') or '').strip()
    worker_pw = _valid_secret('PP_WORKER_DB_PASSWORD')
    api_pw = _valid_secret('PP_API_DB_PASSWORD')
    pg_user = (os.getenv('POSTGRES_USER') or '').strip()
    pg_pw = _valid_secret('POSTGRES_PASSWORD')
    super_pw = _valid_secret('PP_DB_SUPERUSER_PASSWORD')

    user: Optional[str] = None
    password: Optional[str] = None
    if role_override:
        if role_override == 'pp_api' and api_pw:
            user, password = 'pp_api', api_pw
        elif role_override == 'pp_worker' and worker_pw:
            user, password = 'pp_worker', worker_pw
        elif pg_user == role_override and pg_pw:
            user, password = pg_user, pg_pw
    elif worker_pw:
        user, password = 'pp_worker', worker_pw
    elif api_pw:
        user, password = 'pp_api', api_pw
    elif pg_user and pg_pw:
        user, password = pg_user, pg_pw
    elif super_pw:
        user, password = (os.getenv('PP_DB_SUPERUSER') or 'postgres').strip(), super_pw

    if not user or not password or not dbname:
        raise ValueError(
            "Missing database credentials. Set PP_DB_HOST / PP_DB_PORT / PP_DB_NAME "
            "and PP_API_DB_PASSWORD or PP_WORKER_DB_PASSWORD in .env."
        )

    kwargs: Dict[str, Any] = {
        'user': user,
        'password': password,
        'dbname': dbname,
        'host': host,
        'port': port,
        'connect_timeout': 10,
        'options': (
            '-c search_path=app,pg_catalog,pg_temp -c statement_timeout=60000 '
            '-c lock_timeout=15000 -c idle_in_transaction_session_timeout=30000'
        ),
    }
    if sslmode:
        kwargs['sslmode'] = sslmode
    if sslrootcert:
        kwargs['sslrootcert'] = sslrootcert
    return kwargs


def _without_free_balance_checks(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    return df[~((df['type'] == 'balance') & (df['transaction_cost'].fillna(0) <= 0))]


def _summarize(df: pd.DataFrame, current_balance: float) -> Dict:
    empty = {
        'total_transactions': 0,
        'total_spent': 0,
        'total_received': 0,
        'avg_spend': 0,
        'debit_count': 0,
        'credit_count': 0,
        'balance': current_balance,
        'total_transaction_cost': 0,
        'span_days': 0,
    }
    df = _without_free_balance_checks(df)
    if df.empty:
        return empty

    debits = df[df['type'].isin(SPENDING_TYPES)]
    credits = df[df['type'] == 'credit']
    total_cost = 0.0
    if not debits.empty and 'transaction_cost' in debits.columns:
        total_cost = float(debits['transaction_cost'].fillna(0).sum())

    stamps = pd.to_datetime(df['timestamp'], format='ISO8601', errors='coerce').dropna()
    span_days = (stamps.max().normalize() - stamps.min().normalize()).days + 1 if not stamps.empty else 0

    return {
        'span_days': span_days,
        'total_transactions': len(df),
        'total_spent': float(debits['amount'].sum()) if not debits.empty else 0,
        'total_received': float(credits['amount'].sum()) if not credits.empty else 0,
        'avg_spend': float(debits['amount'].mean()) if not debits.empty else 0,
        'debit_count': len(debits),
        'credit_count': len(credits),
        'balance': current_balance,
        'total_transaction_cost': total_cost,
    }


def _period_bounds_nairobi(period: str, now: Optional[datetime] = None) -> tuple[datetime, datetime]:
    moment = now or datetime.now(timezone.utc)
    local = moment.replace(tzinfo=NAIROBI) if moment.tzinfo is None else moment.astimezone(NAIROBI)
    day_start = datetime(local.year, local.month, local.day, tzinfo=NAIROBI)
    if period == 'weekly':
        start = day_start - timedelta(days=day_start.weekday())
        return start, start + timedelta(days=7)
    start = datetime(local.year, local.month, 1, tzinfo=NAIROBI)
    year, month = (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
    return start, datetime(year, month, 1, tzinfo=NAIROBI)


class PostgresDB:

    def __init__(self, user_id: Optional[str] = None):
        if not _HAS_PSYCOPG2 and not _HAS_PSYCOPG3:
            raise ImportError("Neither psycopg2 nor psycopg is installed")
        self._default_user_id = str(uuid.UUID(str(user_id))) if user_id else None
        self._user_id_override: ContextVar[Optional[str]] = ContextVar(
            f'postgres_user_id_{id(self)}', default=None,
        )
        self._user_id_is_set: ContextVar[bool] = ContextVar(
            f'postgres_user_id_is_set_{id(self)}', default=False,
        )
        conn_kwargs = _pg_connection_kwargs()
        self._db_user = str(conn_kwargs['user'])
        self._owns_pool = True
        self._pool_size = 10
        self._gate = threading.BoundedSemaphore(self._pool_size)
        try:
            if _HAS_PSYCOPG2:
                self._backend = 'psycopg2'
                self._pool = pg_pool.ThreadedConnectionPool(1, 10, **conn_kwargs)
            else:
                self._backend = 'psycopg3'
                conninfo = psycopg.conninfo.make_conninfo(**conn_kwargs)
                self._pool = ConnectionPool(
                    conninfo=conninfo,
                    min_size=1,
                    max_size=10,
                    kwargs={'row_factory': dict_row, 'autocommit': False},
                    open=True,
                    timeout=10,
                )
                try:
                    self._pool.wait(timeout=10)
                except Exception:
                    try:
                        self._pool.close()
                    except Exception as close_error:
                        logger.error(f"Error closing unready Postgres pool: {close_error}")
                    raise
        except Exception as e:
            raise ValueError(f"Could not connect to Postgres: {e}") from e
        logger.info("Postgres connection pool initialized (%s, role=%s)", self._backend, self._db_user)

    @property
    def user_id(self) -> Optional[str]:
        if self._user_id_is_set.get():
            return self._user_id_override.get()
        return self._default_user_id

    @user_id.setter
    def user_id(self, user_id: Optional[str]) -> None:
        self._user_id_override.set(user_id)
        self._user_id_is_set.set(True)

    def set_user(self, user_id: Optional[str]) -> None:
        self.user_id = str(uuid.UUID(str(user_id))) if user_id else None

    def get_user(self) -> Optional[str]:
        return self.user_id

    def close(self) -> None:
        if not getattr(self, '_owns_pool', True):
            return
        try:
            if self._backend == 'psycopg2':
                self._pool.closeall()
            else:
                self._pool.close()
            logger.info("Postgres connection pool closed")
        except Exception as e:
            logger.error(f"Error closing connection pool: {e}")

    def for_user(self, user_id: Optional[str]) -> "PostgresDB":
        clone = object.__new__(PostgresDB)
        clone._pool = self._pool
        clone._backend = self._backend
        clone._db_user = self._db_user
        clone._owns_pool = False
        clone._pool_size = self._pool_size
        clone._gate = self._gate
        clone._default_user_id = str(uuid.UUID(str(user_id))) if user_id else None
        clone._user_id_override = ContextVar(
            f'postgres_user_id_{id(clone)}', default=None,
        )
        clone._user_id_is_set = ContextVar(
            f'postgres_user_id_is_set_{id(clone)}', default=False,
        )
        return clone

    def _borrow(self):
        if not self._gate.acquire(timeout=20):
            raise RuntimeError('database pool is saturated')
        try:
            return self._pool.getconn()
        except Exception:
            self._gate.release()
            raise

    def _give_back(self, conn) -> None:
        try:
            self._pool.putconn(conn)
        finally:
            self._gate.release()

    @staticmethod
    def _safe_rollback(conn) -> None:
        try:
            conn.rollback()
        except Exception:
            pass

    def _apply_context(self, cur, user_id: Optional[str], readonly: bool = False,
                       enforce_rls_role: bool = False, query_role: bool = False) -> None:
        if readonly:
            cur.execute(f"SET LOCAL statement_timeout = {_QUERY_TIMEOUT_MS}")

        if user_id:
            signature = _context_signature(user_id)
            if signature is None:
                raise RuntimeError(
                    "PP_CONTEXT_KEY is required for the signed RLS context; "
                    "set it to the same 32-byte key used by scripts/migrate.py"
                )
            else:
                cur.execute("SELECT app.set_user_context(%s, %s)", (user_id, signature))
        elif query_role or enforce_rls_role:
            cur.execute("SELECT app.set_user_context(NULL, NULL)")

        if query_role:
            cur.execute("SET LOCAL ROLE pp_query")
        elif enforce_rls_role and self._db_user not in ('pp_api', 'pp_worker', 'pp_query'):
            cur.execute("SET LOCAL ROLE pp_api")

    def _fetch_all(self, sql: str, params: Optional[tuple] = None, readonly: bool = False,
                   user_id: Optional[str] = None, enforce_rls_role: bool = False,
                   query_role: bool = False) -> List[Dict]:
        uid = str(uuid.UUID(str(user_id))) if user_id else self.user_id
        conn = self._borrow()
        try:
            if self._backend == 'psycopg2':
                if readonly:
                    conn.readonly = True
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    self._apply_context(cur, uid, readonly=readonly, enforce_rls_role=enforce_rls_role,
                                        query_role=query_role)
                    cur.execute(sql, params)
                    rows = cur.fetchall()
            else:
                with conn.cursor() as cur:
                    if readonly:
                        cur.execute("SET TRANSACTION READ ONLY")
                    self._apply_context(cur, uid, readonly=readonly, enforce_rls_role=enforce_rls_role,
                                        query_role=query_role)
                    cur.execute(sql, params)
                    rows = cur.fetchall()
            conn.commit()
            return [_serialize_row(dict(r)) for r in rows]
        except Exception:
            self._safe_rollback(conn)
            raise
        finally:
            if self._backend == 'psycopg2' and readonly:
                conn.readonly = False
            self._give_back(conn)

    def _fetch_one(self, sql: str, params: Optional[tuple] = None,
                   user_id: Optional[str] = None) -> Optional[Dict]:
        uid = str(uuid.UUID(str(user_id))) if user_id else self.user_id
        conn = self._borrow()
        try:
            if self._backend == 'psycopg2':
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    self._apply_context(cur, uid)
                    cur.execute(sql, params)
                    row = cur.fetchone()
            else:
                with conn.cursor() as cur:
                    self._apply_context(cur, uid)
                    cur.execute(sql, params)
                    row = cur.fetchone()
            conn.commit()
            return _serialize_row(dict(row)) if row else None
        except Exception:
            self._safe_rollback(conn)
            raise
        finally:
            self._give_back(conn)

    def _execute(self, sql: str, params: Optional[tuple] = None, user_id: Optional[str] = None) -> int:
        uid = str(uuid.UUID(str(user_id))) if user_id else self.user_id
        conn = self._borrow()
        try:
            with conn.cursor() as cur:
                self._apply_context(cur, uid)
                cur.execute(sql, params)
                count = cur.rowcount
            conn.commit()
            return int(count or 0)
        except Exception:
            self._safe_rollback(conn)
            raise
        finally:
            self._give_back(conn)

    def ping(self) -> bool:
        try:
            row = self._fetch_one("SELECT 1 AS ok")
            return bool(row and row.get('ok') == 1)
        except Exception as e:
            logger.error(f"Database ping failed: {e}")
            return False

    def _active_user_id(self) -> Optional[str]:
        return self.user_id

    def insert_transactions(self, df: pd.DataFrame, batch_size: int = 200, overwrite: bool = True,
                            import_id: Optional[str] = None,
                            count_inserts_only: bool = False) -> int:
        if df.empty:
            return 0
        user_id = self.user_id
        if not user_id:
            raise RuntimeError('insert_transactions requires a user context')

        records = df.astype(object).where(pd.notnull(df), None).to_dict(orient='records')
        prepared: list[tuple] = []
        for rec in records:
            tx_id = str(rec.get('transaction_id') or '').strip().upper()
            if not _TX_ID_RE.fullmatch(tx_id):
                continue
            occurred_at = _coerce_occurred_at(
                rec.get('occurred_at') or rec.get('timestamp') or rec.get('readable_date') or rec.get('raw_date')
            )
            if occurred_at is None:
                continue
            tx_type = str(rec.get('type') or 'debit').strip().lower()
            if tx_type not in _VALID_TYPES:
                tx_type = 'debit'
            try:
                amount = round(float(rec['amount']), 2)
            except (KeyError, TypeError, ValueError):
                continue
            if amount <= 0:
                continue
            balance = None
            if rec.get('balance') is not None:
                try:
                    b_val = round(float(rec['balance']), 2)
                    if b_val >= 0:
                        balance = b_val
                except (TypeError, ValueError):
                    balance = None
            try:
                fee = max(0.0, round(float(rec.get('transaction_cost') if rec.get('transaction_cost') is not None else (rec.get('fee') or 0)), 2))
            except (TypeError, ValueError):
                fee = 0.0
            counterparty = str(rec.get('recipient') or rec.get('counterparty') or 'Unknown').strip()[:120] or 'Unknown'
            phone = _mask_phone(rec.get('phone') or rec.get('counterparty_phone_masked'))
            raw_cat = str(rec.get('merchant_category') or rec.get('category') or 'other').lower()
            category = re.sub(r'[^a-z]', '', raw_cat)[:20]
            if len(category) < 3:
                category = 'other'
            prepared.append((user_id, tx_id, occurred_at, tx_type, amount, balance, fee,
                             counterparty, phone, category, import_id))

        if not prepared:
            return 0

        deduped: dict[str, tuple] = {}
        for item in prepared:
            prev = deduped.get(item[1])
            if prev is None or (prev[5] is None and item[5] is not None):
                deduped[item[1]] = item
        rows_to_write = list(deduped.values())

        if overwrite:
            conflict = (
                "DO UPDATE SET occurred_at = EXCLUDED.occurred_at, type = EXCLUDED.type, amount = EXCLUDED.amount, "
                "balance = COALESCE(EXCLUDED.balance, transactions.balance), fee = EXCLUDED.fee, "
                "counterparty = EXCLUDED.counterparty, counterparty_phone_masked = EXCLUDED.counterparty_phone_masked, "
                "category = EXCLUDED.category"
            )
        elif count_inserts_only:
            conflict = "DO NOTHING"
        else:
            conflict = (
                "DO UPDATE SET balance = EXCLUDED.balance "
                "WHERE transactions.balance IS NULL AND EXCLUDED.balance IS NOT NULL"
            )
        sql = f"""
            INSERT INTO transactions (
                user_id, transaction_id, occurred_at, type, amount, balance,
                fee, counterparty, counterparty_phone_masked, category, import_id
            )
            SELECT t.uid, t.tid, t.ts, t.typ, t.amt, t.bal, t.fee, t.cp, t.ph, t.cat, t.imp
            FROM unnest(
                %s::uuid[], %s::text[], %s::timestamptz[], %s::text[], %s::numeric[],
                %s::numeric[], %s::numeric[], %s::text[], %s::text[], %s::text[],
                %s::uuid[]
            ) AS t(uid, tid, ts, typ, amt, bal, fee, cp, ph, cat, imp)
            ON CONFLICT (user_id, transaction_id) {conflict}
        """

        inserted = 0
        for i in range(0, len(rows_to_write), batch_size):
            batch = rows_to_write[i:i + batch_size]
            params = (
                [r[0] for r in batch],
                [r[1] for r in batch],
                [r[2] for r in batch],
                [r[3] for r in batch],
                [r[4] for r in batch],
                [r[5] for r in batch],
                [r[6] for r in batch],
                [r[7] for r in batch],
                [r[8] for r in batch],
                [r[9] for r in batch],
                [r[10] for r in batch],
            )
            try:
                inserted += self._execute(sql, params, user_id=user_id)
            except Exception as e:
                logger.error(f"Batch insert failed, retrying rows individually: {e}")
                for r in batch:
                    try:
                        inserted += self._execute(
                            sql,
                            ([r[0]], [r[1]], [r[2]], [r[3]], [r[4]], [r[5]], [r[6]], [r[7]],
                             [r[8]], [r[9]], [r[10]]),
                            user_id=user_id,
                        )
                    except Exception as row_err:
                        logger.error(f"Skipping bad row {r[1]!r}: {row_err}")
        return inserted

    def transaction_exists(self, transaction_id: str) -> bool:
        if not self.user_id:
            return False
        try:
            normalized_id = str(transaction_id or '').strip().upper()
            row = self._fetch_one(
                "SELECT 1 AS found FROM transactions WHERE user_id = %s::uuid AND transaction_id = %s",
                (self.user_id, normalized_id),
            )
            return row is not None
        except Exception as e:
            logger.error(f"transaction_exists failed: {e}")
            return False

    def execute_query(self, sql: str, strict: bool = False) -> List[Dict]:
        if not self.user_id or not is_safe_select_sql(sql):
            logger.warning('execute_query rejected SQL (user=%s)', bool(self.user_id))
            return []
        cleaned = sql.strip().rstrip(';').strip()
        wrapped = f"SELECT * FROM ({cleaned}) AS _llm_query LIMIT {_QUERY_ROW_LIMIT}"
        try:
            return self._fetch_all(wrapped, readonly=True, enforce_rls_role=True, query_role=True)
        except Exception as e:
            logger.error(f"Query failed: {e}")
            if strict:
                raise
            return []

    def get_transactions(self, days: Optional[int] = 30, limit: Optional[int] = 1000) -> List[Dict]:
        uid = self._active_user_id()
        if not uid:
            return []
        since = since_nairobi(days)
        try:
            if since is None:
                if limit is None:
                    return self._fetch_all(
                        f"SELECT {_TX_SELECT} FROM transactions WHERE user_id = %s::uuid ORDER BY occurred_at DESC, id DESC",
                        (uid,),
                    )
                return self._fetch_all(
                    f"SELECT {_TX_SELECT} FROM transactions WHERE user_id = %s::uuid ORDER BY occurred_at DESC, id DESC LIMIT %s",
                    (uid, limit),
                )
            since_aware = _aware_nairobi(since)
            if limit is None:
                return self._fetch_all(
                    f"SELECT {_TX_SELECT} FROM transactions WHERE user_id = %s::uuid AND occurred_at >= %s "
                    "ORDER BY occurred_at DESC, id DESC",
                    (uid, since_aware),
                )
            return self._fetch_all(
                f"SELECT {_TX_SELECT} FROM transactions WHERE user_id = %s::uuid AND occurred_at >= %s "
                "ORDER BY occurred_at DESC, id DESC LIMIT %s",
                (uid, since_aware, limit),
            )
        except Exception as e:
            logger.error(f"get_transactions failed: {e}")
            return []

    def get_transactions_range(self, date_from: Optional[str] = None,
                               date_to: Optional[str] = None, limit: int = 20000) -> List[Dict]:
        uid = self._active_user_id()
        if not uid:
            return []
        conditions = ["user_id = %s::uuid"]
        params: list[Any] = [uid]
        if date_from:
            try:
                start_dt = datetime.strptime(date_from[:10], '%Y-%m-%d').replace(tzinfo=NAIROBI)
                conditions.append("occurred_at >= %s")
                params.append(start_dt)
            except ValueError:
                logger.warning(f"Ignoring invalid date_from: {date_from!r}")
        if date_to:
            try:
                upper = (datetime.strptime(date_to[:10], '%Y-%m-%d') + timedelta(days=1)).replace(tzinfo=NAIROBI)
                conditions.append("occurred_at < %s")
                params.append(upper)
            except ValueError:
                logger.warning(f"Ignoring invalid date_to: {date_to!r}")
        sql = f"""
            SELECT {_TX_SELECT}
            FROM transactions
            WHERE {' AND '.join(conditions)}
            ORDER BY occurred_at ASC, id ASC
            LIMIT %s
        """
        params.append(limit)
        try:
            return self._fetch_all(sql, tuple(params))
        except Exception as e:
            logger.error(f"get_transactions_range failed: {e}")
            return []

    def get_frame(self, days: Optional[int] = None, date_from: Optional[str] = None,
                  date_to: Optional[str] = None, limit: int = 200000) -> pd.DataFrame:
        if date_from is not None or date_to is not None:
            rows = self.get_transactions_range(date_from=date_from, date_to=date_to, limit=limit)
        else:
            rows = self.get_transactions(days=days, limit=limit)
        return build_frame(rows)

    def _get_latest_balance(self) -> float:
        uid = self._active_user_id()
        if not uid:
            return 0.0
        try:
            row = self._fetch_one(
                "SELECT balance::float8 AS balance FROM transactions "
                "WHERE user_id = %s::uuid AND balance IS NOT NULL "
                "ORDER BY occurred_at DESC, id DESC LIMIT 1",
                (uid,),
            )
            if row and row.get('balance') is not None:
                return float(row['balance'])
            return 0.0
        except Exception as e:
            logger.error(f"_get_latest_balance failed: {e}")
            return 0.0

    def _summary_since(self, since: Optional[datetime]) -> Dict:
        uid = self._active_user_id()
        if not uid:
            return _summarize(pd.DataFrame(), 0.0)
        if since is None:
            data = self._fetch_all(
                "SELECT amount::float8 AS amount, type, balance::float8 AS balance, "
                "fee::float8 AS transaction_cost, (occurred_at AT TIME ZONE 'Africa/Nairobi') AS timestamp "
                "FROM transactions WHERE user_id = %s::uuid ORDER BY occurred_at DESC, id DESC",
                (uid,),
            )
        else:
            data = self._fetch_all(
                "SELECT amount::float8 AS amount, type, balance::float8 AS balance, "
                "fee::float8 AS transaction_cost, (occurred_at AT TIME ZONE 'Africa/Nairobi') AS timestamp "
                "FROM transactions WHERE user_id = %s::uuid AND occurred_at >= %s "
                "ORDER BY occurred_at DESC, id DESC",
                (uid, _aware_nairobi(since)),
            )
        return _summarize(pd.DataFrame(data), self._get_latest_balance())

    def get_today_summary(self) -> Dict:
        try:
            start = now_nairobi().replace(hour=0, minute=0, second=0, microsecond=0)
            return self._summary_since(start)
        except Exception as e:
            logger.error(f"get_today_summary failed: {e}")
            return {}

    def get_range_summary(self, days: Optional[int] = 30) -> Dict:
        try:
            return self._summary_since(since_nairobi(days))
        except Exception as e:
            logger.error(f"get_range_summary failed: {e}")
            return {}

    def get_period_report(self, start: date, end: date, top_n: int = 5) -> Dict:
        report: Dict = {
            'start': start.isoformat(),
            'end': (end - timedelta(days=1)).isoformat(),
            'days': (end - start).days,
            'total_transactions': 0,
            'total_spent': 0.0,
            'total_received': 0.0,
            'total_fees': 0.0,
            'debit_count': 0,
            'credit_count': 0,
            'closing_balance': None,
            'categories': [],
            'merchants': [],
            'biggest_expense': None,
            'busiest_day': None,
        }
        uid = self._active_user_id()
        if not uid:
            return report
        try:
            data = self._fetch_all(
                "SELECT amount::float8 AS amount, balance::float8 AS balance, fee::float8 AS transaction_cost, "
                "type, counterparty AS recipient, category AS merchant_category, "
                "(occurred_at AT TIME ZONE 'Africa/Nairobi') AS timestamp "
                "FROM transactions WHERE user_id = %s::uuid AND occurred_at >= %s AND occurred_at < %s "
                "ORDER BY occurred_at ASC, id ASC",
                (
                    uid,
                    datetime(start.year, start.month, start.day, tzinfo=NAIROBI),
                    datetime(end.year, end.month, end.day, tzinfo=NAIROBI),
                ),
            )
            df = pd.DataFrame(data)
            if df.empty:
                return report

            balances = df['balance'].dropna()
            if not balances.empty:
                report['closing_balance'] = float(balances.iloc[-1])

            df = _without_free_balance_checks(df)
            if df.empty:
                return report

            df['timestamp'] = pd.to_datetime(df['timestamp'], format='ISO8601', errors='coerce')
            debits = df[df['type'].isin(SPENDING_TYPES)].copy()
            credits = df[df['type'] == 'credit']

            report['total_transactions'] = int(len(df))
            report['debit_count'] = int(len(debits))
            report['credit_count'] = int(len(credits))
            report['total_spent'] = float(debits['amount'].sum()) if not debits.empty else 0.0
            report['total_received'] = float(credits['amount'].sum()) if not credits.empty else 0.0
            report['total_fees'] = float(debits['transaction_cost'].fillna(0).sum()) if not debits.empty else 0.0

            if debits.empty:
                return report

            debits['merchant_category'] = debits['merchant_category'].fillna('other')
            debits['recipient'] = debits['recipient'].fillna('Unknown')

            by_category = (
                debits.groupby('merchant_category')
                .agg(total_amount=('amount', 'sum'), transaction_count=('amount', 'count'))
                .reset_index()
                .sort_values('total_amount', ascending=False)
            )
            report['categories'] = [
                {
                    'category': str(row['merchant_category']),
                    'total_amount': float(row['total_amount']),
                    'transaction_count': int(row['transaction_count']),
                }
                for _, row in by_category.iterrows()
            ]

            by_merchant = (
                debits.groupby('recipient')
                .agg(total_amount=('amount', 'sum'), transactions=('amount', 'count'))
                .reset_index()
                .sort_values('total_amount', ascending=False)
                .head(top_n)
            )
            report['merchants'] = [
                {
                    'recipient': str(row['recipient']),
                    'total_amount': float(row['total_amount']),
                    'transactions': int(row['transactions']),
                }
                for _, row in by_merchant.iterrows()
            ]

            biggest = debits.loc[debits['amount'].idxmax()]
            report['biggest_expense'] = {
                'amount': float(biggest['amount']),
                'recipient': str(biggest['recipient']),
                'timestamp': biggest['timestamp'].isoformat() if pd.notna(biggest['timestamp']) else None,
            }

            dated = debits.dropna(subset=['timestamp']).copy()
            if not dated.empty:
                dated['day'] = dated['timestamp'].dt.date
                per_day = dated.groupby('day')['amount'].sum()
                top_day = per_day.idxmax()
                report['busiest_day'] = {
                    'date': top_day.isoformat(),
                    'total_spent': float(per_day.loc[top_day]),
                }

            return report
        except Exception as e:
            logger.error(f"get_period_report failed: {e}")
            raise

    def get_spending_by_category(self, days: Optional[int] = 30) -> List[Dict]:
        uid = self._active_user_id()
        if not uid:
            return []
        since = since_nairobi(days)
        try:
            if since is None:
                return self._fetch_all(
                    "SELECT category AS merchant_category, sum(amount)::float8 AS total_amount, "
                    "count(*)::int AS transaction_count, avg(amount)::float8 AS avg_amount, "
                    "coalesce(sum(fee), 0)::float8 AS total_transaction_cost "
                    "FROM transactions WHERE user_id = %s::uuid AND type = ANY(%s) "
                    "GROUP BY category ORDER BY total_amount DESC",
                    (uid, list(SPENDING_TYPES)),
                )
            return self._fetch_all(
                "SELECT category AS merchant_category, sum(amount)::float8 AS total_amount, "
                "count(*)::int AS transaction_count, avg(amount)::float8 AS avg_amount, "
                "coalesce(sum(fee), 0)::float8 AS total_transaction_cost "
                "FROM transactions WHERE user_id = %s::uuid AND occurred_at >= %s AND type = ANY(%s) "
                "GROUP BY category ORDER BY total_amount DESC",
                (uid, _aware_nairobi(since), list(SPENDING_TYPES)),
            )
        except Exception as e:
            logger.error(f"get_spending_by_category failed: {e}")
            return []

    def get_daily_trend(self, days: Optional[int] = 30) -> List[Dict]:
        uid = self._active_user_id()
        if not uid:
            return []
        since = since_nairobi(days)
        try:
            if since is None:
                rows = self._fetch_all(
                    "SELECT (occurred_at AT TIME ZONE 'Africa/Nairobi')::date AS date, "
                    "coalesce(sum(amount) FILTER (WHERE type = ANY(%s)), 0)::float8 AS total_spent, "
                    "coalesce(sum(amount) FILTER (WHERE type = 'credit'), 0)::float8 AS total_received "
                    "FROM transactions WHERE user_id = %s::uuid GROUP BY 1 ORDER BY 1",
                    (list(SPENDING_TYPES), uid),
                )
            else:
                rows = self._fetch_all(
                    "SELECT (occurred_at AT TIME ZONE 'Africa/Nairobi')::date AS date, "
                    "coalesce(sum(amount) FILTER (WHERE type = ANY(%s)), 0)::float8 AS total_spent, "
                    "coalesce(sum(amount) FILTER (WHERE type = 'credit'), 0)::float8 AS total_received "
                    "FROM transactions WHERE user_id = %s::uuid AND occurred_at >= %s GROUP BY 1 ORDER BY 1",
                    (list(SPENDING_TYPES), uid, _aware_nairobi(since)),
                )
            return rows
        except Exception as e:
            logger.error(f"get_daily_trend failed: {e}")
            return []

    def get_top_merchants(self, days: Optional[int] = 30, limit: Optional[int] = 10) -> List[Dict]:
        uid = self._active_user_id()
        if not uid:
            return []
        since = since_nairobi(days)
        try:
            limit_clause = "LIMIT %s" if limit is not None else ""
            if since is None:
                params: tuple = (uid, list(SPENDING_TYPES), limit) if limit is not None else (uid, list(SPENDING_TYPES))
                return self._fetch_all(
                    f"SELECT counterparty AS recipient, sum(amount)::float8 AS total_amount, count(*)::int AS transactions "
                    f"FROM transactions WHERE user_id = %s::uuid AND type = ANY(%s) "
                    f"GROUP BY counterparty ORDER BY total_amount DESC {limit_clause}",
                    params,
                )
            params = (
                (uid, _aware_nairobi(since), list(SPENDING_TYPES), limit)
                if limit is not None
                else (uid, _aware_nairobi(since), list(SPENDING_TYPES))
            )
            return self._fetch_all(
                f"SELECT counterparty AS recipient, sum(amount)::float8 AS total_amount, count(*)::int AS transactions "
                f"FROM transactions WHERE user_id = %s::uuid AND occurred_at >= %s AND type = ANY(%s) "
                f"GROUP BY counterparty ORDER BY total_amount DESC {limit_clause}",
                params,
            )
        except Exception as e:
            logger.error(f"get_top_merchants failed: {e}")
            return []

    def get_anomalies(self, threshold: float = 2.5, days: Optional[int] = 90) -> List[Dict]:
        try:
            txs = self.get_transactions(days=days, limit=5000)
            df = pd.DataFrame(txs)
            if df.empty or 'amount' not in df.columns:
                return []
            debits = df[df['type'].isin(SPENDING_TYPES)].copy()
            if len(debits) < 2:
                return []
            mean = debits['amount'].mean()
            std = debits['amount'].std()
            if pd.isna(std) or std == 0:
                return []
            debits['zscore'] = (debits['amount'] - mean) / std
            anomalies = debits[debits['zscore'].abs() > threshold]
            return anomalies[['transaction_id', 'amount', 'recipient', 'timestamp', 'zscore']].to_dict(orient='records')
        except Exception as e:
            logger.error(f"get_anomalies failed: {e}")
            return []

    def upsert_budget(self, category: str, limit_amount: float, period: str = 'monthly',
                      alert_threshold_pct: int = 80) -> Optional[Dict]:
        uid = self._active_user_id()
        if not uid:
            return None
        sql = """
            INSERT INTO budgets (user_id, category, period, limit_amount, alert_pct)
            VALUES (%s::uuid, %s, %s, %s, %s)
            ON CONFLICT (user_id, category, period) DO UPDATE SET
                limit_amount = EXCLUDED.limit_amount,
                alert_pct = EXCLUDED.alert_pct
            RETURNING id, user_id, category, period, limit_amount::float8 AS limit_amount,
                      alert_pct AS alert_threshold_pct, created_at
        """
        try:
            return self._fetch_one(sql, (
                uid,
                category.strip().lower(),
                period.strip().lower(),
                limit_amount,
                alert_threshold_pct,
            ))
        except Exception as e:
            logger.error(f"upsert_budget failed: {e}")
            return None

    def get_budget_status(self) -> List[Dict]:
        uid = self._active_user_id()
        if not uid:
            return []
        now = datetime.now(timezone.utc)
        week_start, week_end = _period_bounds_nairobi('weekly', now)
        month_start, month_end = _period_bounds_nairobi('monthly', now)
        sql = """
            SELECT
                b.id AS budget_id,
                b.category,
                b.period,
                b.limit_amount::float8 AS limit_amount,
                b.alert_pct AS alert_threshold_pct,
                coalesce((
                    SELECT sum(t.amount)
                    FROM transactions t
                    WHERE t.user_id = b.user_id
                      AND t.category = b.category
                      AND t.type = ANY(%s)
                      AND t.occurred_at >= CASE b.period WHEN 'weekly' THEN %s::timestamptz ELSE %s::timestamptz END
                      AND t.occurred_at < CASE b.period WHEN 'weekly' THEN %s::timestamptz ELSE %s::timestamptz END
                ), 0)::float8 AS spent_this_period
            FROM budgets b
            WHERE b.user_id = %s::uuid
            ORDER BY b.category, b.period
        """
        try:
            return self._fetch_all(sql, (list(SPENDING_TYPES), week_start, month_start, week_end, month_end, uid))
        except Exception as e:
            logger.error(f"get_budget_status failed: {e}")
            return []

    def get_recent_budget_alerts(self, since_days: int = 45) -> List[Dict]:
        uid = self._active_user_id()
        if not uid:
            return []
        since = today_nairobi() - timedelta(days=since_days)
        try:
            return self._fetch_all(
                "SELECT budget_id, period_start, level AS alert_level FROM budget_alerts "
                "WHERE user_id = %s::uuid AND period_start >= %s",
                (uid, since),
            )
        except Exception as e:
            logger.error(f"get_recent_budget_alerts failed: {e}")
            return []

    def record_budget_alert(self, budget_id: str, period_start: str, alert_level: str,
                            amount_spent: float = 0.0) -> bool:
        uid = self._active_user_id()
        if not uid:
            return False
        sql = """
            INSERT INTO budget_alerts (user_id, budget_id, period_start, level)
            VALUES (%s::uuid, %s::uuid, %s, %s)
            ON CONFLICT (budget_id, period_start, level) DO NOTHING
        """
        try:
            self._execute(sql, (uid, budget_id, period_start, alert_level))
            return True
        except Exception as e:
            logger.error(f"record_budget_alert failed: {e}")
            return False

    def get_category_rules(self) -> Dict[str, str]:
        uid = self._active_user_id()
        if not uid:
            return {}
        rows = self._fetch_all(
            "SELECT recipient_key, category FROM recipient_rules WHERE user_id = %s::uuid", (uid,),
        )
        return {str(r['recipient_key']): str(r['category']) for r in rows}

    def set_category_rules(self, keys: List[str], category: str) -> int:
        uid = self._active_user_id()
        if not uid or not keys:
            return 0
        row = self._fetch_one(
            "SELECT app.set_recipient_rules(%s::text[], %s) AS changed", (list(keys)[:200], category),
        )
        return int((row or {}).get('changed') or 0)

    def remove_category_rules(self, keys: List[str]) -> int:
        uid = self._active_user_id()
        if not uid or not keys:
            return 0
        row = self._fetch_one("SELECT app.remove_recipient_rules(%s::text[]) AS changed", (list(keys)[:200],))
        return int((row or {}).get('changed') or 0)

    def get_schema(self) -> str:
        return """
Table: transactions (row-level security scoped to the current user)
Columns:
  - id (uuid, primary key)
  - transaction_id (text) - the M-Pesa reference code
  - occurred_at (timestamptz) - transaction timestamp (compare in Kenyan time via AT TIME ZONE 'Africa/Nairobi')
  - type (text) - 'credit' (money in), 'payment', 'withdrawal', 'airtime', 'transfer', 'debit' (money out),
    'refund' (a reversed payment credited back), 'fuliza' (Fuliza overdraft drawn; amount = borrowed, fee = interest/access fee),
    'fuliza_repay' (money used to clear Fuliza), 'savings_out' / 'savings_in' (moves to and from M-Shwari),
    'balance' (a balance enquiry snapshot: ignore these rows unless asked about balances)
  - amount (numeric) - transaction amount in KES
  - balance (numeric) - M-Pesa balance after the transaction (nullable)
  - fee (numeric) - M-Pesa transaction fee in KES
  - counterparty (text) - person, merchant or sender name
  - counterparty_phone_masked (text) - masked phone number (nullable)
  - category (text) - food, transport, utilities, banking, shopping, health, education, entertainment, savings, business, grooming, housing, merchants (till payments not yet sorted), personal (person to person), fuliza, refunds, other; the user may also have created their own lowercase categories
  - fee = 0 means the transaction was free

Spending means type IN ('debit', 'payment', 'withdrawal', 'transfer', 'airtime'). Income means type = 'credit'.
Refunds, Fuliza borrowing and repayments, M-Shwari transfers and balance checks are neither spending nor income. Compare occurred_at in local time:
(occurred_at AT TIME ZONE 'Africa/Nairobi') vs (NOW() AT TIME ZONE 'Africa/Nairobi').

Table: budgets (row-level security scoped to the current user)
Columns:
  - id (uuid, primary key)
  - category (text)
  - period (text) - 'weekly' or 'monthly'
  - limit_amount (numeric)
  - alert_pct (integer)
"""


    def get_ingest_stamp(self) -> str:
        if not self.user_id:
            return 'none'
        try:
            row = self._fetch_one(
                "SELECT coalesce(to_char(last_ingest_at, 'YYYY-MM-DD\"T\"HH24:MI:SS.US'), 'none') AS stamp "
                "FROM users WHERE id = %s::uuid",
                (self.user_id,),
            )
            return str(row['stamp']) if row else 'none'
        except Exception as exc:
            logger.debug(f"get_ingest_stamp failed: {exc}")
            return 'none'

    def save_spending_baselines(self, baselines: List[Dict]) -> int:
        uid = self.user_id
        if not uid or not baselines:
            return 0
        saved = 0
        for item in baselines:
            category = str(item.get('merchant_category') or 'other').strip().lower()
            if not re.fullmatch(r'[a-z]{3,20}', category):
                continue
            try:
                values = (
                    uid,
                    category,
                    round(float(item.get('mean_amount') or 0), 2),
                    round(float(item.get('std_amount') or 0), 2),
                    round(float(item.get('median_amount') or 0), 2),
                    round(float(item.get('mad_amount') or 0), 2),
                    max(1, int(item.get('sample_size') or 1)),
                )
                self._execute(
                    "INSERT INTO anomaly_baselines "
                    "(user_id, merchant_category, mean_amount, std_amount, median_amount, mad_amount, sample_size) "
                    "VALUES (%s::uuid, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (user_id, merchant_category) DO UPDATE SET "
                    "mean_amount = excluded.mean_amount, std_amount = excluded.std_amount, "
                    "median_amount = excluded.median_amount, mad_amount = excluded.mad_amount, "
                    "sample_size = excluded.sample_size, computed_at = now()",
                    values,
                )
                saved += 1
            except (TypeError, ValueError) as exc:
                logger.debug(f"Skipping baseline {category!r}: {exc}")
        return saved

    def save_anomalies(self, flagged: List[Dict]) -> int:
        uid = self.user_id
        if not uid or not flagged:
            return 0
        saved = 0
        for item in flagged:
            tx_uuid = item.get('tx_uuid') or item.get('id')
            if not tx_uuid:
                continue
            category = str(item.get('merchant_category') or 'other').strip().lower()
            if not re.fullmatch(r'[a-z]{3,20}', category):
                category = 'other'
            occurred = _coerce_occurred_at(item.get('timestamp')) or datetime.now(timezone.utc)
            try:
                self._execute(
                    "INSERT INTO anomalies "
                    "(user_id, tx_id, model, score, reasons, amount, recipient, merchant_category, occurred_at) "
                    "VALUES (%s::uuid, %s::uuid, %s, %s, %s::jsonb, %s, %s, %s, %s) "
                    "ON CONFLICT (user_id, tx_id, model) DO UPDATE SET "
                    "score = excluded.score, reasons = excluded.reasons, amount = excluded.amount, "
                    "recipient = excluded.recipient, merchant_category = excluded.merchant_category, "
                    "occurred_at = excluded.occurred_at, created_at = now()",
                    (
                        uid,
                        str(tx_uuid),
                        str(item.get('model') or 'unknown')[:40],
                        round(float(item.get('score') or 0), 6),
                        json.dumps(item.get('reasons') or []),
                        round(float(item.get('amount') or 0), 2),
                        str(item.get('recipient') or 'Unknown')[:120],
                        category,
                        occurred,
                    ),
                )
                saved += 1
            except Exception as exc:
                logger.debug(f"Skipping anomaly {tx_uuid}: {exc}")
        return saved

    def get_saved_anomalies(self, days: Optional[int] = None,
                            limit: Optional[int] = None) -> List[Dict]:
        if not self.user_id:
            return []
        sql = (
            "SELECT (tx_id)::text AS tx_uuid, model, score::float8 AS score, reasons, "
            "amount::float8 AS amount, recipient, merchant_category, "
            "(occurred_at AT TIME ZONE 'Africa/Nairobi')::text AS timestamp, "
            "created_at::text AS created_at "
            "FROM anomalies WHERE user_id = %s::uuid"
        )
        params: list[Any] = [self.user_id]
        if days:
            sql += " AND occurred_at >= %s"
            params.append(_aware_nairobi(since_nairobi(days)))
        sql += " ORDER BY occurred_at DESC, created_at DESC"
        if limit:
            sql += " LIMIT %s"
            params.append(int(limit))
        rows = self._fetch_all(sql, tuple(params))
        for row in rows:
            reasons = row.get('reasons')
            if isinstance(reasons, str):
                try:
                    row['reasons'] = json.loads(reasons)
                except ValueError:
                    row['reasons'] = []
            elif reasons is None:
                row['reasons'] = []
        return rows

    def drop_obsolete_anomaly_models(self, models: List[str]) -> int:
        uid = self.user_id
        if not uid or not models:
            return 0
        names = [str(m)[:40] for m in models if str(m).strip()]
        if not names:
            return 0
        try:
            return self._execute(
                "DELETE FROM anomalies WHERE user_id = %s::uuid AND model = ANY(%s::text[])",
                (uid, names),
            )
        except Exception as exc:
            logger.error(f"drop_obsolete_anomaly_models failed: {exc}")
            return 0

    def prune_anomalies(self, model: str, since: Optional[datetime],
                        keep_ids: List[str]) -> int:
        uid = self.user_id
        if not uid:
            return 0
        keep: List[str] = []
        for value in keep_ids or []:
            try:
                keep.append(str(uuid.UUID(str(value))))
            except (ValueError, TypeError, AttributeError):
                continue
        sql = (
            "DELETE FROM anomalies WHERE user_id = %s::uuid AND model = %s "
            "AND NOT (tx_id = ANY(%s::uuid[]))"
        )
        params: list[Any] = [uid, str(model)[:40], keep]
        if since is not None:
            if isinstance(since, int):
                since = since_nairobi(since)
            sql += (
                " AND EXISTS (SELECT 1 FROM transactions t WHERE t.id = anomalies.tx_id "
                "AND t.user_id = %s::uuid AND t.occurred_at >= %s)"
            )
            params.extend((uid, _aware_nairobi(since)))
        try:
            return self._execute(sql, tuple(params))
        except Exception as exc:
            logger.error(f"prune_anomalies failed: {exc}")
            return 0


    def get_user_row(self, user_id: Optional[str] = None) -> Optional[Dict]:
        uid = str(uuid.UUID(str(user_id or self.user_id or ''))) if (user_id or self.user_id) else None
        if not uid:
            return None
        return self._fetch_one(
            "SELECT id::text AS id, wa_jid_enc, status, consent_version, consent_at, daily_summary, weekly_summary, "
            "monthly_summary, private_summaries, reminders, business_mode, voice_notes, is_admin, "
            "coalesce(pin_verified_until > now(), false) AS pin_verified, "
            "coalesce(pin_locked_until > now(), false) AS pin_locked, "
            "CASE WHEN pending_command_expires > now() THEN pending_command END AS pending_command, "
            "coalesce(pending_action = 'delete' AND pending_action_expires > now(), false) AS delete_pending, "
            "last_ingest_at, created_at "
            "FROM users WHERE id = %s::uuid",
            (uid,),
            user_id=None,
        )

    def identify(self, hashes: List[bytes], jid_enc: str) -> Optional[Dict]:
        if not hashes:
            return None
        return self._fetch_one(
            "SELECT out_user_id::text AS user_id, out_status AS status FROM app.identify_user(%s::bytea[], %s)",
            (hashes, jid_enc),
            user_id=None,
        )

    def register(self, hashes: List[bytes], jid_enc: str, code: str,
                 signups_open: bool, max_users: int) -> Optional[Dict]:
        if not hashes:
            return None
        return self._fetch_one(
            "SELECT out_user_id::text AS user_id, out_outcome AS outcome "
            "FROM app.register_user(%s::bytea[], %s, %s, %s, %s)",
            (hashes, jid_enc, code[:128], bool(signups_open), int(max_users)),
            user_id=None,
        )

    def set_pending_command(self, user_id: str, command: Optional[str], ttl_minutes: int = 10) -> bool:
        if command is None:
            return self._execute(
                "UPDATE users SET pending_command = NULL, pending_command_expires = NULL WHERE id = %s::uuid",
                (user_id,), user_id=None,
            ) > 0
        return self._execute(
            "UPDATE users SET pending_command = %s, "
            "pending_command_expires = now() + make_interval(mins => %s) WHERE id = %s::uuid",
            (command[:700], max(1, min(int(ttl_minutes), 10080)), user_id),
            user_id=None,
        ) > 0

    def set_delete_pending(self, user_id: str, minutes: int) -> bool:
        return self._execute(
            "UPDATE users SET pending_action = 'delete', "
            "pending_action_expires = now() + make_interval(mins => %s), "
            "pending_command = NULL, pending_command_expires = NULL "
            "WHERE id = %s::uuid AND status = 'active'",
            (max(1, min(minutes, 30)), user_id),
            user_id=None,
        ) > 0

    def clear_pending(self, user_id: str) -> bool:
        return self._execute(
            "UPDATE users SET pending_action = NULL, pending_action_expires = NULL, "
            "pending_command = NULL, pending_command_expires = NULL WHERE id = %s::uuid",
            (user_id,),
            user_id=None,
        ) > 0

    def set_summary_flag(self, user_id: str, kind: str, enabled: bool) -> bool:
        column = {
            'daily': 'daily_summary', 'weekly': 'weekly_summary', 'monthly': 'monthly_summary',
            'private': 'private_summaries', 'reminders': 'reminders', 'business': 'business_mode', 'voice': 'voice_notes',
        }.get(kind)
        if column is None:
            return False
        return self._execute(
            f"UPDATE users SET {column} = %s WHERE id = %s::uuid AND status = 'active'",
            (bool(enabled), user_id),
            user_id=None,
        ) > 0

    def lock_user(self, user_id: str) -> None:
        self._fetch_one("SELECT app.lock_user(%s::uuid) AS ok", (user_id,), user_id=user_id)

    def record_consent(self, user_id: str, consent_version: str) -> bool:
        return self._execute(
            "UPDATE users SET consent_version = %s, consent_at = now() WHERE id = %s::uuid AND status = 'pending_consent'",
            (consent_version[:60], user_id), user_id=None,
        ) > 0

    def count_question(self, user_id: str, answered: bool) -> None:
        self._execute(
            "INSERT INTO usage_daily (day, user_id, questions, unanswered) "
            "VALUES ((now() AT TIME ZONE 'Africa/Nairobi')::date, %s::uuid, 1, %s) "
            "ON CONFLICT (day, user_id) DO UPDATE SET questions = usage_daily.questions + 1, "
            "unanswered = usage_daily.unanswered + EXCLUDED.unanswered",
            (user_id, 0 if answered else 1), user_id=user_id,
        )

    def get_goal(self, user_id: str) -> Optional[Dict]:
        return self._fetch_one(
            "SELECT amount::float8 AS amount, due_on::text AS due_on, started_on::text AS started_on "
            "FROM savings_goals WHERE user_id = %s::uuid",
            (user_id,), user_id=user_id,
        )

    def set_goal(self, user_id: str, amount: float, due_on: date, started_on: date) -> None:
        self._execute(
            "INSERT INTO savings_goals (user_id, amount, due_on, started_on) VALUES (%s::uuid, %s, %s, %s) "
            "ON CONFLICT (user_id) DO UPDATE SET amount = EXCLUDED.amount, due_on = EXCLUDED.due_on, "
            "started_on = EXCLUDED.started_on",
            (user_id, round(float(amount), 2), due_on, started_on), user_id=user_id,
        )

    def delete_goal(self, user_id: str) -> bool:
        return self._execute("DELETE FROM savings_goals WHERE user_id = %s::uuid", (user_id,), user_id=user_id) > 0

    def set_transaction_category(self, user_id: str, transaction_id: str, category: str) -> bool:
        changed = self._execute(
            "UPDATE transactions SET auto_category = coalesce(auto_category, category), category = %s "
            "WHERE user_id = %s::uuid AND transaction_id = %s",
            (category, user_id, transaction_id), user_id=user_id,
        ) > 0
        if changed:
            self._execute("SELECT app.touch_ingest(%s::uuid)", (user_id,), user_id=user_id)
        return changed

    def delete_user(self, user_id: str) -> bool:
        row = self._fetch_one("SELECT app.delete_current_user() AS deleted", (), user_id=user_id)
        return bool(row and row.get('deleted'))

    def consume_llm_quota(self, user_id: str, limit: int) -> bool:
        row = self._fetch_one(
            "SELECT app.consume_llm_quota(%s::uuid, %s) AS allowed",
            (user_id, max(1, min(int(limit), 10000))),
            user_id=user_id,
        )
        return bool(row and row.get('allowed'))

    def issue_link_token(self, user_id: str, token_hash: bytes, ttl: int, purpose: str) -> str:
        row = self._fetch_one(
            "SELECT app.issue_link_token(%s::uuid, %s::bytea, %s, %s) AS outcome",
            (user_id, token_hash, max(60, min(int(ttl), 3600)), purpose),
            user_id=user_id,
        )
        return str(row['outcome']) if row else 'inactive'

    def peek_link_token(self, token_hash: bytes, purpose: str) -> Optional[str]:
        row = self._fetch_one(
            "SELECT app.peek_link_token(%s::bytea, %s)::text AS user_id",
            (token_hash, purpose),
            user_id=None,
        )
        return None if row is None else row.get('user_id')

    def consume_link_token(self, token_hash: bytes, purpose: str) -> Optional[str]:
        row = self._fetch_one(
            "SELECT app.consume_link_token(%s::bytea, %s)::text AS user_id",
            (token_hash, purpose),
            user_id=None,
        )
        return None if row is None else row.get('user_id')

    def transaction_count(self, user_id: str) -> int:
        row = self._fetch_one(
            "SELECT count(*)::bigint AS n FROM transactions WHERE user_id = %s::uuid",
            (user_id,),
            user_id=user_id,
        )
        return int(row['n']) if row else 0

    def issue_device_code(self, user_id: str, code_hash: bytes, ttl: int) -> str:
        row = self._fetch_one(
            "SELECT app.issue_device_code(%s::uuid, %s::bytea, %s) AS outcome",
            (user_id, code_hash, max(60, min(int(ttl), 1800))),
            user_id=user_id,
        )
        return str(row['outcome']) if row else 'inactive'

    def device_code_info(self, code_hash: bytes) -> Optional[Dict]:
        return self._fetch_one(
            "SELECT out_new_pin AS new_pin, out_pin_hash AS pin_hash FROM app.device_code_info(%s::bytea)",
            (code_hash,), user_id=None,
        )

    def redeem_device_code(self, code_hash: bytes, key_hash: bytes, label: str, success: bool,
                           new_pin_hash: Optional[str]) -> Dict[str, Optional[str]]:
        row = self._fetch_one(
            "SELECT out_device_id::text AS device_id, out_user_id::text AS user_id, out_outcome AS outcome "
            "FROM app.redeem_device_code(%s::bytea, %s::bytea, %s, %s, %s)",
            (code_hash, key_hash, str(label)[:60], bool(success), new_pin_hash),
            user_id=None,
        )
        return row or {'device_id': None, 'user_id': None, 'outcome': 'invalid'}

    def device_pin_info(self, key_hash: bytes) -> Optional[Dict]:
        return self._fetch_one(
            "SELECT out_new_pin AS new_pin, out_pin_hash AS pin_hash FROM app.device_pin_info(%s::bytea)",
            (key_hash,), user_id=None,
        )

    def device_pin(self, key_hash: bytes, success: bool, new_pin_hash: Optional[str]) -> str:
        row = self._fetch_one(
            "SELECT app.device_pin(%s::bytea, %s, %s) AS result", (key_hash, bool(success), new_pin_hash), user_id=None,
        )
        return str(row['result']) if row else 'invalid'

    def admin_invite(self, admin_id: str, code_hash: bytes, note: str, uses: int, days: int) -> None:
        self._fetch_one(
            "SELECT app.admin_invite(%s::uuid, %s::bytea, %s, %s, %s) AS ok",
            (admin_id, code_hash, note, uses, days), user_id=admin_id,
        )

    def admin_invites(self, admin_id: str) -> List[Dict]:
        return self._fetch_all(
            "SELECT out_id AS id, out_note AS note, out_uses AS uses, out_max_uses AS max_uses, "
            "out_expires_at AS expires_at FROM app.admin_invites(%s::uuid)",
            (admin_id,), user_id=admin_id,
        )

    def admin_revoke_invites(self, admin_id: str, invite_id: str) -> int:
        row = self._fetch_one(
            "SELECT app.admin_revoke_invites(%s::uuid, %s) AS n", (admin_id, invite_id), user_id=admin_id,
        )
        return int(row['n']) if row else 0

    def admin_users(self, admin_id: str, search: str = '') -> List[Dict]:
        return self._fetch_all(
            "SELECT out_id::text AS id, out_note AS note, out_status AS status, out_is_admin AS is_admin, "
            "out_created_at AS created_at, out_last_seen_at AS last_seen_at, out_phones AS phones, "
            "out_transactions AS transactions, out_total AS total FROM app.admin_users(%s::uuid, %s)",
            (admin_id, search), user_id=admin_id,
        )

    def admin_note(self, admin_id: str, user_id: str, note: str) -> bool:
        row = self._fetch_one(
            "SELECT app.admin_note(%s::uuid, %s::uuid, %s) AS ok", (admin_id, user_id, note), user_id=admin_id,
        )
        return bool(row and row['ok'])

    def admin_reset_pin(self, admin_id: str, user_id: str) -> bool:
        row = self._fetch_one(
            "SELECT app.admin_reset_pin(%s::uuid, %s::uuid) AS ok", (admin_id, user_id), user_id=admin_id,
        )
        return bool(row and row['ok'])

    def admin_usage(self, admin_id: str) -> Dict:
        return self._fetch_one(
            "SELECT out_users AS users, out_today AS today, out_week AS week, out_month AS month, "
            "out_questions AS questions, out_unanswered AS unanswered FROM app.admin_usage(%s::uuid)",
            (admin_id,), user_id=admin_id,
        ) or {}

    def device_info(self, key_hash: bytes, touch: bool = True) -> Optional[Dict]:
        return self._fetch_one(
            "SELECT out_device_id::text AS device_id, out_user_id::text AS user_id, out_label AS label, "
            "out_last_sync_at AS last_sync_at, out_saved_total AS saved_total, out_queued_total AS queued_total "
            "FROM app.device_info(%s::bytea, %s)",
            (key_hash, bool(touch)),
            user_id=None,
        )

    def revoke_device_key(self, key_hash: bytes) -> bool:
        row = self._fetch_one("SELECT app.revoke_device_key(%s::bytea) AS revoked", (key_hash,), user_id=None)
        return bool(row and row.get('revoked'))

    def revoke_device(self, user_id: str, device_id: str) -> bool:
        row = self._fetch_one(
            "SELECT app.revoke_device(%s::uuid, %s::uuid) AS revoked", (user_id, device_id), user_id=user_id,
        )
        return bool(row and row.get('revoked'))

    def list_devices(self, user_id: str) -> List[Dict]:
        return self._fetch_all(
            "SELECT id::text AS id, label, created_at, last_seen_at, last_sync_at, saved_total, queued_total "
            "FROM devices WHERE user_id = %s::uuid AND revoked_at IS NULL ORDER BY created_at, id",
            (user_id,),
            user_id=user_id,
        )

    def queue_device_batch(self, key_hash: bytes, rows: List[Dict], daily_cap: int, max_transactions: int) -> str:
        row = self._fetch_one(
            "SELECT out_outcome AS outcome FROM app.queue_device_batch(%s::bytea, %s::jsonb, %s, %s, %s)",
            (key_hash, json.dumps(rows, default=str), len(rows), int(daily_cap), int(max_transactions)),
            user_id=None,
        )
        return str(row['outcome']) if row else 'error'

    def claim_device_batches(self, limit: int) -> List[Dict]:
        return self._fetch_all(
            "SELECT out_id::text AS id, out_device_id::text AS device_id, out_user_id::text AS user_id, "
            "out_payload AS payload, out_attempts AS attempts FROM app.claim_device_batches(%s)",
            (max(1, min(int(limit), 20)),),
            user_id=None,
        )

    def complete_device_batch(self, batch_id: str, user_id: str, inserted: int) -> None:
        self._fetch_one(
            "SELECT app.complete_device_batch(%s::uuid, %s::uuid, %s) AS ok",
            (batch_id, user_id, int(inserted)),
            user_id=user_id,
        )

    def fail_device_batch(self, batch_id: str, user_id: str, error: str, max_attempts: int = 3) -> None:
        self._fetch_one(
            "SELECT app.fail_device_batch(%s::uuid, %s::uuid, %s, %s) AS ok",
            (batch_id, user_id, str(error)[:500], int(max_attempts)),
            user_id=user_id,
        )

    def device_work_pending(self, user_id: str) -> bool:
        row = self._fetch_one(
            "SELECT app.device_work_pending(%s::uuid) AS pending", (user_id,), user_id=None,
        )
        return bool(row and row.get('pending'))

    def enqueue_outbox(self, user_id: str, kind: str, body: str, dedupe_key: str) -> bool:
        row = self._fetch_one(
            "SELECT app.enqueue_outbox(%s::uuid, %s, %s, %s) AS queued",
            (user_id, kind, str(body)[:3500], str(dedupe_key)[:120]),
            user_id=user_id,
        )
        return bool(row and row.get('queued'))

    def outbox_has(self, user_id: str, dedupe_key: str) -> bool:
        row = self._fetch_one(
            "SELECT app.outbox_has(%s::uuid, %s) AS present",
            (user_id, str(dedupe_key)[:120]),
            user_id=user_id,
        )
        return bool(row and row.get('present'))

    def claim_outbox(self, limit: int) -> List[Dict]:
        from src.crypto import decrypt_jid

        rows = self._fetch_all(
            "SELECT o.out_id::text AS id, o.out_user_id::text AS user_id, u.wa_jid_enc, o.out_kind AS kind, o.out_body AS body "
            "FROM app.claim_outbox(%s) o JOIN users u ON u.id = o.out_user_id",
            (max(1, min(int(limit), 100)),),
            user_id=None,
        )
        result = []
        for row in rows:
            try:
                jid = decrypt_jid(str(row.get('wa_jid_enc') or ''))
            except Exception as exc:
                logger.warning('Skipping outbox item %s with undecryptable JID: %s', row.get('id'), exc)
                self.ack_outbox(int(row['id']), False)
                continue
            result.append({'id': int(row['id']), 'user_id': row['user_id'], 'jid': jid, 'kind': row['kind'], 'body': row['body']})
        return result

    def ack_outbox(self, outbox_id: int, delivered: bool) -> bool:
        row = self._fetch_one(
            "SELECT app.ack_outbox(%s::bigint, %s) AS acked",
            (int(outbox_id), bool(delivered)),
            user_id=None,
        )
        return bool(row and row.get('acked'))

    def list_users_for(self, kind: str) -> List[str]:
        rows = self._fetch_all(
            "SELECT out_user_id::text AS user_id FROM app.list_users_for(%s)", (kind,),
            user_id=None,
        )
        return [str(r['user_id']) for r in rows]


class LocalFileDB:

    def __init__(self, rows: Optional[List[Dict]] = None, state_dir: Optional[str] = None):
        self._state_dir = Path(state_dir) if state_dir else None
        self._rule_store = RuleStore(self._state_dir / 'category_rules.json') if self._state_dir else None
        self._rules: Dict[str, str] = self._rule_store.load() if self._rule_store else {}
        self._base = self._with_ids(build_frame(rows or []))
        self._df = apply_rules(self._base, self._rules)
        self._revision = 0
        self._budgets: Dict[tuple[str, str], Dict] = {}
        self._load_budgets()
        self._alerts: Dict[tuple[str, str, str], Dict] = {}
        self._baselines: List[Dict] = []
        self._anomalies: Dict[tuple[str, str], Dict] = {}

    @staticmethod
    def _with_ids(frame: pd.DataFrame) -> pd.DataFrame:
        if frame.empty:
            return frame
        frame = frame.copy()
        namespace = uuid.UUID('6f1c5a52-0f55-4a37-9a39-2d1e0d4e9a10')
        frame['id'] = [
            str(uuid.uuid5(namespace, str(tid))) if existing is None or (isinstance(existing, float) and pd.isna(existing))
            else str(existing)
            for existing, tid in zip(frame['id'], frame['transaction_id'])
        ]
        return frame

    def set_user(self, _user_id: Optional[str]) -> None:
        if _user_id not in (None, 'local-file'):
            raise ValueError("LocalFileDB supports only the local-file account")

    def get_user(self) -> Optional[str]:
        return 'local-file'

    def close(self) -> None:
        return None

    def ping(self) -> bool:
        return True

    def load_rows(self, rows: List[Dict]) -> int:
        self._base = self._with_ids(build_frame(rows))
        self._df = apply_rules(self._base, self._rules)
        self._revision += 1
        return len(self._df)

    def get_ingest_stamp(self) -> str:
        return f'local-{len(self._df)}-{self._revision}'

    def get_category_rules(self) -> Dict[str, str]:
        return dict(self._rules)

    def set_category_rules(self, keys: List[str], category: str) -> int:
        before = self._df['merchant_category'].copy() if not self._df.empty else None
        for key in keys:
            self._rules[recipient_key(key)] = category
        if self._rule_store:
            self._rule_store.save(self._rules)
        return self._reapply(before)

    def remove_category_rules(self, keys: List[str]) -> int:
        before = self._df['merchant_category'].copy() if not self._df.empty else None
        for key in keys:
            self._rules.pop(recipient_key(key), None)
        if self._rule_store:
            self._rule_store.save(self._rules)
        return self._reapply(before)

    def _reapply(self, before) -> int:
        self._df = apply_rules(self._base, self._rules)
        self._revision += 1
        if before is None or self._df.empty:
            return 0
        return int((before.reset_index(drop=True) != self._df['merchant_category'].reset_index(drop=True)).sum())

    def _budget_file(self) -> Optional[Path]:
        return (self._state_dir / 'budgets.json') if self._state_dir else None

    def _load_budgets(self) -> None:
        path = self._budget_file()
        if path is None or not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        for row in raw.get('budgets', []) if isinstance(raw, dict) else []:
            try:
                category = str(row['category']).strip().lower()
                period = str(row['period']).strip().lower()
                limit = float(row['limit_amount'])
                pct = int(row.get('alert_threshold_pct', 80))
            except (KeyError, TypeError, ValueError):
                continue
            if period in ('weekly', 'monthly') and limit > 0 and category:
                self._budgets[(category, period)] = {
                    'id': str(row.get('id') or uuid.uuid4()), 'category': category, 'period': period,
                    'limit_amount': limit, 'alert_threshold_pct': max(1, min(100, pct)),
                }

    def _save_budgets(self) -> None:
        path = self._budget_file()
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix='.budgets-', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                json.dump({'version': 1, 'budgets': list(self._budgets.values())}, handle, indent=2)
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def save_spending_baselines(self, baselines: List[Dict]) -> int:
        self._baselines = list(baselines or [])
        return len(self._baselines)

    def save_anomalies(self, flagged: List[Dict]) -> int:
        for item in flagged or []:
            key = (str(item.get('tx_uuid') or item.get('id')), str(item.get('model') or 'unknown'))
            self._anomalies[key] = {
                'tx_uuid': key[0], 'model': key[1], 'score': float(item.get('score') or 0),
                'reasons': list(item.get('reasons') or []), 'amount': float(item.get('amount') or 0),
                'recipient': str(item.get('recipient') or 'Unknown'),
                'merchant_category': str(item.get('merchant_category') or 'other'),
                'timestamp': str(item.get('timestamp') or ''), 'created_at': now_nairobi().isoformat(),
            }
        return len(flagged or [])

    def get_saved_anomalies(self, days: Optional[int] = None, limit: Optional[int] = None) -> List[Dict]:
        rows = sorted(self._anomalies.values(), key=lambda r: r['timestamp'], reverse=True)
        if days:
            cutoff = since_nairobi(days).isoformat()
            rows = [r for r in rows if r['timestamp'] >= cutoff]
        if limit:
            rows = rows[:int(limit)]
        return [dict(r) for r in rows]

    def drop_obsolete_anomaly_models(self, models: List[str]) -> int:
        doomed = [k for k in self._anomalies if k[1] in set(models or [])]
        for key in doomed:
            del self._anomalies[key]
        return len(doomed)

    def prune_anomalies(self, model: str, since: Optional[datetime], keep_ids: List[str]) -> int:
        keep = {str(k) for k in keep_ids or []}
        doomed = [k for k in self._anomalies if k[1] == model and k[0] not in keep]
        for key in doomed:
            del self._anomalies[key]
        return len(doomed)

    def insert_transactions(self, df: pd.DataFrame, batch_size: int = 200, overwrite: bool = True,
                            import_id: Optional[str] = None, count_inserts_only: bool = False) -> int:
        if df.empty:
            return 0
        existing = self._df.to_dict(orient='records') if not self._df.empty else []
        incoming_frame = build_frame(df.to_dict(orient='records'))
        incoming = incoming_frame.to_dict(orient='records')
        accepted = incoming_frame
        if 'transaction_id' in incoming_frame.columns:
            accepted = incoming_frame.drop_duplicates(
                subset=['transaction_id'],
                keep='last' if overwrite else 'first',
            )
            if not overwrite:
                existing_ids = set(self._df['transaction_id'].dropna())
                accepted = accepted[~accepted['transaction_id'].isin(existing_ids)]
        accepted_count = len(accepted)
        combined = build_frame(existing + incoming)
        if 'transaction_id' in combined.columns:
            combined = combined.drop_duplicates(subset=['transaction_id'], keep='last' if overwrite else 'first')
        self._base = self._with_ids(combined.reset_index(drop=True))
        self._df = apply_rules(self._base, self._rules)
        self._revision += 1
        return accepted_count

    def transaction_exists(self, transaction_id: str) -> bool:
        if self._df.empty:
            return False
        return bool((self._df['transaction_id'] == transaction_id).any())

    supports_sql = False

    def execute_query(self, sql: str, strict: bool = False) -> List[Dict]:
        raise NotImplementedError('The offline dashboard answers from the local data and does not run SQL.')

    def _filtered(self, days: Optional[int] = None, date_from: Optional[str] = None,
                  date_to: Optional[str] = None) -> pd.DataFrame:
        df = self._df
        if df.empty:
            return df
        if date_from:
            try:
                start = datetime.strptime(date_from[:10], '%Y-%m-%d')
                df = df[df['timestamp'] >= pd.Timestamp(start)]
            except ValueError:
                logger.warning(f"Ignoring invalid date_from: {date_from!r}")
        if date_to:
            try:
                end = datetime.strptime(date_to[:10], '%Y-%m-%d') + timedelta(days=1)
                df = df[df['timestamp'] < pd.Timestamp(end)]
            except ValueError:
                logger.warning(f"Ignoring invalid date_to: {date_to!r}")
        if date_from is None and date_to is None and days is not None:
            since = pd.Timestamp(since_nairobi(days))
            df = df[df['timestamp'] >= since]
        return df

    def get_transactions(self, days: Optional[int] = 30, limit: Optional[int] = 1000) -> List[Dict]:
        df = self._filtered(days=days).sort_values('timestamp', ascending=False)
        if limit is not None:
            df = df.head(limit)
        return [_serialize_row(r) for r in df.to_dict(orient='records')]

    def get_transactions_range(self, date_from: Optional[str] = None,
                               date_to: Optional[str] = None, limit: int = 20000) -> List[Dict]:
        df = self._filtered(date_from=date_from, date_to=date_to).sort_values('timestamp', ascending=True).head(limit)
        return [_serialize_row(r) for r in df.to_dict(orient='records')]

    def get_frame(self, days: Optional[int] = None, date_from: Optional[str] = None,
                  date_to: Optional[str] = None, limit: int = 200000) -> pd.DataFrame:
        if date_from is not None or date_to is not None:
            return self._filtered(date_from=date_from, date_to=date_to).head(limit).copy()
        return self._filtered(days=days).head(limit).copy()

    def _latest_balance(self) -> float:
        newest = newest_balance(self._df)
        return newest[1] if newest else 0.0

    def get_today_summary(self) -> Dict:
        start = pd.Timestamp(today_nairobi())
        df = self._df[self._df['timestamp'] >= start].sort_values('timestamp', ascending=False)
        return _summarize(df, self._latest_balance())

    def get_range_summary(self, days: Optional[int] = 30) -> Dict:
        df = self._filtered(days=days).sort_values('timestamp', ascending=False)
        return _summarize(df, self._latest_balance())

    def get_period_report(self, start: date, end: date, top_n: int = 5) -> Dict:
        df = self._df[(self._df['timestamp'] >= pd.Timestamp(start)) & (self._df['timestamp'] < pd.Timestamp(end))]
        report: Dict = {
            'start': start.isoformat(),
            'end': (end - timedelta(days=1)).isoformat(),
            'days': (end - start).days,
            'total_transactions': int(len(df)),
            'total_spent': 0.0,
            'total_received': 0.0,
            'total_fees': 0.0,
            'debit_count': 0,
            'credit_count': 0,
            'closing_balance': None,
            'categories': [],
            'merchants': [],
            'biggest_expense': None,
            'busiest_day': None,
        }
        newest = newest_balance(df, start, end)
        if newest:
            report['closing_balance'] = newest[1]
        if df.empty:
            return report
        debits = df[df['is_spend']]
        credits = df[df['is_income']]
        report['debit_count'] = int(len(debits))
        report['credit_count'] = int(len(credits))
        report['total_spent'] = float(debits['amount'].sum()) if not debits.empty else 0.0
        report['total_received'] = float(credits['amount'].sum()) if not credits.empty else 0.0
        report['total_fees'] = float(debits['transaction_cost'].sum()) if not debits.empty else 0.0
        if not debits.empty:
            by_cat = debits.groupby('merchant_category').agg(total_amount=('amount', 'sum'), transaction_count=('amount', 'count')).reset_index().sort_values('total_amount', ascending=False)
            report['categories'] = [{'category': r['merchant_category'], 'total_amount': float(r['total_amount']), 'transaction_count': int(r['transaction_count'])} for _, r in by_cat.iterrows()]
            by_merch = debits.groupby('recipient').agg(total_amount=('amount', 'sum'), transactions=('amount', 'count')).reset_index().sort_values('total_amount', ascending=False).head(top_n)
            report['merchants'] = [{'recipient': r['recipient'], 'total_amount': float(r['total_amount']), 'transactions': int(r['transactions'])} for _, r in by_merch.iterrows()]
            biggest = debits.loc[debits['amount'].idxmax()]
            report['biggest_expense'] = {'amount': float(biggest['amount']), 'recipient': str(biggest['recipient']), 'timestamp': biggest['timestamp'].isoformat()}
            per_day = debits.groupby('date')['amount'].sum()
            top_day = per_day.idxmax()
            report['busiest_day'] = {
                'date': pd.Timestamp(top_day).date().isoformat(),
                'total_spent': float(per_day.loc[top_day]),
            }
        return report

    def get_spending_by_category(self, days: Optional[int] = 30) -> List[Dict]:
        df = self._filtered(days=days)
        debits = df[df['is_spend']] if not df.empty else df
        if debits.empty:
            return []
        g = (debits.groupby('merchant_category')
             .agg(total_amount=('amount', 'sum'), transaction_count=('amount', 'count'),
                  avg_amount=('amount', 'mean'), total_transaction_cost=('transaction_cost', 'sum'))
             .reset_index().sort_values('total_amount', ascending=False))
        return g.to_dict(orient='records')

    def get_daily_trend(self, days: Optional[int] = 30) -> List[Dict]:
        df = self._filtered(days=days)
        if df.empty:
            return []
        debits = df[df['is_spend']].groupby('date')['amount'].sum().rename('total_spent')
        credits = df[df['is_income']].groupby('date')['amount'].sum().rename('total_received')
        merged = pd.concat([debits, credits], axis=1).fillna(0.0).sort_index().reset_index()
        merged['date'] = pd.to_datetime(merged['date']).dt.strftime('%Y-%m-%d')
        return merged.to_dict(orient='records')

    def get_top_merchants(self, days: Optional[int] = 30, limit: Optional[int] = 10) -> List[Dict]:
        df = self._filtered(days=days)
        debits = df[df['is_spend']] if not df.empty else df
        if debits.empty:
            return []
        top = (debits.groupby('recipient')['amount'].agg(['sum', 'count']).reset_index()
               .rename(columns={'sum': 'total_amount', 'count': 'transactions'})
               .sort_values('total_amount', ascending=False))
        if limit is not None:
            top = top.head(limit)
        return top.to_dict(orient='records')

    def get_anomalies(self, threshold: float = 2.5, days: Optional[int] = 90) -> List[Dict]:
        df = self._filtered(days=days)
        debits = df[df['is_spend']].copy() if not df.empty else df
        if len(debits) < 2:
            return []
        std = debits['amount'].std()
        if pd.isna(std) or std == 0:
            return []
        debits['zscore'] = (debits['amount'] - debits['amount'].mean()) / std
        flagged = debits[debits['zscore'].abs() > threshold]
        return [_serialize_row(r) for r in flagged[['transaction_id', 'amount', 'recipient', 'timestamp', 'zscore']].to_dict(orient='records')]

    def upsert_budget(self, category: str, limit_amount: float, period: str = 'monthly',
                      alert_threshold_pct: int = 80) -> Optional[Dict]:
        key = (category.strip().lower(), period.strip().lower())
        existing = self._budgets.get(key)
        bid = existing['id'] if existing else str(uuid.uuid4())
        row = {
            'id': bid,
            'category': key[0],
            'period': key[1],
            'limit_amount': float(limit_amount),
            'alert_threshold_pct': int(alert_threshold_pct),
        }
        self._budgets[key] = row
        self._save_budgets()
        return dict(row)

    def get_budget_status(self) -> List[Dict]:
        out = []
        for (_, period), b in sorted(self._budgets.items()):
            start, end = _period_bounds_nairobi(period)
            s_naive, e_naive = start.replace(tzinfo=None), end.replace(tzinfo=None)
            spent = 0.0
            if not self._df.empty:
                sub = self._df[
                    self._df['is_spend']
                    & (self._df['merchant_category'] == b['category'])
                    & (self._df['timestamp'] >= pd.Timestamp(s_naive))
                    & (self._df['timestamp'] < pd.Timestamp(e_naive))
                ]
                spent = float(sub['amount'].sum())
            out.append({
                'budget_id': b['id'],
                'category': b['category'],
                'period': b['period'],
                'limit_amount': b['limit_amount'],
                'alert_threshold_pct': b['alert_threshold_pct'],
                'spent_this_period': spent,
            })
        return out

    def get_recent_budget_alerts(self, since_days: int = 45) -> List[Dict]:
        cutoff = (today_nairobi() - timedelta(days=since_days)).isoformat()
        return [dict(v) for v in self._alerts.values() if v['period_start'] >= cutoff]

    def record_budget_alert(self, budget_id: str, period_start: str, alert_level: str,
                            amount_spent: float = 0.0) -> bool:
        self._alerts[(budget_id, period_start, alert_level)] = {
            'budget_id': budget_id,
            'period_start': period_start,
            'alert_level': alert_level,
        }
        return True

    def get_schema(self) -> str:
        return ""
