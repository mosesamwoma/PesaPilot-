"""Monthly statement: a one-file summary of a month of M-Pesa activity as PDF, Excel or CSV.

Everything is computed from the frame the dashboard already holds. Nothing leaves the computer.
"""
from __future__ import annotations

import io
from typing import Dict, List, Tuple

import matplotlib

matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.backends.backend_pdf import PdfPages  # noqa: E402


def months_available(frame: pd.DataFrame) -> List[pd.Timestamp]:
    if frame is None or frame.empty:
        return []
    return sorted(pd.to_datetime(frame['month']).dropna().unique(), reverse=True)


def month_slice(frame: pd.DataFrame, month: pd.Timestamp) -> pd.DataFrame:
    start = pd.Timestamp(month).normalize().replace(day=1)
    end = start + pd.offsets.MonthBegin(1)
    return frame[(frame['timestamp'] >= start) & (frame['timestamp'] < end)]


def _money(value: float) -> str:
    return f'KES {value:,.2f}'


def totals(part: pd.DataFrame) -> Dict[str, float]:
    spend = part[part['is_spend']]
    income = part[part['is_income']]
    by_type = part.groupby('type')['amount'].sum() if not part.empty else pd.Series(dtype=float)
    return {
        'received': float(income['amount'].sum()),
        'spent': float(spend['amount'].sum()),
        'fees': float(part['transaction_cost'].sum()),
        'net': float(income['amount'].sum() - spend['amount'].sum()),
        'transactions': int(len(spend) + len(income)),
        'free': int((spend['transaction_cost'] <= 0).sum()),
        'charged': int((spend['transaction_cost'] > 0).sum()),
        'fuliza_borrowed': float(by_type.get('fuliza', 0.0)),
        'fuliza_repaid': float(by_type.get('fuliza_repay', 0.0)),
        'savings_in': float(by_type.get('savings_out', 0.0)),
        'savings_out': float(by_type.get('savings_in', 0.0)),
        'refunds': float(by_type.get('refund', 0.0)),
    }


def tables(frame: pd.DataFrame, month: pd.Timestamp) -> Dict[str, pd.DataFrame]:
    part = month_slice(frame, month)
    t = totals(part)
    summary = pd.DataFrame([
        ('Money received', t['received']), ('Money spent', t['spent']), ('Net (received - spent)', t['net']),
        ('Transaction fees', t['fees']), ('Free transactions', t['free']), ('Charged transactions', t['charged']),
        ('Fuliza borrowed', t['fuliza_borrowed']), ('Fuliza repaid', t['fuliza_repaid']),
        ('Moved into M-Shwari', t['savings_in']), ('Moved out of M-Shwari', t['savings_out']),
        ('Reversals credited back', t['refunds']),
    ], columns=['Item', 'Value'])
    spend = part[part['is_spend']]
    by_category = (spend.groupby('merchant_category').agg(Spent=('amount', 'sum'), Payments=('amount', 'size'))
                   .reset_index().rename(columns={'merchant_category': 'Category'})
                   .sort_values('Spent', ascending=False)) if not spend.empty else pd.DataFrame(columns=['Category', 'Spent', 'Payments'])
    top = (spend.groupby('recipient').agg(Spent=('amount', 'sum'), Payments=('amount', 'size'),
                                          Fees=('transaction_cost', 'sum'))
           .reset_index().rename(columns={'recipient': 'Recipient'})
           .sort_values('Spent', ascending=False).head(15)) if not spend.empty else pd.DataFrame(columns=['Recipient', 'Spent', 'Payments', 'Fees'])
    listing = part[['timestamp', 'type', 'recipient', 'merchant_category', 'amount', 'transaction_cost', 'balance']].copy()
    listing.columns = ['When', 'Type', 'Recipient', 'Category', 'Amount', 'Fee', 'Balance after']
    return {'Summary': summary, 'By category': by_category, 'Top recipients': top, 'Transactions': listing}


def _table_page(pdf: PdfPages, title: str, subtitle: str, blocks: List[Tuple[str, pd.DataFrame]], chart: pd.DataFrame) -> None:
    fig = plt.figure(figsize=(8.27, 11.69))
    fig.text(0.06, 0.95, title, fontsize=20, fontweight='bold')
    fig.text(0.06, 0.92, subtitle, fontsize=10, color='#555555')
    y = 0.88
    for heading, table in blocks:
        fig.text(0.06, y, heading, fontsize=12, fontweight='bold')
        y -= 0.02
        rows = max(len(table), 1)
        height = min(0.021 * (rows + 1), 0.30)
        ax = fig.add_axes([0.06, y - height, 0.88, height])
        ax.axis('off')
        if table.empty:
            ax.text(0, 0.5, 'Nothing this month.', fontsize=9, color='#777777')
        else:
            cells = [[('' if pd.isna(v) else (f'{v:,.2f}' if isinstance(v, float) else str(v))) for v in row] for row in table.values.tolist()]
            drawn = ax.table(cellText=cells, colLabels=list(table.columns), bbox=[0, 0, 1, 1], cellLoc='left')
            drawn.auto_set_font_size(False)
            drawn.set_fontsize(8)
        y -= height + 0.03
    if chart is not None and not chart.empty and y > 0.22:
        ax = fig.add_axes([0.1, 0.07, 0.8, min(0.2, y - 0.12)])
        ax.bar(chart['day'], chart['spent'], color='#1f7a5a')
        ax.set_title('Spending by day', fontsize=10)
        ax.tick_params(labelsize=7)
        ax.set_ylabel('KES', fontsize=8)
    pdf.savefig(fig)
    plt.close(fig)


def build_pdf(frame: pd.DataFrame, month: pd.Timestamp) -> bytes:
    data = tables(frame, month)
    part = month_slice(frame, month)
    spend = part[part['is_spend']]
    chart = (spend.groupby(spend['timestamp'].dt.day)['amount'].sum().reset_index()
             .rename(columns={'timestamp': 'day', 'amount': 'spent'})) if not spend.empty else pd.DataFrame()
    summary = data['Summary'].copy()
    summary['Value'] = [_money(v) if i not in (4, 5) else f'{int(v):,}' for i, v in enumerate(summary['Value'])]
    label = pd.Timestamp(month).strftime('%B %Y')
    buffer = io.BytesIO()
    with PdfPages(buffer) as pdf:
        _table_page(pdf, f'M-Pesa statement, {label}', 'Prepared on your own computer by PesaPilot-. Not an official Safaricom statement.',
                    [('Summary', summary), ('Spending by category', data['By category'].head(10)),
                     ('Top recipients', data['Top recipients'].head(10))], chart)
    return buffer.getvalue()


def build_excel(frame: pd.DataFrame, month: pd.Timestamp) -> bytes:
    data = tables(frame, month)
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine='openpyxl') as writer:
        for name, table in data.items():
            out = table.copy()
            if name == 'Transactions' and 'When' in out.columns:
                out['When'] = pd.to_datetime(out['When']).dt.strftime('%Y-%m-%d %H:%M')
            # Same rule as build_csv: openpyxl turns text starting with = into a live formula.
            for column in out.columns:
                out[column] = out[column].map(lambda v: "'" + v if isinstance(v, str) and v[:1] in ('=', '+', '-', '@') else v)
            out.to_excel(writer, sheet_name=name, index=False)
    return buffer.getvalue()


def excel_available() -> bool:
    try:
        import openpyxl  # noqa: F401
        return True
    except ImportError:
        return False


def build_csv(frame: pd.DataFrame, month: pd.Timestamp) -> bytes:
    listing = tables(frame, month)['Transactions'].copy()
    listing['When'] = pd.to_datetime(listing['When']).dt.strftime('%Y-%m-%d %H:%M')
    # Neutralise spreadsheet formulas in text columns so a hostile recipient name cannot run in Excel.
    for column in ('Recipient', 'Category', 'Type'):
        listing[column] = listing[column].astype(str).map(lambda v: "'" + v if v[:1] in ('=', '+', '-', '@') else v)
    return listing.to_csv(index=False).encode('utf-8')
