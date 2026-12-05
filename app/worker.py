
from __future__ import annotations

import json
import logging
import os
import pathlib
import signal
import time
from typing import Any, Dict, List

import pandas as pd

from app.api.deps import analyzer_for, clip as _clip
from app.config import database, env_int
from src.chat_common import daily_summary_text, period_summary_text
from src.security import install_log_redaction
from src.timeutil import last_full_month, last_full_week, now_nairobi

install_log_redaction()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

HEARTBEAT = pathlib.Path(os.getenv('PP_WORKER_HEARTBEAT', '/tmp/pp-worker-alive'))
BATCH_LIMIT = env_int('PP_IMPORT_BATCH_LIMIT', 10, 1, 20)
FANOUT_SECONDS = env_int('PP_FANOUT_SECONDS', 300, 30, 86_400)
POLL_SECONDS = 2
DAILY_HOUR = env_int('PP_DAILY_SUMMARY_HOUR', 22, 0, 23)

_running = True


def _stop(_signum, _frame) -> None:
    global _running
    _running = False


def _decode_payload(raw: Any) -> List[Dict[str, Any]]:
    if isinstance(raw, str):
        value = json.loads(raw)
    else:
        value = raw
    if not isinstance(value, list):
        raise ValueError('invalid batch payload')
    return [row for row in value if isinstance(row, dict)]


def process_import_batches() -> int:
    db = database('pp_worker')
    claims = db.claim_import_batches(BATCH_LIMIT)
    done = 0
    for batch in claims:
        batch_id = batch['id']
        uid = batch['user_id']
        import_id = batch['import_id']
        attempts = int(batch.get('attempts') or 0)
        try:
            payload = _decode_payload(batch.get('payload'))
            view = db.for_user(uid)
            inserted = view.insert_transactions(
                pd.DataFrame(payload), batch_size=200, overwrite=False,
                import_id=import_id, count_inserts_only=True,
            )
            duplicates = max(0, len(payload) - inserted)
            db.complete_import_batch(batch_id, uid, import_id, inserted, duplicates)
            done += 1
        except Exception as exc:
            logger.warning('Import batch %s failed (attempt %s): %s', batch_id, attempts, exc)
            try:
                db.fail_import_batch(batch_id, uid, import_id, str(exc)[:500], 3)
            except Exception as inner:
                logger.warning('Could not record failure for batch %s: %s', batch_id, inner)
    return done


def process_device_batches() -> int:
    db = database('pp_worker')
    done = 0
    for batch in db.claim_device_batches(BATCH_LIMIT):
        batch_id = batch['id']
        uid = batch['user_id']
        attempts = int(batch.get('attempts') or 0)
        try:
            payload = _decode_payload(batch.get('payload'))
            inserted = db.for_user(uid).insert_transactions(
                pd.DataFrame(payload), batch_size=200, overwrite=False, count_inserts_only=True,
            )
            db.complete_device_batch(batch_id, uid, inserted)
            done += 1
        except Exception as exc:
            logger.warning('Device batch %s failed (attempt %s): %s', batch_id, attempts, exc)
            try:
                db.fail_device_batch(batch_id, uid, str(exc)[:500], 3)
            except Exception as inner:
                logger.warning('Could not record failure for device batch %s: %s', batch_id, inner)
    return done


def _fanout_period(kind: str, window) -> int:
    db = database('pp_worker')
    start, _end = window
    dedupe = f'{kind}:{start.isoformat()}'
    sent = 0
    for uid in db.list_users_for(kind):
        try:
            if db.outbox_has(uid, dedupe):
                continue
            report = analyzer_for(uid, 'pp_worker').get_period_report(kind)
            body = _clip(period_summary_text(report, kind))
            if body and db.enqueue_outbox(uid, f'{kind}_summary', body, dedupe):
                sent += 1
        except Exception as exc:
            logger.warning('%s fan-out failed for %s: %s', kind.title(), uid, exc)
    return sent


def _empty_day_text(analyzer) -> str:
    frame = analyzer.get_frame()
    if frame is None or frame.empty:
        return ''
    lines = [f'Daily summary, {now_nairobi().strftime("%a %d %b")}', 'No new transactions were recorded today.']
    with_balance = frame.dropna(subset=['balance'])
    if not with_balance.empty:
        last = with_balance.sort_values('timestamp').iloc[-1]
        stamp = last['timestamp'].strftime('%d %b, %H:%M')
        lines.append(f'Latest balance: KES {float(last["balance"]):,.2f} (as of {stamp}).')
    lines.append(
        'To bring me up to date, upload a newer SMS backup with "upload" or paste new M-Pesa messages here. '
        'Send "daily off" to stop these.'
    )
    return '\n'.join(lines)


def fanout_daily() -> int:
    db = database('pp_worker')
    dedupe = f'daily:{now_nairobi().date().isoformat()}'
    sent = 0
    for uid in db.list_users_for('daily'):
        try:
            if db.outbox_has(uid, dedupe):
                continue
            analyzer = analyzer_for(uid, 'pp_worker')
            summary = analyzer.db.get_today_summary()
            if summary and int(summary.get('total_transactions') or 0) > 0:
                body = daily_summary_text(summary, manual_sms_hint=False)
            else:
                body = _empty_day_text(analyzer)
            body = _clip(body)
            if body and db.enqueue_outbox(uid, 'daily_summary', body, dedupe):
                sent += 1
        except Exception as exc:
            logger.warning('Daily fan-out failed for %s: %s', uid, exc)
    return sent


def fanout_weekly() -> int:
    return _fanout_period('weekly', last_full_week())


def fanout_monthly() -> int:
    return _fanout_period('monthly', last_full_month())


def fanout_budget_alerts() -> int:
    db = database('pp_worker')
    sent = 0
    for uid in db.list_users_for('budgets'):
        try:
            analyzer = analyzer_for(uid, 'pp_worker')
            alerts = analyzer.get_pending_budget_alerts()
        except Exception as exc:
            logger.warning('Budget check failed for %s: %s', uid, exc)
            continue
        for alert in alerts:
            key = f"budget:{alert['budget_id']}:{alert['alert_level']}:{alert['period_start']}"[:120]
            try:
                queued = db.enqueue_outbox(uid, 'budget_alert', _clip(alert.get('message')), key)
                if queued or db.outbox_has(uid, key):
                    analyzer.acknowledge_budget_alert(
                        alert['budget_id'], alert['period_start'], alert['alert_level'], alert['amount_spent']
                    )
                if queued:
                    sent += 1
            except Exception as exc:
                logger.warning('Budget alert enqueue failed for %s: %s', uid, exc)
    return sent


def run_once() -> None:
    processed = process_import_batches()
    if processed:
        logger.info('Processed %s import batch(es)', processed)
    synced = process_device_batches()
    if synced:
        logger.info('Processed %s device batch(es)', synced)


def main() -> None:
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    logger.info('PesaPilot worker started')
    next_fanout = 0.0
    last_daily = None
    try:
        while _running:
            try:
                run_once()
                now = time.monotonic()
                if now >= next_fanout:
                    weekly = fanout_weekly()
                    monthly = fanout_monthly()
                    alerts = fanout_budget_alerts()
                    database('pp_worker')._fetch_one('SELECT app.purge_expired() AS ok', (), user_id=None)
                    logger.info('Fan-out: %s weekly, %s monthly, %s budget alerts', weekly, monthly, alerts)
                    next_fanout = now + FANOUT_SECONDS
                local = now_nairobi()
                if local.hour >= DAILY_HOUR and last_daily != local.date():
                    last_daily = local.date()
                    logger.info('Daily 10 PM summaries queued: %s', fanout_daily())
                HEARTBEAT.write_text(str(int(time.time())))
            except Exception as exc:
                logger.exception('Worker loop error: %s', exc)
            time.sleep(POLL_SECONDS)
    finally:
        try:
            HEARTBEAT.unlink(missing_ok=True)
        except OSError:
            pass
        logger.info('PesaPilot worker stopped')


if __name__ == '__main__':
    main()
