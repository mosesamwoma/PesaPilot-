import logging
import signal
import time

from app.config import load_worker
from app.db import Database
from app.logging_setup import setup_logging
from app.services import ingest
from app.services.scheduler import Scheduler

logger = logging.getLogger("worker")

_stop = False


def _handle_signal(_signum, _frame) -> None:
    global _stop
    _stop = True


def run_once(db: Database, max_batches: int = 20, max_transactions: int = 100_000) -> int:
    processed = 0
    while processed < max_batches and ingest.process_next_batch(db, max_transactions):
        processed += 1
    ingest.finalize_imports(db)
    return processed


def main() -> None:
    setup_logging()
    settings = load_worker()
    db = Database(settings.db, max_size=4)
    db.open()
    scheduler = Scheduler(db, settings.summary_jitter_minutes)
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    logger.info("worker started")
    while not _stop:
        try:
            processed = run_once(db, max_transactions=settings.limits.max_transactions_per_user)
            scheduler.tick()
        except Exception:
            logger.exception("worker cycle failed")
            processed = 0
            time.sleep(5)
        if processed == 0:
            time.sleep(settings.poll_seconds)
    db.close()
    logger.info("worker stopped")


if __name__ == "__main__":
    main()
