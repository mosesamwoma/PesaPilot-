import re
from typing import Optional

_MARKERS = re.compile(
    r"\b(?:ngapi|nimetumia|nilitumia|natumia|nitumie|kutumia|nimespend|nilispend|nimetuma|nilituma|nimemtumia|nilimtumia|nimepokea|nilipokea|"
    r"nimepata|nilipata|nimetumiwa|nilitumiwa|nimelipa|nililipa|salio|matumizi|naweza|wiki|mwezi|mwaka|leo|jana|"
    r"iliyopita|uliopita|muhtasari|bajeti|msaada|malipo|nionyeshe|onyesha|pesa|doo|ganji|chapaa|niko\s+na|nina|kiasi|"
    r"mauzo|wateja|lengo|kumbukumbu|zaidi|linganisha)\b"
)

_WORDS = [
    (r"habari ya pesa zangu|muhtasari wa (?:pesa|matumizi)(?: yangu)?|muhtasari", 'summary'),
    (r"msaada|nisaidie", 'help'),
    (r"bajeti zangu|bajeti yangu", 'my budgets'),
    (r"(?:pesa|doo|ganji|chapaa) (?:yangu |zangu )?(?:inaenda|zinaenda|imeenda|zimeenda) wapi", 'where did my money go'),
    (r"wiki (?:hii|hiyo)|hii wiki|this wiki", 'this week'),
    (r"wiki (?:iliyopita|jana|iliyoisha|ilopita)|last wiki", 'last week'),
    (r"mwezi (?:huu|hii)|(?:huu|hii) mwezi", 'this month'),
    (r"mwezi (?:uliopita|jana|ulioisha|iliyopita|ulopita)", 'last month'),
    (r"mwaka (?:huu|hii)|(?:huu|hii) mwaka", 'this year'),
    (r"mwaka (?:jana|uliopita|ulioisha)", 'last year'),
    (r"siku (\d{1,3}) (?:zilizopita|za mwisho|zilizoisha)", r'last \1 days'),
    (r"siku hizi", 'last 30 days'),
    (r"\bjuzi\b", 'day before yesterday'),
    (r"\bleo\b", 'today'),
    (r"\bjana\b", 'yesterday'),
    (r"(?:naweza|ninaweza) (?:kutumia|kuspend|tumia|spend|kununua|kulipa|ku ?afford|afford)", 'can i spend'),
    (r"(?:nimemtumia|nilimtumia|nimetumia|nilitumia) (?!pesa|doo|ganji|chapaa|ngapi|kiasi|kwa|today|yesterday|this|last)([a-z]+(?: (?!pesa|doo|ganji|chapaa|ngapi|kiasi)[a-z]+)?) (?:(?:pesa|doo|ganji|chapaa) )?(?:ngapi|kiasi gani)", r'how much did i send to \1'),
    (r"(?:nimetuma|nilituma|natuma) (?:(?:pesa|doo|ganji|chapaa) )?(?:ngapi|kiasi gani) kwa", 'how much did i send to'),
    (r"(?:nimetumia|nilitumia|natumia|nimespend|nilispend|naspend|nimetoa|nilitoa) (?:(?:pesa|doo|ganji|chapaa) )?(?:ngapi|kiasi gani)", 'how much did i spend'),
    (r"(?:nimelipa|nililipa) (?:(?:pesa|doo|ganji|chapaa) )?(?:ngapi|kiasi gani)", 'how much did i pay'),
    (r"(?:nimepokea|nilipokea|nimepata|nilipata|nimetumiwa|nilitumiwa|nimeingiza|niliingiza) (?:(?:pesa|doo|ganji|chapaa) )?(?:ngapi|kiasi gani)", 'how much did i receive'),
    (r"(?:nimebaki(?:sha)?|nimebakiza|imebaki|zimebaki)(?: na)? (?:(?:pesa|doo|ganji|chapaa) )?(?:ngapi|kiasi gani)", 'what is my balance'),
    (r"(?:niko na|nina|nna) (?:(?:pesa|doo|ganji|chapaa) )?(?:ngapi|kiasi gani)", 'what is my balance'),
    (r"salio(?: langu)?(?: ni)?(?: (?:ngapi|kiasi gani|gani))?", 'what is my balance'),
    (r"malipo (?:makubwa(?: zaidi)?|kubwa(?: zaidi)?)", 'biggest payments'),
    (r"malipo (\d{1,2}) ya mwisho", r'my last \1 payments'),
    (r"malipo ya mwisho", 'my last payment'),
    (r"malipo ya kawaida", 'recurring payments'),
    (r"wateja (?:bora|wazuri|wakubwa)", 'best customers'),
    (r"mauzo(?: yangu)?", 'sales'),
    (r"lengo langu|lengo", 'my goal'),
    (r"nani (?:amenitumia|alinitumia)", 'who sent me'),
    (r"linganisha", 'compare'),
    (r"matumizi(?: yangu)?(?: ya)?", 'my spending'),
    (r"(?:nionyeshe|onyesha)", 'show me'),
    (r"\bada\b|makato|gharama za m-?pesa", 'fees'),
    (r"chakula|dishi|msosi", 'food'),
    (r"usafiri|nauli|\bmat\b|matatu", 'transport'),
    (r"stima|umeme", 'electricity'),
    (r"kodi(?: ya nyumba)?|\bnyumba\b", 'rent'),
    (r"hospitali|\bdawa\b|matibabu", 'health'),
    (r"karo|\bshule\b", 'school fees'),
    (r"burudani", 'entertainment'),
    (r"\bnguo\b|mavazi", 'clothes'),
    (r"\bakiba\b", 'savings'),
    (r"\bmafuta\b", 'fuel'),
    (r"\b(?:pesa|doo|ganji|chapaa)\b", 'money'),
    (r"\bkwa (?=food|transport|electricity|rent|health|school|entertainment|clothes|savings|fuel|airtime)", 'on '),
    (r"\bkwa\b", 'to'),
    (r"\bna\b", 'and'),
    (r"\bya\b|\bza\b|\bwa\b|\bni\b|\btafadhali\b|\bhii\b|\bsasa\b", ' '),
]
_COMPILED = [(re.compile(pattern), english) for pattern, english in _WORDS]


def to_english(text: str) -> Optional[str]:
    q = re.sub(r'\s+', ' ', re.sub(r"[^a-z0-9,.\s'&-]", ' ', (text or '').lower())).strip()
    if not _MARKERS.search(q):
        return None
    out = q
    for pattern, english in _COMPILED:
        out = pattern.sub(english, out)
    out = re.sub(r'\s+', ' ', out).strip()
    return out if out != q else None


_WHEN = [
    (r'today', 'leo'), (r'yesterday', 'jana'), (r'this week', 'wiki hii'), (r'last week', 'wiki iliyopita'),
    (r'this month', 'mwezi huu'), (r'in the last (\d+) days', r'siku \1 zilizopita'),
    (r'last (\d+) days', r'siku \1 zilizopita'), (r'across all time', 'kwa jumla'), (r'all time', 'muda wote'),
    (r'(\d{4}) so far', r'mwaka wa \1'),
]
_MONTHS = {
    'January': 'Januari', 'February': 'Februari', 'March': 'Machi', 'April': 'Aprili', 'May': 'Mei', 'June': 'Juni',
    'July': 'Julai', 'August': 'Agosti', 'September': 'Septemba', 'October': 'Oktoba', 'November': 'Novemba',
    'December': 'Desemba',
}
_ON = {
    'food': 'chakula', 'transport': 'usafiri', 'utilities': 'umeme, maji na mtandao', 'health': 'afya',
    'education': 'masomo', 'entertainment': 'burudani', 'housing': 'nyumba', 'savings': 'akiba', 'airtime': 'airtime',
    'shopping': 'ununuzi',
}


def _when(text: str) -> str:
    out = text.strip()
    for english, swahili in _WHEN:
        out = re.sub(rf'\b{english}\b', swahili, out)
    out = re.sub(r'\bin (' + '|'.join(_MONTHS) + r')\b', lambda m: f'mwezi wa {_MONTHS[m.group(1)]}', out)
    return out


def _count(text: str) -> str:
    return f'malipo {re.sub(r"[^0-9,]", "", text)}'


def _scope(text: Optional[str]) -> str:
    if not text:
        return ''
    on = re.fullmatch(r' on ([a-z]+)', text)
    if on:
        return f' kwa {_ON.get(on.group(1), on.group(1))}'
    named = re.fullmatch(r' matching "(.+)"', text)
    return f' kwa {named.group(1).title()}' if named else text


_LINES = [
    (re.compile(r'^You spent (KES [\d,.]+)((?: on [a-z]+)|(?: matching ".+?"))? (.+?) \(([\d,]+ transactions?)\)\.$'),
     lambda m: f'Umetumia {m[1]}{_scope(m[2])} {_when(m[3])} ({_count(m[4])}).'),
    (re.compile(r'^You received (KES [\d,.]+)((?: on [a-z]+)|(?: matching ".+?"))? (.+?) \(([\d,]+ transactions?)\)\.$'),
     lambda m: f'Umepokea {m[1]}{_scope(m[2])} {_when(m[3])} ({_count(m[4])}).'),
    (re.compile(r'^For (.+?)(?: matching "(.+?)")?: you sent (KES [\d,.]+) and received (KES [\d,.]+) across ([\d,]+ transactions?)\.$'),
     lambda m: f'{m[2].title() if m[2] else "Jumla"}, {_when(m[1])}: umetuma {m[3]} na umepokea {m[4]}.'),
    (re.compile(r'^Your M-Pesa balance is (KES [\d,.]+) as of (.+)\.$'),
     lambda m: f'Salio lako la M-Pesa ni {m[1]} (kufikia {_when(m[2])}).'),
    (re.compile(r'^Average (KES [\d,.]+) per transaction, biggest (KES [\d,.]+)\.$'),
     lambda m: f'Wastani ni {m[1]} kwa kila malipo, kubwa zaidi {m[2]}.'),
    (re.compile(r'^No\. Your balance is (KES [\d,.]+), so you are (KES [\d,.]+) short\.$'),
     lambda m: f'Hapana. Salio lako ni {m[1]}, umepungukiwa na {m[2]}.'),
    (re.compile(r'^Better not\. It would leave (KES [\d,.]+), and you have about (KES [\d,.]+) of regular payments coming up\.$'),
     lambda m: f'Afadhali usitumie. Utabaki na {m[1]}, na una malipo ya kawaida ya karibu {m[2]} yanayokuja.'),
    (re.compile(r'^You can, but it is tight\. You would have (KES [\d,.]+) to spare, about (\d+) days of your usual spending\.$'),
     lambda m: f'Unaweza, lakini ni kwa shida. Utabaki na {m[1]}, takriban siku {m[2]} za matumizi yako ya kawaida.'),
    (re.compile(r'^Yes\. You would have (KES [\d,.]+) to spare, about (\d+) days of your usual spending\.$'),
     lambda m: f'Ndiyo. Utabaki na {m[1]}, takriban siku {m[2]} za matumizi yako ya kawaida.'),
    (re.compile(r'^Yes\. You would have (KES [\d,.]+) left\.$'), lambda m: f'Ndiyo. Utabaki na {m[1]}.'),
    (re.compile(r'^Coming up: (.+), about (KES [\d,.]+) around (.+)\.$'),
     lambda m: f'Malipo yanayokuja: {m[1]}, takriban {m[2]} karibu tarehe {m[3]}.'),
    (re.compile(r'^You usually spend about (KES [\d,.]+) a day\.$'), lambda m: f'Kwa kawaida unatumia takriban {m[1]} kwa siku.'),
    (re.compile(r'^This uses your balance from (.+?)\. Open the PesaPilot- app so I can use the latest one\.$'),
     lambda m: f'Nimetumia salio la {m[1]}. Fungua app ya PesaPilot- nipate salio la sasa.'),
]


def to_swahili(answer: str) -> str:
    lines = []
    for line in answer.split('\n'):
        for pattern, build in _LINES:
            match = pattern.match(line)
            if match:
                lines.append(build(match))
                break
        else:
            if not lines:
                return answer
    return '\n'.join(lines)
