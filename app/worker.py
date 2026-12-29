
from __future__ import annotations

import hashlib
import json
import logging
import os
import pathlib
import signal
import time
from datetime import timedelta
from typing import Any, Dict, List

import pandas as pd

from app.api.deps import analyzer_for, clip as _clip
from app.config import database, env_int
from src import planner
from src.chat_common import period_headline_text, today_headline_text
from src.frames import newest_balance
from src.security import install_log_redaction
from src.timeutil import last_full_month, last_full_week, now_nairobi

install_log_redaction()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

HEARTBEAT = pathlib.Path(os.getenv('PP_WORKER_HEARTBEAT', '/tmp/pp-worker-alive'))
BATCH_LIMIT = env_int('PP_SYNC_BATCH_LIMIT', 10, 1, 20)
FANOUT_SECONDS = env_int('PP_FANOUT_SECONDS', 300, 30, 86_400)
POLL_SECONDS = 2
FIRST_FACT_SECONDS = 30
REMINDER_HOURS = range(8, 21)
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


def _message(row: Dict[str, Any], text: str, private_text: str) -> str:
    return _clip(private_text if row.get('private_summaries') else text)


def _fanout_period(kind: str, window) -> int:
    db = database('pp_worker')
    start, _end = window
    dedupe = f'{kind}:{start.isoformat()}'
    sent = 0
    for uid in db.list_users_for(kind):
        try:
            if db.outbox_has(uid, dedupe):
                continue
            analyzer = analyzer_for(uid, 'pp_worker')
            report = analyzer.get_period_report(kind)
            word = 'week' if kind == 'weekly' else 'month'
            text = f'*Your {kind} summary*\n{period_headline_text(report, kind)}'
            goal = db.get_goal(uid) if kind == 'weekly' else None
            if goal:
                text += f'\n\n{planner.goal_text(analyzer.get_frame(), goal)}'
            if int((report.get('current') or {}).get('total_transactions') or 0):
                text += f'\nReply *{word} full* for details.'
            body = _message(db.get_user_row(uid) or {}, text, f'Your {kind} summary is ready. Reply *{word}* to see it.')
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
    newest = newest_balance(frame)
    if newest:
        lines.append(f'Latest balance: KES {newest[1]:,.2f} (as of {newest[0].strftime("%d %b, %H:%M")}).')
    lines.append(
        'If you expected some, open the PesaPilot- app once so it can catch up. '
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
            row = db.get_user_row(uid) or {}
            summary = analyzer.db.get_today_summary()
            if summary and int(summary.get('total_transactions') or 0) > 0:
                text = f'*Your day*\n{today_headline_text(summary)}\nReply *today full* for details.'
                if row.get('business_mode'):
                    today = now_nairobi().date()
                    text = f"{planner.sales_line(analyzer.get_frame(), planner.Period(today, today, 'today'))}\n{text}"
            else:
                text = _empty_day_text(analyzer)
            body = _message(row, text, 'Your daily summary is ready. Reply *today* to see it.') if text else ''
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
                body = _message(db.get_user_row(uid) or {}, str(alert.get('message') or ''), 'You have a budget alert. Reply *budgets* to see it.')
                queued = db.enqueue_outbox(uid, 'budget_alert', body, key)
                if queued or db.outbox_has(uid, key):
                    analyzer.acknowledge_budget_alert(
                        alert['budget_id'], alert['period_start'], alert['alert_level'], alert['amount_spent']
                    )
                if queued:
                    sent += 1
            except Exception as exc:
                logger.warning('Budget alert enqueue failed for %s: %s', uid, exc)
    return sent


def fanout_reminders() -> int:
    db = database('pp_worker')
    today = now_nairobi().date()
    sent = 0
    for uid in db.list_users_for('reminders'):
        try:
            frame = analyzer_for(uid, 'pp_worker').get_frame()
            bills = planner.reminders_due(frame, today)
            row = db.get_user_row(uid) or {} if bills else {}
            for bill in bills:
                name = hashlib.sha256(str(bill['recipient']).encode('utf-8')).hexdigest()[:16]
                body = _message(row, planner.reminder_text(frame, bill, today),
                                'A regular payment is due soon. Reply *recurring payments* to see it.')
                if db.enqueue_outbox(uid, 'reminder', body, f"remind:{name}:{bill['due'].isoformat()}"):
                    sent += 1
        except Exception as exc:
            logger.warning('Reminder fan-out failed for %s: %s', uid, exc)
    return sent


def fanout_cash_questions() -> int:
    db = database('pp_worker')
    since = now_nairobi().date() - timedelta(days=1)
    sent = 0
    for uid in db.list_users_for('reminders'):
        try:
            frame = analyzer_for(uid, 'pp_worker').get_frame(days=2)
            rows = planner.latest_withdrawals(frame, since) if not frame.empty else frame
            if rows.empty:
                continue
            latest = rows.iloc[0]
            text = (f"You withdrew {planner.kes(latest['amount'])} on {latest['timestamp']:%d %b at %H:%M}. What was the cash for? "
                    'Reply like *cash food* or *cash rent*.')
            body = _message(db.get_user_row(uid) or {}, text, 'You withdrew some cash. Reply *cash* to tell me what it was for.')
            if db.enqueue_outbox(uid, 'cash_question', body, f"cash:{latest['transaction_id']}"):
                sent += 1
        except Exception as exc:
            logger.warning('Cash question failed for %s: %s', uid, exc)
    return sent


def fanout_first_facts() -> int:
    db = database('pp_worker')
    sent = 0
    for uid in db.list_users_for('first_sync'):
        try:
            frame = analyzer_for(uid, 'pp_worker').get_frame()
            if frame.empty:
                continue
            body = _message(db.get_user_row(uid) or {}, planner.first_fact_text(frame),
                            'Your phone is connected and your messages are in. Ask me "where does my money go" to start.')
            if db.enqueue_outbox(uid, 'first_fact', body, 'first_fact'):
                sent += 1
        except Exception as exc:
            logger.warning('First message failed for %s: %s', uid, exc)
    return sent


def run_once() -> None:
    synced = process_device_batches()
    if synced:
        logger.info('Processed %s device batch(es)', synced)


def main() -> None:
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    logger.info('PesaPilot worker started')
    next_fanout = 0.0
    next_first = 0.0
    last_reminders = None
    last_daily = None
    next_daily = 0.0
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
                    if local.hour in REMINDER_HOURS:
                        logger.info('Cash questions queued: %s', fanout_cash_questions())
                        if last_reminders != local.date():
                            last_reminders = local.date()
                            logger.info('Reminders queued: %s', fanout_reminders())
                if now >= next_first:
                    next_first = now + FIRST_FACT_SECONDS
                    fanout_first_facts()
                local = now_nairobi()
                if local.hour >= DAILY_HOUR and (last_daily != local.date() or now >= next_daily):
                    last_daily = local.date()
                    next_daily = now + FANOUT_SECONDS
                    logger.info('Daily summaries queued: %s', fanout_daily())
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
