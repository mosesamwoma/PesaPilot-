SPENDING_TYPES = ('debit', 'payment', 'withdrawal', 'transfer', 'airtime')
INCOME_TYPES = ('credit',)
# Money movements that are neither spending nor income:
#   refund        - a reversed payment credited back to you
#   fuliza        - Fuliza overdraft drawn to complete a payment (borrowed money)
#   fuliza_repay  - money taken from your M-Pesa balance to clear Fuliza
NEUTRAL_TYPES = ('refund', 'fuliza', 'fuliza_repay')
ALL_TYPES = SPENDING_TYPES + INCOME_TYPES + NEUTRAL_TYPES
FULIZA_TYPES = ('fuliza', 'fuliza_repay')
