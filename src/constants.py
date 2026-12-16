SPENDING_TYPES = ('debit', 'payment', 'withdrawal', 'transfer', 'airtime')
INCOME_TYPES = ('credit',)
# Money movements that are neither spending nor income:
#   refund        - a reversed payment credited back to you
#   fuliza        - Fuliza overdraft drawn to complete a payment (borrowed money)
#   fuliza_repay  - money taken from your M-Pesa balance to clear Fuliza
#   savings_out   - money moved from M-Pesa into M-Shwari savings
#   savings_in    - money moved from M-Shwari savings back into M-Pesa
#   balance       - a balance enquiry SMS; amount holds the balance shown (a snapshot, not a payment)
NEUTRAL_TYPES = ('refund', 'fuliza', 'fuliza_repay', 'savings_out', 'savings_in', 'balance')
ALL_TYPES = SPENDING_TYPES + INCOME_TYPES + NEUTRAL_TYPES
FULIZA_TYPES = ('fuliza', 'fuliza_repay')
SAVINGS_TYPES = ('savings_out', 'savings_in')
