import logging
import math
import threading
import time
from datetime import date
from typing import Dict, List, Optional, Union, cast

import pandas as pd

from src.chat_common import normalize_category
from src.database import PostgresDB
from src.groq_client import GroqClient
from src.name_mask import NameMask
from src.parse_sms import MpesaParser
from src.security import sanitize_for_prompt
from src.sql_guard import is_safe_select_sql
from src import forecasting
from src import fuliza as fuliza_tools
from src import savings as savings_tools
from src import anomaly_detector
from src import insights as insight_engine
from src import budget_monitor
from src.timeutil import report_window, since_nairobi, today_nairobi, window_before

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 300
CACHE_MAX_ENTRIES = 64
VALID_PERIODS = ('weekly', 'monthly')
MAX_BUDGET_LIMIT = 1_000_000_000
MAX_SQL_ATTEMPTS = 2
ANOMALY_HISTORY_DAYS = 730


def _aggregate_query_results(results: List[Dict], top_group_limit: int = 8) -> Dict:
    if not results:
        return {"row_count": 0}

    sample = results[0]
    numeric_cols = [
        k for k, v in sample.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    ]

    agg: Dict = {"row_count": len(results)}

    for col in numeric_cols:
        vals: List[Union[int, float]] = [
            cast(Union[int, float], r.get(col))
            for r in results if isinstance(r.get(col), (int, float))
        ]
        if not vals:
            continue
        agg[col] = {
            "sum": round(sum(vals), 2),
            "avg": round(sum(vals) / len(vals), 2),
            "min": round(min(vals), 2),
            "max": round(max(vals), 2),
            "count": len(vals),
        }

    amount_col = 'amount' if 'amount' in numeric_cols else (numeric_cols[0] if numeric_cols else None)
    for group_col in ('merchant_category', 'recipient', 'type'):
        if group_col in sample and amount_col:
            totals: Dict = {}
            for r in results:
                key = sanitize_for_prompt(r.get(group_col) or 'Unknown')
                val = r.get(amount_col)
                if isinstance(val, (int, float)):
                    totals[key] = totals.get(key, 0) + val
            if totals:
                ranked = sorted(totals.items(), key=lambda x: x[1], reverse=True)[:top_group_limit]
                agg[f"by_{group_col}"] = [
                    {"key": k, "total": round(v, 2)} for k, v in ranked
                ]
            break

    return agg


LLM_UNAVAILABLE_MESSAGE = "I couldn't reach the AI service just now. Please try again in a moment."


def _anomaly_fallback_text(anomalies: List[Dict], limit: int = 5) -> str:
    top = anomalies[:limit]
    lines = []
    for a in top:
        why = (a.get('reasons') or ['unusual for this recipient or category'])[0]
        lines.append(f"- {str(a.get('timestamp', ''))[:10]}: {why}")
    return f"{len(anomalies)} transaction(s) look unusual against your own pattern. Most notable:\n" + "\n".join(lines)


class MpesaAnalyzer:
    def __init__(self, db: Optional[PostgresDB] = None, user_id: Optional[str] = None):
        if db is not None:
            self.db = db
            if user_id:
                self.db.set_user(user_id)
        elif user_id is not None:
            self.db = PostgresDB(user_id=user_id)
        else:
            raise ValueError('MpesaAnalyzer needs a database handle or a user_id')
        self.groq = GroqClient(cache_namespace=self.db.get_user() or 'anon')
        self.groq.mask_source = self._name_mask
        self._cache: Dict = {}
        self._cache_lock = threading.RLock()

    def _cache_key(self, name: str) -> str:
        uid = self.db.get_user() or 'anon'
        stamp = 'none'
        get_stamp = getattr(self.db, 'get_ingest_stamp', None)
        if callable(get_stamp):
            try:
                stamp = str(get_stamp() or 'none')
            except Exception:
                stamp = 'none'
        return f'{uid}|{stamp}|{name}'

    def _cache_get(self, key: str):
        with self._cache_lock:
            entry = self._cache.get(key)
            if entry and time.time() - entry[0] < CACHE_TTL_SECONDS:
                return entry[1]
            self._cache.pop(key, None)
        return None

    def _cache_set(self, key: str, value) -> None:
        with self._cache_lock:
            if len(self._cache) >= CACHE_MAX_ENTRIES:
                now = time.time()
                self._cache = {k: v for k, v in self._cache.items() if now - v[0] < CACHE_TTL_SECONDS}
                while len(self._cache) >= CACHE_MAX_ENTRIES:
                    self._cache.pop(next(iter(self._cache)), None)
            self._cache[key] = (time.time(), value)

    def clear_cache(self) -> None:
        with self._cache_lock:
            self._cache.clear()

    def get_frame(self, days: Optional[int] = None) -> pd.DataFrame:
        key = self._cache_key(f'frame_{days}')
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        frame = self.db.get_frame(days=days)
        self._cache_set(key, frame)
        return frame

    def _name_mask(self) -> NameMask:
        key = self._cache_key('name_mask')
        mask = self._cache_get(key)
        if mask is None:
            frame = self.get_frame()
            mask = NameMask([] if frame is None or frame.empty else frame['recipient'].dropna().unique())
            self._cache_set(key, mask)
        return mask

    def custom_categories(self) -> List[str]:
        frame = self.get_frame()
        names = set(self.db.get_category_rules().values())
        if frame is not None and not frame.empty:
            names |= set(frame['merchant_category'].dropna().astype(str))
        return sorted(names - set(MpesaParser.CATEGORIES))

    def get_health(self) -> Dict:
        return insight_engine.financial_health(self.get_frame())

    def get_recurring(self, include_lapsed: bool = False) -> List[Dict]:
        return insight_engine.detect_recurring(self.get_frame(), include_lapsed=include_lapsed)

    def get_runway(self) -> Dict:
        return insight_engine.runway(self.get_frame())

    def get_smart_alerts(self) -> List[Dict]:
        return insight_engine.smart_alerts(self.get_frame())

    def build_context_string(self, days: Optional[int] = None) -> str:
        try:
            summary = self.db.get_range_summary(days=days) or {}
            category_data = self.db.get_spending_by_category(days=days) or []
            daily_trend = self.db.get_daily_trend(days=days) or []
            top_merchants = self.db.get_top_merchants(days=days, limit=5) or []
            anomalies = self.db.get_anomalies(days=days) or []

            total_spent = summary.get('total_spent', 0) or 0
            total_cost = summary.get('total_transaction_cost', 0) or 0
            lines = []

            period_label = f"last {days} days" if days is not None else "full history"
            lines.append(
                f"Summary ({period_label}): {summary.get('total_transactions', 0)} transactions, "
                f"Total Spent KES {total_spent:,.0f}, "
                f"Total Received KES {summary.get('total_received', 0):,.0f}, "
                f"Balance KES {summary.get('balance', 0):,.0f}."
            )
            if total_cost > 0:
                cost_pct = (total_cost / total_spent * 100) if total_spent else 0
                lines.append(
                    f"M-Pesa transaction fees paid: KES {total_cost:,.0f}"
                    f" ({cost_pct:.1f}% of total spending) — this is money lost to charges, "
                    f"not to purchases, and is worth calling out separately when relevant."
                )

            scoped = self.get_frame(days)
            fz = fuliza_tools.summarize(scoped)
            if fz['borrows']:
                state = 'cleared' if fz['cleared'] else f"about KES {fz['outstanding']:,.0f} still owed"
                lines.append(
                    f"Fuliza (overdraft loan, not income): used {fz['borrows']} time(s), borrowed KES {fz['borrowed']:,.0f}, "
                    f"estimated cost KES {fz['total_cost']:,.0f}, {state}."
                )
            sv = savings_tools.summarize(scoped)
            if sv['deposits'] or sv['withdrawals']:
                lines.append(
                    f"M-Shwari savings moves (not spending): in KES {sv['moved_in']:,.0f}, out KES {sv['moved_out']:,.0f}, "
                    f"net saved KES {sv['net_saved']:,.0f}."
                )
            refunds = fuliza_tools.refunds_summary(scoped)
            if refunds['count']:
                lines.append(f"Reversals credited back (refunds, not income): {refunds['count']} totalling KES {refunds['total']:,.0f}.")

            if category_data and total_spent > 0:
                cat_lines = []
                for c in sorted(category_data, key=lambda x: x.get('total_amount', 0), reverse=True)[:6]:
                    amt = c.get('total_amount', 0)
                    pct = (amt / total_spent * 100) if total_spent else 0
                    cat_lines.append(f"{sanitize_for_prompt(c.get('merchant_category') or 'Other', 30)}: KES {amt:,.0f} ({pct:.1f}%)")
                lines.append("Top spending categories: " + "; ".join(cat_lines))

            if top_merchants:
                merch_lines = [
                    f"{sanitize_for_prompt(m.get('recipient') or 'Unknown')}: KES {m.get('total_amount', 0):,.0f}"
                    for m in top_merchants[:5]
                ]
                lines.append("Top merchants/recipients: " + "; ".join(merch_lines))

            if daily_trend:
                recent = daily_trend[-7:] if len(daily_trend) > 7 else daily_trend
                trend_lines = [f"{d.get('date')}: KES {d.get('total_spent', 0):,.0f}" for d in recent]
                lines.append("Recent daily spend: " + "; ".join(trend_lines))

            if anomalies:
                anom_lines = [
                    f"KES {a.get('amount', 0):,.0f} to {sanitize_for_prompt(a.get('recipient') or 'unknown')} "
                    f"on {sanitize_for_prompt(a.get('timestamp') or '', 30)}"
                    for a in anomalies[:3]
                ]
                lines.append("Unusual transactions detected: " + "; ".join(anom_lines))

            frame = self.get_frame()
            if frame is not None and not frame.empty:
                first_seen = pd.Timestamp(frame['timestamp'].min())
                last_seen = pd.Timestamp(frame['timestamp'].max())
                lines.insert(0, (
                    f"Data coverage: {first_seen:%d %b %Y} to {last_seen:%d %b %Y}; today is {today_nairobi():%d %b %Y}. "
                    "If the question is about a period after the last transaction, say the data has not been updated since then."
                ))
                latest = frame.sort_values('timestamp', ascending=False).head(5)
                latest_lines = []
                for _, tx in latest.iterrows():
                    sign = '+' if tx['type'] in ('credit', 'refund', 'savings_in', 'fuliza') else '-'
                    latest_lines.append(
                        f"{pd.Timestamp(tx['timestamp']):%d %b %H:%M} {sign}KES {float(tx['amount']):,.0f} "
                        f"{sanitize_for_prompt(tx['recipient'] or 'Unknown', 40)}"
                    )
                lines.append("Latest 5 transactions (newest first): " + "; ".join(latest_lines))
            facts = insight_engine.facts_text(frame)
            if facts:
                lines.append("Verified analytics (computed from the full M-Pesa history):\n" + facts)

            return "\n".join(lines)
        except Exception as e:
            logger.error(f"build_context_string failed: {e}")
            return ""

    def ask_question(self, question: str, days: Optional[int] = None, row_limit: Optional[int] = None) -> Dict:
        try:
            context = self.build_context_string(days=days)
            schema = self.db.get_schema()

            sql = ''
            results = None
            feedback = ''
            sql_attempts = MAX_SQL_ATTEMPTS if getattr(self.db, 'supports_sql', True) else 0
            for attempt in range(sql_attempts):
                sql = self.groq.generate_sql(question, schema, days=days, row_limit=row_limit, feedback=feedback)
                logger.info("Generated SQL (attempt %s)", attempt + 1)
                if not sql:
                    break
                if not is_safe_select_sql(sql):
                    feedback = "the query was rejected by the safety checks; use a single plain SELECT with allowed functions only"
                    continue
                try:
                    results = self.db.execute_query(sql, strict=True)
                    break
                except Exception as query_error:
                    logger.error("Generated SQL failed to run (%s)", type(query_error).__name__)
                    feedback = str(query_error).splitlines()[0] if str(query_error) else 'execution error'
                    results = None

            if results is None:
                return {
                    'question': question,
                    'sql': sql,
                    'results': [],
                    'analysis': self.groq.chat(question, context=context) or LLM_UNAVAILABLE_MESSAGE,
                    'error': None,
                }

            aggregates = _aggregate_query_results(results)
            analysis = self.groq.analyze_results(question, sql, aggregates, context=context) or LLM_UNAVAILABLE_MESSAGE

            return {
                'question': question,
                'sql': sql,
                'results': results,
                'analysis': analysis,
                'error': None,
            }
        except Exception:
            logger.exception("ask_question failed")
            return {
                'question': question,
                'sql': '',
                'results': [],
                'analysis': "Sorry, I couldn't process that question. Please try rephrasing it.",
                'error': 'question_failed',
            }

    def get_dashboard_data(self, days: Optional[int] = None, force_refresh: bool = False) -> Dict:
        cache_key = self._cache_key(f'dashboard_{days}')
        if not force_refresh:
            cached = self._cache_get(cache_key)
            if cached is not None:
                return cached

        try:
            summary = self.db.get_range_summary(days=days)
            category_spend = self.db.get_spending_by_category(days=days)
            daily_trend = self.db.get_daily_trend(days=days)
            anomalies = self.db.get_anomalies(days=days)
            top_merchants = self.db.get_top_merchants(days=days, limit=10)
            recent_txs = self.db.get_transactions(days=days, limit=None)
            context = self.build_context_string(days=days)
            insights = self.groq.generate_insights(summary, extra_context=context) if summary else ""

            data = {
                'summary': summary,
                'spending_by_category': category_spend,
                'daily_trend': daily_trend,
                'anomalies': anomalies,
                'top_merchants': top_merchants,
                'recent_transactions': recent_txs,
                'insights': insights,
            }
            self._cache_set(cache_key, data)
            return data
        except Exception as e:
            logger.error(f"get_dashboard_data failed: {e}")
            return {}

    def get_forecast(self, horizon_days: int = 7) -> Dict:
        try:
            frame = self.get_frame(days=forecasting.TRAIN_HISTORY_DAYS)
            result = forecasting.generate_forecast(
                frame, horizon_days=horizon_days, namespace=self.db.get_user() or 'anon'
            )

            if not result.get('sufficient_data'):
                result['insight'] = result.get(
                    'message',
                    "I need a bit more transaction history before I can forecast your spending."
                )
                return result

            result['insight'] = self.groq.generate_forecast_insights(result)
            return result
        except Exception as e:
            logger.error(f"get_forecast failed: {e}")
            fallback_msg = "Could not generate a forecast right now. Please try again later."
            return {
                'sufficient_data': False,
                'history_days': 0,
                'min_required_days': forecasting.MIN_HISTORY_DAYS,
                'message': fallback_msg,
                'insight': fallback_msg,
            }

    def get_forecast_bundle(self) -> Dict:
        return {
            'horizon_7': self.get_forecast(horizon_days=7),
            'horizon_30': self.get_forecast(horizon_days=30),
        }

    def get_smart_anomalies(self, days: Optional[int] = None, force_refresh: bool = False) -> Dict:
        cache_key = self._cache_key(f'smart_anomalies_{days}')
        if not force_refresh:
            cached = self._cache_get(cache_key)
            if cached is not None:
                return cached

        try:
            frame = self.db.get_frame(days=ANOMALY_HISTORY_DAYS)
            since = pd.Timestamp(since_nairobi(days)) if days is not None else None

            baselines = anomaly_detector.compute_baselines(frame)
            if baselines:
                self.db.save_spending_baselines(baselines)

            self.db.drop_obsolete_anomaly_models(anomaly_detector.OBSOLETE_MODELS)
            flagged_all = anomaly_detector.detect_anomalies(frame)
            flagged = [a for a in flagged_all if since is None or pd.Timestamp(a['timestamp']) >= since]
            if flagged_all:
                self.db.save_anomalies(flagged_all)
            self.db.prune_anomalies(anomaly_detector.MODEL_NAME, None, [str(a['tx_uuid']) for a in flagged_all])

            reasons = {str(a['tx_uuid']): a for a in flagged}
            saved = []
            for row in self.db.get_saved_anomalies(days=days, limit=None):
                info = reasons.get(str(row.get('tx_uuid')))
                if info is None or row.get('model') != info.get('model'):
                    continue
                row['reasons'] = info['reasons']
                row['rules'] = info['rules']
                row['score'] = info['score']
                saved.append(row)
            saved.sort(key=lambda r: (float(r.get('score') or 0), float(r.get('amount') or 0)), reverse=True)

            insight = self.groq.generate_anomaly_insights(saved) if saved else ""
            if saved and not insight:
                insight = _anomaly_fallback_text(saved)

            result = {
                'anomalies': saved,
                'baselines': baselines,
                'count': len(saved),
                'insight': insight or "No unusual transactions detected in your recent spending: everything looks consistent with your normal pattern.",
            }
            self._cache_set(cache_key, result)
            return result
        except Exception as e:
            logger.error(f"get_smart_anomalies failed: {e}")
            return {
                'anomalies': [],
                'baselines': [],
                'count': 0,
                'insight': "Could not run anomaly detection right now. Please try again later.",
            }

    def set_budget(self, category: str, limit_amount: float, period: str = 'monthly',
                    alert_threshold_pct: int = 80) -> Dict:
        normalized = normalize_category(category, self.custom_categories())
        if normalized is None:
            return {'success': False, 'error': f"Unknown category '{category}'"}
        period = (period or 'monthly').strip().lower()
        if period not in VALID_PERIODS:
            return {'success': False, 'error': "Period must be 'weekly' or 'monthly'"}
        if not isinstance(limit_amount, (int, float)) or isinstance(limit_amount, bool) or not math.isfinite(limit_amount):
            return {'success': False, 'error': 'Budget limit must be a number'}
        if limit_amount <= 0:
            return {'success': False, 'error': 'Budget limit must be greater than 0'}
        if limit_amount > MAX_BUDGET_LIMIT:
            return {'success': False, 'error': 'Budget limit is too large'}
        if not 1 <= alert_threshold_pct <= 100:
            return {'success': False, 'error': 'Alert threshold must be between 1 and 100'}
        budget = self.db.upsert_budget(normalized, limit_amount, period, alert_threshold_pct)
        self.clear_cache()
        if not budget:
            return {'success': False, 'error': f"Could not save budget for {category}"}
        return {'success': True, 'budget': budget}

    def get_budgets_overview(self) -> List[Dict]:
        return self.db.get_budget_status()

    def get_period_report(self, kind: str, today: Optional[date] = None) -> Dict:
        start, end = report_window(kind, today)
        previous_start, previous_end = window_before(kind, start)
        current = self.db.get_period_report(start, end)
        previous = self.db.get_period_report(previous_start, previous_end)
        budgets = [
            row for row in self.db.get_budget_status()
            if str(row.get('period') or 'monthly').lower() == kind
        ]
        return {'kind': kind, 'current': current, 'previous': previous, 'budgets': budgets}

    def get_pending_budget_alerts(self) -> List[Dict]:
        try:
            status_rows = self.db.get_budget_status()
            if not status_rows:
                return []

            recent = self.db.get_recent_budget_alerts(since_days=45)
            already_alerted = {
                (str(r['budget_id']), str(r['period_start']), r['alert_level']) for r in recent
            }

            due = budget_monitor.evaluate_budgets(status_rows, already_alerted)
            return [
                {
                    'budget_id': str(alert['budget_id']),
                    'period_start': alert['period_start'],
                    'alert_level': alert['alert_level'],
                    'amount_spent': alert['amount_spent'],
                    'category': alert['category'],
                    'message': self.groq.budget_alert_message(alert),
                }
                for alert in due
            ]
        except Exception as e:
            logger.error(f"get_pending_budget_alerts failed: {e}")
            return []

    def acknowledge_budget_alert(self, budget_id: str, period_start: str,
                                 alert_level: str, amount_spent: float) -> bool:
        if alert_level not in (budget_monitor.ALERT_WARNING, budget_monitor.ALERT_OVER):
            return False
        return self.db.record_budget_alert(
            budget_id=budget_id,
            period_start=period_start,
            alert_level=alert_level,
            amount_spent=amount_spent,
        )

    def check_budget_alerts(self) -> List[Dict]:
        results = []
        for alert in self.get_pending_budget_alerts():
            if self.acknowledge_budget_alert(
                alert['budget_id'], alert['period_start'], alert['alert_level'], alert['amount_spent']
            ):
                results.append({
                    'category': alert['category'],
                    'alert_level': alert['alert_level'],
                    'message': alert['message'],
                })
        return results

    def generate_dynamic_chart(self, description: str, dark: bool = True, commentary: bool = True) -> Dict:
        from src import chart_generator
        return chart_generator.generate_dynamic_chart(self, description, dark=dark, commentary=commentary)

    def apply_category_command(self, text: str) -> str:
        from src.category_rules import match_recipients, resolve_category
        from src.chat_common import parse_category_command

        command = parse_category_command(text)
        if command is None:
            return 'Try: categorize Adan as food'
        frame = self.get_frame()
        if command['action'] == 'list':
            rules = self.db.get_category_rules() if hasattr(self.db, 'get_category_rules') else {}
            if not rules:
                return 'You have not fixed any categories yet. Try: categorize Adan as food'
            by_cat: Dict[str, List[str]] = {}
            for key, cat in sorted(rules.items()):
                by_cat.setdefault(cat, []).append(key.title())
            lines = [f'You have fixed {len(rules)} recipient(s):']
            for cat, names in sorted(by_cat.items()):
                shown = ', '.join(names[:8]) + (f' and {len(names) - 8} more' if len(names) > 8 else '')
                lines.append(f'- {cat.title()}: {shown}')
            lines.append('Undo one with: uncategorize <name>')
            return '\n'.join(lines)
        if frame.empty:
            return 'I have no transactions yet, so there is nothing to categorize.'
        keys = match_recipients(frame, command['target'])
        if not keys:
            return f'I could not find anyone matching "{command["target"][:40]}" in your history. Check the spelling, or try "top 5 places I spend on".'
        names = [str(frame.loc[frame['recipient_key'] == k, 'recipient'].mode().iloc[0]) for k in keys[:5]]
        shown = ', '.join(names) + (f' and {len(keys) - 5} more' if len(keys) > 5 else '')
        count = int(frame['recipient_key'].isin(keys).sum())
        if command['action'] == 'reset':
            self.db.remove_category_rules(keys)
            self.invalidate_caches()
            return f'Done. {count} transaction{"" if count == 1 else "s"} with {shown} went back to the automatic category.'
        category, is_new, problem = resolve_category(command['category'])
        if category is None:
            return problem or 'I could not understand that category.'
        self.db.set_category_rules(keys, category)
        self.invalidate_caches()
        tail = ' It is a new category of yours.' if is_new else ''
        more = '' if len(keys) == 1 else f' I matched {len(keys)} names, so say a longer name if you meant only one.'
        return (
            f'Done. {count} transaction{"" if count == 1 else "s"} with {shown} now count as {category.title()}.{tail}{more}\n'
            'Charts, budgets and answers use it from now on, including new payments to the same name.'
        )

    def invalidate_caches(self) -> None:
        self.clear_cache()
        self.groq.invalidate_cache()
        forecasting.invalidate_cache()
