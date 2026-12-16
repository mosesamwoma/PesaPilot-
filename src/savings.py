"""M-Shwari savings movements.

Money moved into M-Shwari (savings_out) or back out of it (savings_in) is neither spending nor income,
so it never changes your spending or income totals. It is reported on its own here.
"""
from __future__ import annotations

from typing import Dict

import pandas as pd


def _kes(value: float) -> str:
    return f'KES {value:,.0f}' if abs(value - round(value)) < 0.005 else f'KES {value:,.2f}'


def summarize(frame: pd.DataFrame) -> Dict:
    empty = {'moved_in': 0.0, 'moved_out': 0.0, 'net_saved': 0.0, 'deposits': 0, 'withdrawals': 0, 'last': None}
    if frame is None or frame.empty or 'type' not in frame.columns:
        return empty
    deposits = frame[frame['type'] == 'savings_out']
    withdrawals = frame[frame['type'] == 'savings_in']
    if deposits.empty and withdrawals.empty:
        return empty
    both = pd.concat([deposits, withdrawals])
    return {
        'moved_in': round(float(deposits['amount'].sum()), 2),
        'moved_out': round(float(withdrawals['amount'].sum()), 2),
        'net_saved': round(float(deposits['amount'].sum() - withdrawals['amount'].sum()), 2),
        'deposits': int(len(deposits)), 'withdrawals': int(len(withdrawals)),
        'last': pd.Timestamp(both['timestamp'].max()),
    }


def describe(frame: pd.DataFrame, label: str = 'all time') -> str:
    s = summarize(frame)
    if s['deposits'] == 0 and s['withdrawals'] == 0:
        return (f'I found no M-Shwari transfers ({label}). Transfers into and out of M-Shwari are kept out of '
                'your spending and income, so they would show here.')
    lines = [f'**M-Shwari savings ({label})**', '']
    lines.append(f"You moved {_kes(s['moved_in'])} into M-Shwari ({s['deposits']} transfer{'s' if s['deposits'] != 1 else ''}) "
                 f"and took {_kes(s['moved_out'])} back out ({s['withdrawals']}).")
    verb = 'saved' if s['net_saved'] >= 0 else 'drew down'
    lines.append(f"Net, you {verb} {_kes(abs(s['net_saved']))}.")
    lines.append(f"Last transfer: {pd.Timestamp(s['last']).strftime('%d %b %Y')}.")
    lines.append('')
    lines.append('These transfers are not counted as spending or income.')
    return '\n'.join(lines)
