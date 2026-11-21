import logging
from contextlib import contextmanager
from collections.abc import Iterator
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import DbSettings

logger = logging.getLogger(__name__)


class Database:
    def __init__(self, settings: DbSettings, max_size: int = 10):
        self._pool = ConnectionPool(
            conninfo=settings.conninfo(),
            min_size=1,
            max_size=max_size,
            kwargs={"row_factory": dict_row, "autocommit": False},
            open=False,
            timeout=10,
            max_lifetime=1800,
        )

    def open(self) -> None:
        self._pool.open(wait=True, timeout=15)

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def tx(self, user_id: UUID | None = None) -> Iterator[psycopg.Connection]:
        with self._pool.connection() as conn:
            if user_id is not None:
                conn.execute("SELECT set_config('app.user_id', %s, true)", (str(UUID(str(user_id))),))
            yield conn

    def ping(self) -> bool:
        try:
            with self.tx() as conn:
                conn.execute("SELECT 1")
            return True
        except Exception:
            logger.exception("database ping failed")
            return False


def audit(conn: psycopg.Connection, event: str, user_id: UUID | None = None, **meta) -> None:
    import json

    safe = {k: v for k, v in meta.items() if isinstance(v, (int, float, bool, str)) and len(str(v)) <= 80}
    conn.execute(
        "INSERT INTO audit_log (user_id, event, meta) VALUES (%s, %s, %s::jsonb)",
        (str(user_id) if user_id else None, event[:60], json.dumps(safe)),
    )
