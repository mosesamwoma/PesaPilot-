import re
import logging
from datetime import datetime, timedelta
from typing import Optional

import hashlib

from src.timeutil import from_epoch_ms, now_nairobi

logger = logging.getLogger(__name__)


class MpesaParser:
    MERCHANT_CATEGORIES = {
        'food': ['java', 'kfc', 'naivas', 'quickmart', 'carrefour', 'food', 'foods', 'restaurant', 'cafe', 'cafeteria',
                 'canteen', 'pizza', 'burger', 'chicken', 'bakery', 'bakers', 'grocery', 'groceries', 'butchery',
                 'butcher', 'eatery', 'hotel', 'kibanda', 'juice', 'coffee', 'snacks', 'kiosk', 'nyama', 'choma',
                 'chips', 'mama mboga', 'mboga', 'mandazi', 'foodcourt', 'dairy', 'milk', 'vegetables', 'fruits',
                 'cereals', 'fish'],
        'transport': ['uber', 'bolt', 'little', 'taxi', 'matatu', 'bus', 'fuel', 'petrol', 'petroleum', 'shell',
                      'total', 'kenol', 'rubis', 'oilibya', 'sgr', 'coach', 'railway', 'railways', 'cab', 'cabs',
                      'swvl', 'tuktuk', 'boda', 'bodaboda', 'parking', 'ntsa'],
        'utilities': ['kplc', 'kenya power', 'water', 'safaricom', 'airtel', 'telkom', 'internet', 'dstv', 'gotv',
                      'zuku', 'wifi', 'wireless', 'networks', 'airtime', 'bundles', 'tunukiwa', 'startimes',
                      'faiba', 'prepaid', 'token'],
        'banking': ['equity', 'kcb', 'cooperative', 'absa', 'ncba', 'dtb', 'stanbic', 'bank', 'atm', 'loan',
                    'mshwari', 'm-shwari', 'im bank'],
        'shopping': ['jumia', 'kilimall', 'supermarket', 'mall', 'shop', 'store', 'market', 'wholesale',
                     'retail', 'boutique', 'hardware', 'electronics', 'agrovet', 'fashion', 'shoes', 'stationery'],
        'health': ['pharmacy', 'hospital', 'clinic', 'chemist', 'doctor', 'medical', 'health', 'dental', 'dentist',
                   'optical', 'laboratory', 'nhif', 'sha', 'dispensary', 'nursing', 'diagnostic', 'diagnostics'],
        'grooming': ['salon', 'barber', 'barbershop', 'kinyozi', 'spa', 'beauty', 'nails', 'cosmetics'],
        'housing': ['rent', 'landlord', 'apartments', 'estate', 'caretaker', 'property'],
        'education': ['school', 'university', 'college', 'fees', 'unilink', 'smep', 'student', 'students',
                      'academy', 'helb', 'knec', 'polytechnic', 'nursery', 'kindergarten'],
        'entertainment': ['cinema', 'netflix', 'spotify', 'showmax', 'game', 'bar', 'club', 'efootball',
                          'playstation', 'steam', 'betika', 'sportpesa', 'odibets', 'mozzart', 'betway',
                          '1xbet', 'playstore', 'sportybet', 'lotto', 'shisha'],
        'savings': ['sacco', 'chama', 'savings', 'investment', 'shares', 'mmf', 'ziidi'],
        'business': ['till', 'lipa na mpesa', 'paybill', 'buy goods', 'pochi la biashara', 'pochi'],
    }

    CATEGORIES = tuple(MERCHANT_CATEGORIES) + ('merchants', 'personal', 'fuliza', 'refunds', 'other')

    _SUBSTRING_KEYWORDS = frozenset({
        'betika', 'sportpesa', 'odibets', 'mozzart', 'betway', 'playstore',
        'java', 'kfc', 'naivas', 'quickmart', 'carrefour', 'kplc', 'safaricom', 'airtel', 'telkom', 'wifi',
        'jumia', 'kilimall', 'pharmacy', 'hospital', 'netflix', 'spotify', 'showmax', 'efootball', 'sacco',
        'equity', 'mshwari', 'supermarket', 'wholesale', 'butchery', 'dstv', 'gotv', 'zuku',
        'playstation',
    })

    _RECIPIENT_TRIGGERS = [
        r'paid to\s+',
        r'sent to\s+',
        r'pay to\s+',
        r'received\s+Ksh\s?[\d,.]+\s+from\s+',
        r'Give\s+Ksh\s?[\d,.]+\s+cash\s+to\s+',
        r'Withdraw\s+Ksh\s?[\d,.]+\s+from\s+',
        r'\bfrom\s+',
        r'\bto\s+',
        r'\bfor\s+',
    ]
    _NAME_BOUNDARY_RE = re.compile(
        r'([A-Za-z][A-Za-z0-9\s\.\-\'\u2019\\&\(\)_]{0,88}?)'
        r'(?=\s+(?:on\b|for\b|New\s+M-?PESA\b)|\s+[\d\*]{3,}|[.,]\s|[.,]$|$)',
        re.IGNORECASE,
    )
    _AGENT_PREFIX_RE = re.compile(r'^[\d]+\s*-\s*')
    _PHONE_RE = re.compile(r'(?<![\d*])((?:\+?254|0)[17]\d{2}(?:\d{6}|\*{3}\d{3}))(?!\d)')
    _BODY_DATE_RE = re.compile(
        r'(\d{1,2})/(\d{1,2})/(\d{2,4})\s+at\s+(\d{1,2}):(\d{2})\s*([AP]M)', re.IGNORECASE,
    )
    _ACCOUNT_RE = re.compile(r'for account\s+(.+?)\s+on\s+\d{1,2}/\d{1,2}/\d{2,4}', re.IGNORECASE)
    _NON_TRANSACTION_RE = re.compile(
        r'account balance was|'
        r'you have cancelled the transaction|'
        r'transaction failed|'
        r'cannot complete|'
        r'do not have enough money|'
        r'do not have sufficient funds|'
        r'insufficient funds|'
        r'request (?:has\s+)?(?:been\s+)?cancelled|'
        r'invalid input|'
        r'unable to process|'
        r'has not joined the service|'
        r'declined reversal|'
        r'wrong pin|'
        r'\bfailed\b|'
        r'cannot receive airtime|'
        r'sim card has been activated',
        re.IGNORECASE | re.MULTILINE,
    )
    _TX_HEADER_RE = re.compile(r'^\W*(?:(?i:congratulations)\W+)?([A-Z0-9]{10})\s+(?i:confirmed)\b')
    _REVERSAL_RE = re.compile(r'reversal of transaction|has been reversed|successfully reversed', re.IGNORECASE)

    _AMT = r'(?:Ksh|KES)\.?\s?(\d[\d,]*(?:\.\d+)?)'
    _FULIZA_BORROW_RE = re.compile(r'fuliza\s+m-?pesa\s+amount\s+is\s+' + _AMT, re.IGNORECASE)
    _FULIZA_FEE_RE = re.compile(
        r'(?:interest|access\s+fee|fee|charges?)\s+charged\s+' + _AMT, re.IGNORECASE,
    )
    _FULIZA_OUTSTANDING_RE = re.compile(
        r'outstanding\s+(?:fuliza\s+m-?pesa\s+)?amount\s+is\s+' + _AMT, re.IGNORECASE,
    )
    _FULIZA_REPAY_RE = re.compile(
        _AMT + r'\s+from\s+your\s+m-?pesa\s+has\s+been\s+used\s+to\s+(?:fully|partially)\s+pay\s+'
        r'your\s+outstanding\s+fuliza', re.IGNORECASE,
    )

    _BALANCE_CHECK_RE = re.compile(
        r'account\s+balance\s+was\s*:?\s*m-?pesa\s+account\s*:?\s*' + _AMT, re.IGNORECASE,
    )
    _COST_RE = re.compile(r'transaction\s+cost\s*,?\s*' + _AMT, re.IGNORECASE)
    _WALLET_BALANCE_RE = re.compile(r'm-?pesa\s+(?:account\s+)?balance\s+is\s+' + _AMT, re.IGNORECASE)
    # Safaricom's documented M-Shwari messages:
    #   "Confirmed. Ksh.1,000 transferred to M-Shwari account on 12/3/26 at 10:00 AM. M-PESA Balance is ..."
    #   "Confirmed. You have transferred Ksh. 1,000 from your M-Shwari account on ..."
    _SAVINGS_OUT_RE = re.compile(_AMT + r'\s+transferred\s+to\s+m-?shwari', re.IGNORECASE)
    _SAVINGS_IN_RE = re.compile(
        r'you\s+have\s+transferred\s+' + _AMT + r'\s+from\s+your\s+m-?shwari', re.IGNORECASE,
    )

    _MPESA_SENDERS = frozenset({'mpesa', 'mpesajumbe'})

    @classmethod
    def is_mpesa_sender(cls, address) -> bool:
        return re.sub(r'[^a-z]', '', str(address or '').lower()) in cls._MPESA_SENDERS

    _JUMBE_RE = re.compile(r'\bJumbeID\b|\bYou sent\s*:', re.IGNORECASE)
    _JUMBE_RECIPIENT_RE = re.compile(
        r'(?:Paid to|Sent to|Received from|From)\s*:\s*(.+?)\s*(?:\r?\n|$)', re.IGNORECASE,
    )
    _ISO_BODY_DATE_RE = re.compile(
        r'(\d{4})-(\d{2})-(\d{2})\s+at\s+(\d{1,2}):(\d{2})(?::(\d{2}))?', re.IGNORECASE,
    )

    def _is_mpesa(self, body: str) -> bool:
        return bool(re.search(r'M-PESA|MPESA|Ksh|KSh', body or '', re.IGNORECASE))

    def _is_non_transaction(self, body: str) -> bool:
        return bool(self._NON_TRANSACTION_RE.search(body))

    @staticmethod
    def _money(text: Optional[str]) -> Optional[float]:
        try:
            return float(str(text).replace(',', ''))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def fuliza_borrow_id(parent_code: str) -> str:
        # A Fuliza borrow SMS carries the SAME code as the payment it topped up, so it
        # gets its own deterministic id (still 10 characters of A-Z0-9, safe to re-import).
        return 'FZ' + hashlib.sha1(parent_code.encode('ascii', 'ignore')).hexdigest()[:8].upper()

    def _build_balance_or_savings_record(self, body: str) -> Optional[dict]:
        code = self._extract_transaction_id(body)
        if code is None:
            return None
        check = self._BALANCE_CHECK_RE.search(body)
        if check:
            shown = self._money(check.group(1))
            if shown is None or shown < 0:
                return None
            cost = self._COST_RE.search(body)
            return {
                'transaction_id': code, 'amount': shown if shown > 0 else 0.01, 'balance': shown,
                'transaction_cost': (self._money(cost.group(1)) or 0.0) if cost else 0.0,
                'type': 'balance', 'recipient': 'Balance check', 'merchant_category': 'other',
                'phone': None, 'body': body,
            }
        for pattern, kind in ((self._SAVINGS_OUT_RE, 'savings_out'), (self._SAVINGS_IN_RE, 'savings_in')):
            match = pattern.search(body)
            if not match:
                continue
            amount = self._money(match.group(1))
            if not amount or amount <= 0:
                return None
            wallet = self._WALLET_BALANCE_RE.search(body)
            return {
                'transaction_id': code, 'amount': amount,
                'balance': self._money(wallet.group(1)) if wallet else None,
                'transaction_cost': 0.0, 'type': kind, 'recipient': 'M-Shwari',
                'merchant_category': 'savings', 'phone': None, 'body': body,
            }
        return None

    def _build_fuliza_record(self, body: str) -> Optional[dict]:
        code = self._extract_transaction_id(body)
        if code is None:
            return None
        repay = self._FULIZA_REPAY_RE.search(body)
        if repay:
            amount = self._money(repay.group(1))
            if not amount or amount <= 0:
                return None
            wallet = self._WALLET_BALANCE_RE.search(body)
            cleared = bool(re.search(r'\bfully\s+pay', body, re.IGNORECASE))
            return {
                'transaction_id': code, 'amount': amount,
                'balance': self._money(wallet.group(1)) if wallet else self._extract_balance(body),
                'transaction_cost': 0.0, 'type': 'fuliza_repay',
                'recipient': 'Fuliza M-Pesa (cleared)' if cleared else 'Fuliza M-Pesa',
                'merchant_category': 'fuliza', 'phone': None, 'body': body,
            }
        borrow = self._FULIZA_BORROW_RE.search(body)
        if borrow:
            amount = self._money(borrow.group(1))
            if not amount or amount <= 0:
                return None
            fee = self._FULIZA_FEE_RE.search(body)
            return {
                'transaction_id': self.fuliza_borrow_id(code), 'amount': amount, 'balance': None,
                'transaction_cost': (self._money(fee.group(1)) or 0.0) if fee else 0.0,
                'type': 'fuliza', 'recipient': 'Fuliza M-Pesa', 'merchant_category': 'fuliza',
                'phone': None, 'body': body,
            }
        return None

    def _build_record(self, body: str) -> Optional[dict]:
        special = self._build_balance_or_savings_record(body)
        if special is not None:
            return special
        fuliza = self._build_fuliza_record(body)
        if fuliza is not None:
            return fuliza
        if self._is_non_transaction(body):
            return None

        amount = self._extract_amount(body)
        if amount is None:
            return None

        tx_id = self._extract_transaction_id(body)
        tx_type = self._determine_type(body)
        recipient = self._extract_recipient(body, tx_type)
        phone = self._extract_phone(body)
        category = self._categorize(body, recipient, tx_type=tx_type, phone=phone)

        return {
            'transaction_id': tx_id,
            'amount': amount,
            'balance': self._extract_balance(body),
            'transaction_cost': self._extract_transaction_cost(body),
            'type': tx_type,
            'recipient': recipient,
            'merchant_category': category,
            'phone': phone,
            'body': body,
        }

    def parse_message(self, body: str, received_ms: Optional[int] = None) -> Optional[dict]:
        try:
            body = (body or '').strip()
            record = self._build_record(body)
            if record is None or record['transaction_id'] is None:
                return None
            now = now_nairobi()
            in_body = self._body_datetime(body)
            received = from_epoch_ms(received_ms) if received_ms else None
            if received is not None:
                timestamp = in_body if (in_body is not None and abs(received - in_body) > timedelta(minutes=10)) else received
            else:
                timestamp = in_body or now
            if timestamp > now + timedelta(days=1):
                timestamp = now
            record.update({
                'timestamp': timestamp.isoformat(),
                'readable_date': timestamp.strftime('%d/%m/%Y %H:%M:%S'),
                'raw_date': str(int(timestamp.timestamp() * 1000)),
            })
            return record
        except Exception as e:
            logger.debug("Parse error (%s)", type(e).__name__)
            return None

    def _extract_amount(self, body: str) -> Optional[float]:
        values = []
        for m in re.finditer(r'(?<![A-Za-z0-9])(?:Ksh|KES)\.?\s?(\d[\d,]*(?:\.\d+)?)', body, re.IGNORECASE):
            prefix = body[max(0, m.start() - 80):m.start()].lower()
            if re.search(
                r'(?:balance(?:\s+is)?|transaction\s+(?:cost|fee)|amount you can transact|'
                r'fuliza m-?pesa amount|outstanding fuliza)\W*$',
                prefix,
            ):
                continue
            try:
                values.append(float(m.group(1).replace(',', '')))
            except ValueError:
                continue
        if not values:
            return None
        if values[0] > 0:
            return values[0]
        for v in values[1:]:
            if v > 0:
                return v
        return values[0]

    def _extract_transaction_cost(self, body: str) -> float:
        m = re.search(r'transaction\s*(?:cost|fee),?\s*(?:Ksh|KES)\.?\s?(\d[\d,]*(?:\.\d+)?)', body, re.IGNORECASE)
        if not m:
            return 0.0
        try:
            return float(m.group(1).replace(',', ''))
        except ValueError:
            return 0.0

    def _extract_balance(self, body: str) -> Optional[float]:
        patterns = [
            r'balance\s+is\s+(?:Ksh|KES)\.?\s?(\d[\d,]*(?:\.\d+)?)',
            r'balance[:\s]+(?:Ksh|KES)\.?\s?(\d[\d,]*(?:\.\d+)?)',
        ]
        for p in patterns:
            m = re.search(p, body, re.IGNORECASE)
            if m:
                try:
                    return float(m.group(1).replace(',', ''))
                except ValueError:
                    continue
        return None

    def _determine_type(self, body: str) -> str:
        lower = body.lower()
        if self._JUMBE_RE.search(body):
            return 'credit' if re.search(r'you received\s*:', lower) else 'payment'
        if self._REVERSAL_RE.search(body):
            return 'refund' if re.search(r'credited to your m-?pesa', lower) else 'debit'
        if re.search(r'give\s+ksh\s?[\d,.]+\s*cash\s+to', lower):
            return 'credit'
        if re.search(r'withdrawn from\b.{0,60}?\bto your m-?pesa', lower):
            return 'credit'
        if re.search(r'transferred\s+from\b', lower):
            return 'credit'
        if re.search(r'withdraw\s+ksh|ksh\s?[\d,.]+\s+withdrawn|you have withdrawn|you withdrew|cash out', lower):
            return 'withdrawal'
        if (re.search(r'you have received|received ksh|received from|money in|money received|'
                      r'deposited to your m-?pesa', lower)
                or 'is credited to your m-pesa' in lower):
            return 'credit'
        if re.search(r'you bought ksh\s?[\d,.]+ of airtime', lower):
            return 'airtime'
        if re.search(r'paid to|pay bill|paybill|buy goods|sent to|lipa na mpesa', lower):
            return 'payment'
        if re.search(r'airtime|data bundle|bundle', lower):
            return 'airtime'
        if re.search(r'transferred|sent ksh|transfer', lower):
            return 'transfer'
        return 'debit'

    def _extract_recipient(self, body: str, tx_type: Optional[str] = None) -> str:
        lower = body.lower()
        if self._REVERSAL_RE.search(body):
            return 'M-Pesa Reversal'
        if tx_type == 'airtime' and re.search(r'you bought', lower):
            return 'Airtime'

        if self._JUMBE_RE.search(body):
            jumbe = self._JUMBE_RECIPIENT_RE.search(body)
            if jumbe:
                name = re.sub(r'\s+', ' ', jumbe.group(1)).strip(' .-')
                if len(name) >= 2 and re.search(r'[A-Za-z]', name):
                    return name.title()

        for trigger in self._RECIPIENT_TRIGGERS:
            m = re.search(trigger, body, re.IGNORECASE)
            if not m:
                continue
            tail = body[m.end():]
            tail = self._AGENT_PREFIX_RE.sub('', tail)
            name_match = self._NAME_BOUNDARY_RE.match(tail)
            if not name_match:
                continue
            name = name_match.group(1).replace('\\', '')
            name = re.sub(r'\s+', ' ', name).strip(' .-')
            if len(name) >= 2 and re.search(r'[A-Za-z]', name):
                if name.lower() == 'm-pesa card':
                    account = self._ACCOUNT_RE.search(body)
                    merchant = re.sub(r'\s+', ' ', re.sub(r'\bg\.co/\S+', '', account.group(1))).strip(' .-') if account else ''
                    if merchant:
                        return merchant.title()
                return name.title()
        return 'Unknown'

    def _extract_phone(self, body: str) -> Optional[str]:
        m = self._PHONE_RE.search(body)
        return m.group(1) if m else None

    def _extract_transaction_id(self, body: str) -> Optional[str]:
        m = self._TX_HEADER_RE.match(body or '')
        return m.group(1) if m else None

    def _keyword_matches(self, text: str, keyword: str) -> bool:
        if keyword in self._SUBSTRING_KEYWORDS:
            return keyword in text
        return re.search(rf'(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])', text) is not None

    def _categorize(self, body: str, recipient: str, tx_type: Optional[str] = None,
                    phone: Optional[str] = None) -> str:
        body_lower = (body or '').lower()
        if tx_type == 'withdrawal' or re.search(r'give\s+ksh\s?[\d,.]+\s*cash\s+to', body_lower):
            return 'banking'
        if tx_type == 'refund':
            return 'refunds'
        if self._REVERSAL_RE.search(body or ''):
            return 'other'

        account_match = self._ACCOUNT_RE.search(body or '')
        account = account_match.group(1) if account_match else ''
        text = f"{recipient or ''} {account}".lower()

        if tx_type == 'credit':
            if 'airtel money' in text or phone:
                return 'personal'
            for category in ('banking', 'savings', 'education'):
                if any(self._keyword_matches(text, k) for k in self.MERCHANT_CATEGORIES[category]):
                    return category
            return 'other'

        for category, keywords in self.MERCHANT_CATEGORIES.items():
            if any(self._keyword_matches(text, k) for k in keywords):
                return category
        if tx_type == 'airtime':
            return 'utilities'
        if phone and not account_match and tx_type in ('payment', 'transfer'):
            return 'personal'
        if tx_type == 'payment':
            return 'merchants'
        return 'other'

    def _body_datetime(self, body: str) -> Optional[datetime]:
        m = self._BODY_DATE_RE.search(body or '')
        if not m:
            return self._iso_body_datetime(body)
        day, month, year, hour, minute, meridiem = m.groups()
        year_i = int(year)
        if year_i < 100:
            year_i += 2000
        hour_i = int(hour) % 12 + (12 if meridiem.upper() == 'PM' else 0)
        try:
            return datetime(year_i, int(month), int(day), hour_i, int(minute))
        except ValueError:
            return None

    def _iso_body_datetime(self, body: str) -> Optional[datetime]:
        m = self._ISO_BODY_DATE_RE.search(body or '')
        if not m:
            return None
        year, month, day, hour, minute, second = m.groups()
        try:
            return datetime(int(year), int(month), int(day), int(hour), int(minute), int(second or 0))
        except ValueError:
            return None
