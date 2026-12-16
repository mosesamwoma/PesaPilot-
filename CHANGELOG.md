# Changelog

## Latest
- Fuliza borrowing and repayments are parsed, kept out of spending and income, and their fees count as a cost. New questions, a Fees page panel and AI schema rules cover them.
- Reversals credited back are a separate `refund` type instead of income.
- `transferred from` (for example M-Shwari to M-Pesa) is money in, not spending.
- Questions fixed: "who sends me the most", "which month did I spend the most", "paid vs received", per month and per week averages, KPLC and other brand names, withdrawal and airtime counts, "I want to know how much...".
- Dashboard: free vs charged by month, failed-message count in the load summary, clear message when AI is off.
- nginx.conf had a typo (`server {4`) that stopped nginx from starting. Fixed, with tighter limits on linking and magic-link endpoints.
- AI SQL prompt no longer treats every non-credit row as spending.
- Database: `transactions.type` accepts `refund`, `fuliza`, `fuliza_repay` (applied by `scripts/migrate.py`, safe to run again).
