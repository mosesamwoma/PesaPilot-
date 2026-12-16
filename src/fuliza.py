"""Fuliza (M-Pesa overdraft) and refund bookkeeping.

Fuliza rows are stored as two neutral transaction types so they never inflate spending or income:
  fuliza        amount = money borrowed, fee = the access fee / interest in the borrow SMS
  fuliza_repay  amount = money taken from your wallet to clear it

Everything here is computed from the messages on the phone, so the figures are estimates if you
borrowed before the oldest message in your export.
"""
from __future__ import annotations

from typing import Dict, Optional

import pandas as pd


def _kes(value: float) -> str:
    return f'KES {value:,.0f}' if abs(value - round(value)) < 0.005 else f'KES {value:,.2f}'


def _empty() -> Dict:
    return {
        'borrows': 0, 'repayments': 0, 'borrowed': 0.0, 'access_fees': 0.0, 'repaid': 0.0,
        'extra_fees': 0.0, 'total_cost': 0.0, 'outstanding': 0.0, 'first': None, 'last_borrow': None,
        'last_repay': None, 'biggest': 0.0, 'cleared': True,
    }


def summarize(frame: pd.DataFrame) -> Dict:
    """Totals for the Fuliza rows in ``frame``. Safe on empty frames."""
    out = _empty()
    if frame is None or frame.empty or 'type' not in frame.columns:
        return out
    borrow = frame[frame['type'] == 'fuliza']
    repay = frame[frame['type'] == 'fuliza_repay']
    if borrow.empty and repay.empty:
        return out
    out['borrows'] = int(len(borrow))
    out['repayments'] = int(len(repay))
    out['borrowed'] = round(float(borrow['amount'].sum()), 2)
    out['access_fees'] = round(float(borrow['transaction_cost'].sum()), 2)
    out['repaid'] = round(float(repay['amount'].sum()), 2)
    owed = out['borrowed'] + out['access_fees']
    # Daily maintenance fees are not in the borrow SMS; they show up as repayments larger than what
    # was borrowed plus the access fee.
    # Only repayments from the first visible borrow onwards can be matched against what was borrowed.
    # A repayment of Fuliza taken before your oldest message says nothing about fees.
    if borrow.empty:
        matched_repaid = 0.0
    else:
        matched_repaid = float(repay[repay['timestamp'] >= borrow['timestamp'].min()]['amount'].sum())
    out['extra_fees'] = round(max(0.0, matched_repaid - owed), 2)
    out['total_cost'] = round(out['access_fees'] + out['extra_fees'], 2)
    # "Fully pay" repayments reset the balance to exactly zero, so only count what happened after the
    # last one. That keeps the figure right even if you borrowed before your oldest message.
    cleared_rows = repay[repay['recipient'].astype(str).str.contains('cleared', case=False, na=False)]
    cutoff = pd.Timestamp(cleared_rows['timestamp'].max()) if not cleared_rows.empty else None
    if cutoff is not None:
        borrow_after = borrow[borrow['timestamp'] > cutoff]
        repay_after = repay[repay['timestamp'] > cutoff]
    else:
        borrow_after, repay_after = borrow, repay
    owing = float(borrow_after['amount'].sum() + borrow_after['transaction_cost'].sum()) - float(repay_after['amount'].sum())
    out['outstanding'] = round(max(0.0, owing), 2)
    out['cleared'] = out['outstanding'] < 0.5
    out['biggest'] = float(borrow['amount'].max()) if not borrow.empty else 0.0
    both = pd.concat([borrow, repay])
    out['first'] = pd.Timestamp(both['timestamp'].min())
    if not borrow.empty:
        out['last_borrow'] = pd.Timestamp(borrow['timestamp'].max())
    if not repay.empty:
        out['last_repay'] = pd.Timestamp(repay['timestamp'].max())
    return out


def _day(ts) -> str:
    return pd.Timestamp(ts).strftime('%d %b %Y')


def describe(frame: pd.DataFrame, label: str = 'all time', full: Optional[pd.DataFrame] = None) -> str:
    s = summarize(frame)
    if full is not None:
        # What you owe now depends on everything that happened, not just the period asked about.
        s['outstanding'] = summarize(full)['outstanding']
        s['cleared'] = s['outstanding'] < 0.5
    if s['borrows'] == 0 and s['repayments'] == 0:
        return ('I found no Fuliza activity in your messages. Fuliza SMS appear only when M-Pesa tops up a '
                'payment from your overdraft limit, so if you have not used it that is a good sign.')
    times = 'once' if s['borrows'] == 1 else f"{s['borrows']} times"
    lines = [f"**Fuliza ({label})**", '']
    lines.append(f"You used Fuliza {times} and borrowed {_kes(s['borrowed'])} in total"
                 + (f" (biggest {_kes(s['biggest'])})." if s['borrows'] > 1 else '.'))
    lines.append(f"Access fees on those loans: {_kes(s['access_fees'])}. You repaid {_kes(s['repaid'])}.")
    if s['extra_fees'] > 0:
        lines.append(f"You repaid {_kes(s['extra_fees'])} more than you borrowed plus the access fee, which is "
                     'most likely Fuliza daily maintenance fees.')
    lines.append(f"Estimated total cost of Fuliza: {_kes(s['total_cost'])}.")
    if s['cleared']:
        lines.append('Estimated amount still owed: nothing. Your Fuliza is cleared.')
    else:
        lines.append(f"Estimated amount still owed: {_kes(s['outstanding'])}. Money you receive is used "
                     'to clear it automatically, and the daily fee keeps running until then.')
    if s['last_borrow'] is not None:
        lines.append(f"Last borrowed on {_day(s['last_borrow'])}.")
    lines.append('')
    lines.append('These figures come from the messages on your phone, so they are an estimate. '
                 'Dial *234# for the exact amount you owe.')
    return '\n'.join(lines)


def refunds_summary(frame: pd.DataFrame) -> Dict:
    if frame is None or frame.empty or 'type' not in frame.columns:
        return {'count': 0, 'total': 0.0, 'last': None}
    refunds = frame[frame['type'] == 'refund']
    if refunds.empty:
        return {'count': 0, 'total': 0.0, 'last': None}
    return {'count': int(len(refunds)), 'total': round(float(refunds['amount'].sum()), 2),
            'last': pd.Timestamp(refunds['timestamp'].max())}


def describe_refunds(frame: pd.DataFrame, label: str = 'all time') -> str:
    r = refunds_summary(frame)
    if r['count'] == 0:
        return f'I found no reversed payments credited back to you ({label}).'
    times = '1 reversed payment was' if r['count'] == 1 else f"{r['count']} reversed payments were"
    return (f"{times} credited back to you ({label}), {_kes(r['total'])} in all, most recently on "
            f"{_day(r['last'])}. Refunds are kept out of your income and spending totals.")
