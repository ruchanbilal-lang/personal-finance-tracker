"""0-cost deterministic Turkish natural-language finance assistant parser.

Understands casual Turkish voice transcripts and typed commands such as:
  - "Bugün markette 100 TL harcadım"
  - "Bugün 10000 bin şu işten kazandım"
  - "Dün Ziraat kartımdan 250 lira benzin aldım"
  - "Markete 450 TL, kahveye 120 TL verdim"
  - "İki yüz elli lira eczane ödedim"
  - "Ziraat'ten Nakit'e 500 TL aktardım"
  - "Bu ay ne kadar harcadım?" / "Bakiyem ne kadar?"

Zero external paid APIs, < 3 ms latency, 100% deterministic and testable.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Sequence, Tuple


# ---------------------------------------------------------------------------
# Turkish string normalization
# ---------------------------------------------------------------------------
_TR_LOWER_TABLE = str.maketrans({
    'İ': 'i',
    'I': 'ı',
    'Ş': 'ş',
    'Ğ': 'ğ',
    'Ü': 'ü',
    'Ö': 'ö',
    'Ç': 'ç',
})

_TR_ASCII_TABLE = str.maketrans({
    'ı': 'i',
    'ş': 's',
    'ğ': 'g',
    'ü': 'u',
    'ö': 'o',
    'ç': 'c',
    'â': 'a',
    'î': 'i',
    'û': 'u',
})


def tr_lower(text: str) -> str:
    """Locale-safe Turkish lowercase (İ -> i, I -> ı)."""
    return (text or '').translate(_TR_LOWER_TABLE).lower()


def tr_fold(text: str) -> str:
    """Turkish lowercase folded to ASCII for tolerant fuzzy matching."""
    return tr_lower(text).translate(_TR_ASCII_TABLE)


def tr_today() -> date:
    """Current date in Turkey timezone (UTC+3)."""
    return (datetime.now(timezone.utc) + timedelta(hours=3)).date()


def format_tl(value: float | Decimal) -> str:
    """Format a number in Turkish Lira style: 10.250,50 ₺."""
    try:
        dec = Decimal(str(value)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except Exception:
        dec = Decimal('0.00')
    s = f"{dec:,.2f}".replace(',', '_').replace('.', ',').replace('_', '.')
    return f"{s} ₺"


# ---------------------------------------------------------------------------
# Turkish date extraction
# ---------------------------------------------------------------------------
_TR_MONTHS = {
    'ocak': 1, 'subat': 2, 'mart': 3, 'nisan': 4, 'mayis': 5, 'haziran': 6,
    'temmuz': 7, 'agustos': 8, 'eylul': 9, 'ekim': 10, 'kasim': 11, 'aralik': 12,
}

_DATE_DMY_RE = re.compile(r'\b(\d{1,2})[./-](\d{1,2})(?:[./-](\d{2,4}))?\b')
_DATE_ISO_RE = re.compile(r'\b(\d{4})-(\d{2})-(\d{2})\b')
_DATE_MONTH_RE = re.compile(
    r'\b(\d{1,2})\s+(' + '|'.join(_TR_MONTHS.keys()) + r')(?:\s+(\d{4}))?\b'
)
_DAYS_AGO_RE = re.compile(r'\b(\d{1,2})\s+gun\s+once\b')
_WEEKS_AGO_RE = re.compile(r'\b(\d{1,2})\s+hafta\s+once\b')
_WORD_DAYS_AGO = {
    'bir': 1, 'iki': 2, 'uc': 3, 'dort': 4, 'bes': 5, 'alti': 6, 'yedi': 7, 'on': 10,
}
_WORD_DAYS_AGO_RE = re.compile(
    r'\b(' + '|'.join(_WORD_DAYS_AGO.keys()) + r')\s+gun\s+once\b'
)


def extract_date(text: str, ref_today: Optional[date] = None) -> Tuple[Optional[date], str]:
    """Extract a Turkish relative/explicit date and return (date_or_None, text_without_date_tokens)."""
    today = ref_today or tr_today()
    folded = tr_fold(text)
    found: Optional[date] = None
    cleaned = folded

    # 1) Explicit ISO date YYYY-MM-DD
    m = _DATE_ISO_RE.search(cleaned)
    if m:
        try:
            found = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            cleaned = cleaned[:m.start()] + ' ' + cleaned[m.end():]
        except ValueError:
            pass

    # 2) Explicit DD.MM.YYYY or DD/MM
    if found is None:
        m = _DATE_DMY_RE.search(cleaned)
        if m:
            d, mo = int(m.group(1)), int(m.group(2))
            yr_raw = m.group(3)
            if 1 <= d <= 31 and 1 <= mo <= 12:
                if yr_raw:
                    yr = int(yr_raw)
                    if yr < 100:
                        yr += 2000
                else:
                    yr = today.year
                try:
                    cand = date(yr, mo, d)
                    if not yr_raw and cand > today + timedelta(days=30):
                        cand = date(yr - 1, mo, d)
                    found = cand
                    cleaned = cleaned[:m.start()] + ' ' + cleaned[m.end():]
                except ValueError:
                    pass

    # 3) "15 aralık" / "3 ocak 2026"
    if found is None:
        m = _DATE_MONTH_RE.search(cleaned)
        if m:
            d = int(m.group(1))
            mo = _TR_MONTHS[m.group(2)]
            yr = int(m.group(3)) if m.group(3) else today.year
            try:
                cand = date(yr, mo, d)
                if not m.group(3) and cand > today + timedelta(days=30):
                    cand = date(yr - 1, mo, d)
                found = cand
                cleaned = cleaned[:m.start()] + ' ' + cleaned[m.end():]
            except ValueError:
                pass

    # 4) Relative expressions ("3 gün önce", "iki gün önce", "evvelsi gün", "dün", "bugün")
    if found is None:
        m = _DAYS_AGO_RE.search(cleaned)
        if m:
            n = int(m.group(1))
            if 0 <= n <= 365:
                found = today - timedelta(days=n)
                cleaned = cleaned[:m.start()] + ' ' + cleaned[m.end():]

    if found is None:
        m = _WORD_DAYS_AGO_RE.search(cleaned)
        if m:
            found = today - timedelta(days=_WORD_DAYS_AGO[m.group(1)])
            cleaned = cleaned[:m.start()] + ' ' + cleaned[m.end():]

    if found is None:
        m = _WEEKS_AGO_RE.search(cleaned)
        if m:
            n = int(m.group(1))
            if 0 <= n <= 52:
                found = today - timedelta(days=n * 7)
                cleaned = cleaned[:m.start()] + ' ' + cleaned[m.end():]

    if found is None:
        if re.search(r'\b(?:evvelsi|onceki)\s+gun\b', cleaned):
            found = today - timedelta(days=2)
            cleaned = re.sub(r'\b(?:evvelsi|onceki)\s+gun\b', ' ', cleaned)
        elif re.search(r'\bgecen\s+hafta\b', cleaned):
            found = today - timedelta(days=7)
            cleaned = re.sub(r'\bgecen\s+hafta\b', ' ', cleaned)
        elif re.search(r'\bdun\b', cleaned):
            found = today - timedelta(days=1)
            cleaned = re.sub(r'\bdun\b', ' ', cleaned)
        elif re.search(r'\bbugun(?:ku)?\b', cleaned):
            found = today
            cleaned = re.sub(r'\bbugun(?:ku)?\b', ' ', cleaned)

    # Strip clock times like "saat 14:30" or "saat 15" so they are never read as money.
    cleaned = re.sub(r'\bsaat\s+\d{1,2}(?:[:.]\d{2})?\b', ' ', cleaned)
    cleaned = re.sub(r'\b\d{1,2}:\d{2}\b', ' ', cleaned)

    return found, cleaned


# ---------------------------------------------------------------------------
# Turkish numeric & spoken-word money parser
# ---------------------------------------------------------------------------
_UNITS = {
    'sifir': 0, 'bir': 1, 'iki': 2, 'uc': 3, 'dort': 4, 'bes': 5,
    'alti': 6, 'yedi': 7, 'sekiz': 8, 'dokuz': 9,
}
_TENS = {
    'on': 10, 'yirmi': 20, 'otuz': 30, 'kirk': 40, 'elli': 50,
    'altmis': 60, 'yetmis': 70, 'seksen': 80, 'doksan': 90,
}
_NUMBER_WORDS = set(_UNITS) | set(_TENS) | {'yuz', 'bin', 'milyon', 'bucuk', 'yarim'}


def _parse_numeric_str(raw: str) -> Optional[Decimal]:
    """Parse '10.000', '1.250,50', '100,5', '250.75', '10000' safely into Decimal."""
    s = raw.strip()
    if not s:
        return None
    has_dot = '.' in s
    has_comma = ',' in s
    if has_dot and has_comma:
        if s.rfind(',') > s.rfind('.'):
            s = s.replace('.', '').replace(',', '.')
        else:
            s = s.replace(',', '')
    elif re.fullmatch(r'\d{1,3}(?:\.\d{3})+', s):
        s = s.replace('.', '')
    elif re.fullmatch(r'\d{1,3}(?:,\d{3})+', s):
        s = s.replace(',', '')
    elif has_comma:
        s = s.replace(',', '.')
    try:
        dec = Decimal(s)
        return dec if dec > 0 else None
    except Exception:
        return None


def _parse_turkish_word_number(tokens: List[str]) -> Optional[Decimal]:
    """Convert folded Turkish number words (e.g. ['iki','yuz','elli'] or ['iki','bucuk','bin']) to Decimal."""
    if not tokens:
        return None
    # Guard: a lone 'bir' without multiplier/currency is usually an indefinite article ("bir kahve").
    if tokens == ['bir']:
        return None

    total = Decimal('0')
    current = Decimal('0')
    has_any = False
    i = 0
    while i < len(tokens):
        w = tokens[i]
        if w in _UNITS:
            current += Decimal(_UNITS[w])
            has_any = True
        elif w in _TENS:
            current += Decimal(_TENS[w])
            has_any = True
        elif w == 'yuz':
            current = (current if current > 0 else Decimal('1')) * Decimal('100')
            has_any = True
        elif w == 'bucuk':
            current += Decimal('0.5')
            has_any = True
        elif w == 'yarim':
            # "yarim bin" = 500, "yarim milyon" = 500000
            if i + 1 < len(tokens) and tokens[i + 1] in ('bin', 'milyon'):
                current += Decimal('0.5')
                has_any = True
            else:
                return None
        elif w == 'bin':
            mult = current if current > 0 else Decimal('1')
            # Guard against spoken redundancy like "10000 bin" -> handled earlier,
            # here mult < 1000 is normal ("on bin" = 10000).
            if mult >= Decimal('1000'):
                total += mult
            else:
                total += mult * Decimal('1000')
            current = Decimal('0')
            has_any = True
        elif w == 'milyon':
            mult = current if current > 0 else Decimal('1')
            total += mult * Decimal('1000000')
            current = Decimal('0')
            has_any = True
        else:
            break
        i += 1
    total += current
    return total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) if (has_any and total > 0) else None


# Digit amount pattern with optional Turkish scale ('bin', 'bın', 'milyon', 'k', 'buçuk bin') and optional currency
_DIGIT_AMOUNT_RE = re.compile(
    r'(?:(?P<cur_pre>tl|try|₺)\s*)?'
    r'(?P<num>\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)'
    r'(?:\s*(?P<bucuk>bucuk))?'
    r'(?:\s*(?P<scale>bin|milyon|k)\b(?:\s*(?P<extra_num>\d{1,3})\b)?)?'
    r'(?:\s*(?P<cur_post>tl|try|lira(?:lik|lık)?|₺)\b)?',
    re.I,
)


def extract_amount(folded_clause: str) -> Tuple[Optional[Decimal], str]:
    """Extract the most likely monetary amount from a folded Turkish clause.

    Returns (amount_decimal_or_None, remaining_clause_text).
    """
    candidates: List[Tuple[int, Decimal, int, int]] = []

    for m in _DIGIT_AMOUNT_RE.finditer(folded_clause):
        raw_num = m.group('num')
        base = _parse_numeric_str(raw_num)
        if base is None:
            continue
        has_bucuk = bool(m.group('bucuk'))
        scale = (m.group('scale') or '').lower()
        cur_pre = m.group('cur_pre')
        cur_post = m.group('cur_post')
        extra_num = m.group('extra_num')

        # Skip things like "4. taksit" or "3 adet" or card last4 ("1234 nolu") if no currency/scale
        after_ctx = folded_clause[m.end():m.end() + 18].strip()
        if not cur_pre and not cur_post and not scale:
            if re.match(r'^(?:taksit|adet|tane|kisi|kisilik|ay|aylik|gun|hafta|yil|nolu|numarali|saat|dakika|kg|gr|gram|litre)\b', after_ctx):
                continue

        val = base + (Decimal('0.5') if has_bucuk else Decimal('0'))
        if scale in ('bin', 'k'):
            # Real Turkish dictation/typing quirk: "10000 bin" means 10.000 TL (user typed 10000 + said bin).
            if val >= Decimal('1000') and not has_bucuk:
                pass
            else:
                val = val * Decimal('1000')
                if extra_num and not has_bucuk and len(extra_num) <= 3:
                    val += Decimal(extra_num)
        elif scale == 'milyon':
            if val < Decimal('1000000'):
                val = val * Decimal('1000000')

        val = val.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if val <= 0 or val > Decimal('9999999999.99'):
            continue

        # Priority score: explicit currency > scale > standalone digit
        score = 1
        if cur_pre or cur_post:
            score += 4
        if scale:
            score += 3
        if val >= Decimal('1'):
            score += 1
        candidates.append((score, val, m.start(), m.end()))

    if candidates:
        candidates.sort(key=lambda c: (c[0], -c[2]), reverse=True)
        _, best_val, st, en = candidates[0]
        rest = (folded_clause[:st] + ' ' + folded_clause[en:]).strip()
        return best_val, rest

    # Fallback: spoken Turkish number words ("yüz elli lira", "iki buçuk bin tl", "beş yüz harcadım")
    word_matches = list(re.finditer(r'[a-z]+', folded_clause))
    best_word: Optional[Tuple[int, Decimal, int, int]] = None
    i = 0
    while i < len(word_matches):
        if word_matches[i].group(0) in _NUMBER_WORDS:
            j = i
            run_words = []
            while j < len(word_matches) and word_matches[j].group(0) in _NUMBER_WORDS:
                run_words.append(word_matches[j].group(0))
                j += 1
            parsed = _parse_turkish_word_number(run_words)
            if parsed is not None:
                st = word_matches[i].start()
                en = word_matches[j - 1].end()
                after_word = word_matches[j].group(0) if j < len(word_matches) else ''
                has_cur = after_word in ('tl', 'try', 'lira', 'liralik')
                if has_cur:
                    en = word_matches[j].end()
                # Avoid picking single small words like "iki" in "iki kahve" unless followed by currency
                if has_cur or parsed >= Decimal('10') or len(run_words) >= 2:
                    score = 5 if has_cur else 2
                    if best_word is None or score > best_word[0]:
                        best_word = (score, parsed, st, en)
            i = j
        else:
            i += 1

    if best_word:
        _, best_val, st, en = best_word
        rest = (folded_clause[:st] + ' ' + folded_clause[en:]).strip()
        return best_val, rest

    return None, folded_clause


# ---------------------------------------------------------------------------
# Delete intent detection ("Bugün girdiğim 1000 TL geliri sil", "Son hareketi sil")
# ---------------------------------------------------------------------------
_DELETE_VERB_RE = re.compile(
    r'\b(?:sil(?:sin|in|er|ebilir|iver|elim|sene|ebilir\s*misin|er\s*misin)?|'
    r'kaldir(?:sin|in|ir\s*misin|abilir\s*misin)?|'
    r'iptal\s+et(?:sin|tim|mek|meli|sek|sene|er\s*misin)?|'
    r'geri\s+al(?:sin|alim|ir\s*misin|abilir\s*misin)?)\b'
)
_DELETE_LAST_RE = re.compile(
    r'\b(?:en\s+son|son\s+(?:hareket\w*|kayd\w*|kayit\w*|islem\w*|ekledig\w*|girdig\w*|harcama\w*|gelir\w*|gider\w*|yazdig\w*|olan\w*)|sonuncuyu)\b'
)
_DELETE_FALSE_PRODUCT_RE = re.compile(r'\b(?:cam\s+sil|yuzey\s+sil|silgi|silecek)\b')
_DELETE_CONTEXT_HINT_RE = re.compile(
    r'\b(?:yanlis\w*|hatali|hata\s+yaptim|kayd\w*|kayit\w*|hareket\w*|islem\w*|girdim|yazdim|ekledim|son\s+|geliri|gideri|harcamayi)\b'
)


def detect_delete_intent(
    raw: str,
    accounts: Sequence[Dict[str, Any]] = (),
    custom_categories: Sequence[str] = (),
    ref_today: Optional[date] = None,
) -> Optional[Dict[str, Any]]:
    """Detect whether the user wants to delete an existing transaction via voice/text."""
    today = ref_today or tr_today()
    folded = tr_fold(raw)
    if not _DELETE_VERB_RE.search(folded):
        return None
    # Guard against product names like "cam sil 100 TL aldım" unless user also gives delete context
    if _DELETE_FALSE_PRODUCT_RE.search(folded) and not _DELETE_CONTEXT_HINT_RE.search(folded):
        return None

    found_date, folded_no_date = extract_date(raw, ref_today=today)
    amount, rest_folded = extract_amount(folded_no_date)
    last_only = bool(_DELETE_LAST_RE.search(folded))

    # Detect explicit type filter ONLY if clearly mentioned
    has_inc = bool(re.search(r'\b(?:gelir\w*|kazanc\w*|kazandim|maas\w*|ek\s+gelir\w*|iade\w*)\b', folded))
    has_exp = bool(re.search(r'\b(?:gider\w*|harcama\w*|harcadim|masraf\w*|odedim)\b', folded))
    txn_type: Optional[str] = None
    if has_inc and not has_exp:
        txn_type = 'income'
    elif has_exp and not has_inc:
        txn_type = 'expense'

    # Match explicit category ONLY if a concrete category keyword (not generic "gelir"/"gider") appears
    matched_cat: Optional[str] = None
    for cat in custom_categories:
        cf = tr_fold(cat).strip()
        if len(cf) >= 3 and cf not in ('gelir', 'gider', 'genel') and re.search(r'\b' + re.escape(cf), folded_no_date):
            matched_cat = cat
            break
    if matched_cat is None:
        if re.search(r'\btransfer\w*\b|\bvirman\w*\b', folded_no_date):
            matched_cat = 'Transfer'
        else:
            pools = _INCOME_CATEGORIES if txn_type == 'income' else (
                _EXPENSE_CATEGORIES if txn_type == 'expense' else (_EXPENSE_CATEGORIES + _INCOME_CATEGORIES)
            )
            for cat_name, keywords in pools:
                for kw in keywords:
                    # Skip overly generic verbs/nouns during delete matching so "1000 TL gelir" stays broad
                    if kw in ('is', 'isten', 'kazandim', 'yedim', 'ictim', 'aylik', 'ucret'):
                        continue
                    if (' ' in kw and kw in folded_no_date) or (' ' not in kw and re.search(r'\b' + re.escape(kw), folded_no_date)):
                        matched_cat = cat_name
                        break
                if matched_cat:
                    break

    # Explicit account filter ONLY when user actually named an account (no fallback to default)
    explicit_acc_id: Optional[int] = None
    for acc in accounts:
        name_f = tr_fold(acc.get('name', ''))
        if len(name_f) >= 3 and name_f in folded:
            explicit_acc_id = acc['id']
            break
        for tok in re.findall(r'[a-z0-9]{3,}', name_f):
            if tok in ('hesap', 'hesabi', 'banka', 'bankasi', 'kredi', 'karti', 'kart', 'ana', 'cuzdan', 'nakit'):
                continue
            if re.search(r'\b' + re.escape(tok), folded):
                explicit_acc_id = acc['id']
                break
        if explicit_acc_id is not None:
            break

    # If user gave NO amount, NO date, NO category, NO type, and NO account, default to last_only=True
    if amount is None and found_date is None and matched_cat is None and txn_type is None and explicit_acc_id is None:
        last_only = True

    return {
        'last_only': last_only,
        'amount': float(amount) if amount is not None else None,
        'type': txn_type,
        'date': found_date.isoformat() if found_date is not None else None,
        'category': matched_cat,
        'account_id': explicit_acc_id,
    }


# ---------------------------------------------------------------------------
# Intent classification: Query vs Transfer vs Transaction
# ---------------------------------------------------------------------------
_QUERY_PATTERNS = [
    re.compile(r'\bne\s+kadar\b'),
    re.compile(r'\bkac\s+(?:tl|lira|para|harcadim|kazandim|kaldi)\b'),
    re.compile(r'\bbakiyem\b|\btoplam\s+param\b|\bparam\s+ne\b|\bhesapta\s+ne\b|\bhesaplar(?:im|da)\s+ne\b'),
    re.compile(r'\b(?:bu\s+ay|bugun|dun|bu\s+hafta)\s+(?:ozet|durum|durumum|rapor|harcamam|gelirim|giderim)\b'),
    re.compile(r'\ben\s+cok\s+(?:neye|nereye|hangi)\b'),
    re.compile(r'\b(?:ozet|durumum)\s+ne\b|\bfinans\s+durumum\b'),
    re.compile(r'\byaklasan\s+odemeler?\b|\bborcum\s+ne\b'),
]


def detect_query_intent(folded: str) -> Optional[Dict[str, str]]:
    """Detect if the user is asking a financial question instead of logging a transaction."""
    has_question = ('?' in folded) or any(p.search(folded) for p in _QUERY_PATTERNS)
    if not has_question:
        return None
    # If the user explicitly gave a concrete monetary amount + action verb ("100 TL harcadım mı?"), still treat carefully:
    # Queries never contain explicit amounts like "100 tl harcadım".
    amt, _ = extract_amount(folded)
    if amt is not None and re.search(r'\b(?:harcadim|kazandim|odedim|verdim|ekle|kaydet)\b', folded):
        return None

    scope = 'month'
    if re.search(r'\bbugun\b', folded):
        scope = 'today'
    elif re.search(r'\bdun\b', folded):
        scope = 'yesterday'
    elif re.search(r'\bbu\s+hafta\b|\bson\s+7\s+gun\b', folded):
        scope = 'week'
    elif re.search(r'\bgecen\s+ay\b', folded):
        scope = 'last_month'

    metric = 'summary'
    if re.search(r'\bbakiye\w*|\btoplam\s+param|\bparam\s+ne|\bhesapta\s+ne|\bhesaplar', folded):
        metric = 'balance'
    elif re.search(r'\ben\s+cok\b', folded):
        metric = 'top_category'
    elif re.search(r'\byaklasan\s+odeme|\bfatura\w*\s+var|\bborcum\b', folded):
        metric = 'upcoming'
    elif re.search(r'\bgelir|\bkazandim|\bgeldi\b', folded) and not re.search(r'\bharcad|\bgider', folded):
        metric = 'income'
    elif re.search(r'\bharcad|\bgider|\bmasraf|\bodedim', folded):
        metric = 'expense'

    # Check if user asked about a specific spending category ("Bu ay markete ne kadar harcadım?")
    cat_filter = None
    if metric in ('expense', 'summary'):
        for cat_name, keywords in _EXPENSE_CATEGORIES:
            for kw in keywords:
                if (' ' in kw and kw in folded) or (' ' not in kw and re.search(r'\b' + re.escape(kw), folded)):
                    cat_filter = cat_name
                    break
            if cat_filter:
                break

    res = {'scope': scope, 'metric': metric}
    if cat_filter:
        res['category'] = cat_filter
    return res


# ---------------------------------------------------------------------------
# Direction (Income / Expense / Transfer) & Category & Account matching
# ---------------------------------------------------------------------------
_STRONG_INCOME_RE = re.compile(
    r'\b(?:kazandim|kazandik|kazanc|gelir|gelirim|maas|maasim|yatti|yatirildi|'
    r'tahsilat|tahsil\s+ettim|sattim|satis|satistan|prim|ikramiye|avans|'
    r'bahsis|harclik|temettu|kira\s+geliri|ek\s+gelir|iade\s+geldi|'
    r'para\s+geldi|odeme\s+geldi|havale\s+geldi|eft\s+geldi|fast\s+geldi|'
    r'odeme\s+aldim|para\s+aldim|maas\s+aldim|prim\s+aldim|avans\s+aldim|'
    r'alacagimi\s+aldim|geri\s+aldim|elden\s+aldim|kar\s+ettim|geldi)\b'
)

_INCOME_SOURCE_RE = re.compile(
    r'\b(?:isten|isden|musteriden|projeden|cekimden|satistan|kiracidan|babamdan|annemden|arkadastan)\b'
)

_STRONG_EXPENSE_RE = re.compile(
    r'\b(?:harcadim|harcadik|harcama|gider|masraf|odedim|odeme\s+yaptim|'
    r'verdim|tuttu|kesildi|cikti|satin\s+aldim|siparis|yedim|ictim|'
    r'yatirdim|gonderdim|borc\s+odedim|kira\s+odedim|fatura\s+odedim)\b'
)

_TRANSFER_RE = re.compile(
    r'\b(?:aktardim|transfer\s+ettim|transfer|virman|cektim|yatirdim)\b'
)

_EXPENSE_CATEGORIES: List[Tuple[str, List[str]]] = [
    ('Market', [
        'market', 'migros', 'bim', 'a101', 'sok', 'carrefour', 'bakkal', 'manav',
        'kasap', 'firin', 'ekmek', 'pazar', 'gida', 'sut', 'yumurta', 'meyve',
        'sebze', 'alisveris', 'getir', 'macro', 'file market', 'tarim kredi',
    ]),
    ('Yemek', [
        'yemek', 'restoran', 'lokanta', 'kafe', 'cafe', 'kahve', 'cay', 'doner',
        'kebap', 'burger', 'pizza', 'lahmacun', 'pide', 'tost', 'kahvalti',
        'yemeksepeti', 'starbucks', 'tatli', 'pastane', 'borek', 'simit',
        'corba', 'kofte', 'tavuk', 'et ', 'iskender', 'cigkofte', 'dondurma',
        'yedim', 'ictim', 'ogle yemegi', 'aksam yemegi',
    ]),
    ('Akaryakıt', [
        'benzin', 'mazot', 'motorin', 'akaryakit', 'yakit', 'petrol', 'opet',
        'shell', 'bp', 'total', 'aytemiz', 'lpg', 'otogaz', 'po ', 'petrol ofisi',
    ]),
    ('Ulaşım', [
        'taksi', 'uber', 'dolmus', 'minibus', 'otobus', 'metro', 'metrobus',
        'tramvay', 'vapur', 'tren', 'ucak', 'bilet', 'istanbulkart', 'ankarakart',
        'otopark', 'kopru', 'otoyol', 'hgs', 'ogs', 'yol', 'ulasim', 'arac',
        'tamir', 'servis', 'yikama', 'lastik', 'sanayi', 'thy', 'pegasus',
    ]),
    ('Faturalar', [
        'fatura', 'elektrik', 'su faturasi', 'dogalgaz', 'internet', 'turkcell',
        'vodafone', 'turk telekom', 'superonline', 'kablonet', 'aidat', 'telefon faturasi',
        'abonelik', 'netflix', 'spotify', 'youtube', 'icloud', 'digiturk', 'exxen',
    ]),
    ('Kira', ['kira', 'ev kirasi', 'dukkan kirasi', 'ofis kirasi', 'yurt']),
    ('Sağlık', [
        'eczane', 'ilac', 'doktor', 'hastane', 'muayene', 'dis', 'disci',
        'saglik', 'gozluk', 'tahlil', 'klinik', 'vitamin', 'poliklinik',
    ]),
    ('Alışveriş', [
        'giyim', 'kiyafet', 'ayakkabi', 'pantolon', 'tisort', 'gomlek', 'mont',
        'ceket', 'kazak', 'trendyol', 'hepsiburada', 'amazon', 'n11', 'lcw',
        'zara', 'koton', 'mavi', 'berber', 'kuafor', 'kozmetik', 'parfum',
        'telefon', 'kulaklik', 'sarj', 'bilgisayar', 'elektronik', 'mobilya', 'ev esyasi',
    ]),
    ('Eğlence', [
        'sinema', 'tiyatro', 'konser', 'oyun', 'playstation', 'steam', 'mac',
        'biletix', 'tatil', 'otel', 'gezi', 'bowling', 'bilardo', 'eglence',
    ]),
    ('Eğitim', [
        'kitap', 'kirtasiye', 'kurs', 'okul', 'egitim', 'dershane', 'udemy',
        'sinav', 'harci', 'defter', 'kalem', 'universite',
    ]),
    ('Borç', ['borc', 'taksit', 'kredi', 'odunc', 'kredi karti odemesi']),
]

_INCOME_CATEGORIES: List[Tuple[str, List[str]]] = [
    ('Maaş', ['maas', 'aylik', 'ucret', 'avans', 'prim', 'ikramiye', 'mesai']),
    ('İade', ['iade', 'geri odeme', 'cashback', 'para iadesi']),
    ('Yatırım Geliri', ['temettu', 'faiz', 'altin', 'doviz', 'hisse', 'fon', 'kripto', 'kira geliri']),
    ('Gelen Transfer', ['havale', 'eft', 'fast', 'transfer', 'gonderdi', 'harclik']),
    ('Ek Gelir', ['is', 'isten', 'proje', 'cekim', 'satis', 'sattim', 'freelance', 'musteri', 'ek is', 'tamir', 'danismanlik', 'kazandim', 'bahsis', 'kar']),
]


def _detect_direction(folded: str) -> str:
    inc = _STRONG_INCOME_RE.search(folded)
    exp = _STRONG_EXPENSE_RE.search(folded)
    inc_src = _INCOME_SOURCE_RE.search(folded)

    # Explicit "iade geldi" or "maas yatti" -> income
    if inc and not exp:
        return 'income'
    if exp and not inc:
        # "işten 10000 TL kazandım" has inc; "işe 100 TL verdim" has exp
        return 'expense'
    if inc and exp:
        # Compare which cue is stronger / closer to the verb
        if re.search(r'\b(?:kazandim|kazandik|maas|yatti|tahsil|sattim|gelir)\b', folded):
            return 'income'
        return 'expense' if exp.start() <= inc.start() else 'income'
    if inc_src and re.search(r'\baldim\b|\bgeldi\b', folded):
        return 'income'
    if re.search(r'\b(?:maas|prim|ikramiye|kira\s+geliri|ek\s+gelir)\b', folded):
        return 'income'
    return 'expense'


def _match_category(folded: str, txn_type: str, custom_categories: Sequence[str] = ()) -> str:
    # 1) Check user's custom categories first if explicitly spoken (length >= 3)
    for cat in custom_categories:
        cf = tr_fold(cat).strip()
        if len(cf) >= 3 and re.search(r'\b' + re.escape(cf), folded):
            return cat

    table = _INCOME_CATEGORIES if txn_type == 'income' else _EXPENSE_CATEGORIES
    for cat_name, keywords in table:
        for kw in keywords:
            if ' ' in kw:
                if kw in folded:
                    return cat_name
            else:
                if re.search(r'\b' + re.escape(kw), folded):
                    return cat_name

    return 'Ek Gelir' if txn_type == 'income' else 'Genel'


def _match_account(
    folded: str,
    accounts: Sequence[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Match the user's real DB account from the spoken text, else default account."""
    if not accounts:
        return None

    # 1) Direct name token match (longest match wins, e.g. "Ziraat Kredi Kartı" > "Ziraat")
    best_acc = None
    best_len = 0
    for acc in accounts:
        name_f = tr_fold(acc.get('name', ''))
        if not name_f:
            continue
        if len(name_f) >= 3 and name_f in folded:
            if len(name_f) > best_len:
                best_acc = acc
                best_len = len(name_f)
                continue
        # Match individual distinctive words from the account name (e.g. "ziraat", "garanti", "papara")
        for tok in re.findall(r'[a-z0-9]{3,}', name_f):
            if tok in ('hesap', 'hesabi', 'banka', 'bankasi', 'kredi', 'karti', 'kart', 'ana', 'cuzdan', 'nakit'):
                continue
            if re.search(r'\b' + re.escape(tok), folded) and len(tok) > best_len:
                best_acc = acc
                best_len = len(tok)
    if best_acc is not None:
        return best_acc

    # 2) Account type hints ("nakit" / "elden" / "cüzdan" -> cash; "kartla" / "kredi kartı" -> credit_card)
    want_type = None
    if re.search(r'\b(?:nakit|nakitten|nakitle|elden|cuzdan|cuzdandan)\b', folded):
        want_type = 'cash'
    elif re.search(r'\b(?:kredi\s+kart|kartla|karttan|kartimdan|kartimla)\b', folded):
        want_type = 'credit_card'
    elif re.search(r'\b(?:banka|bankadan|hesaptan|havale|eft|fast|iban)\b', folded):
        want_type = 'bank'

    if want_type:
        for acc in accounts:
            atype = (acc.get('type') or '').lower().replace('creditcard', 'credit_card')
            if atype == want_type:
                return acc

    # 3) Explicit default account, else first account
    for acc in accounts:
        if acc.get('is_default'):
            return acc
    return accounts[0]


def _detect_transfer(
    folded: str,
    accounts: Sequence[Dict[str, Any]],
) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """If the user mentions transferring money between two of their accounts, return (from_acc, to_acc)."""
    if len(accounts) < 2 or not _TRANSFER_RE.search(folded):
        return None
    # Find positions of mentioned accounts in the sentence
    hits: List[Tuple[int, Dict[str, Any]]] = []
    seen_ids = set()
    for acc in accounts:
        name_f = tr_fold(acc.get('name', ''))
        pos = None
        if len(name_f) >= 3 and name_f in folded:
            pos = folded.find(name_f)
        else:
            for tok in re.findall(r'[a-z0-9]{3,}', name_f):
                if tok in ('hesap', 'hesabi', 'banka', 'bankasi', 'kredi', 'karti', 'kart', 'ana'):
                    continue
                m = re.search(r'\b' + re.escape(tok), folded)
                if m:
                    pos = m.start()
                    break
        # Also match generic "nakit" / "nakite" / "nakitten" for cash account
        if pos is None and (acc.get('type') or '').lower() == 'cash':
            m = re.search(r'\bnakit\w*\b|\bcuzdan\w*\b', folded)
            if m:
                pos = m.start()
        if pos is not None and acc['id'] not in seen_ids:
            hits.append((pos, acc))
            seen_ids.add(acc['id'])

    if len(hits) < 2:
        return None
    hits.sort(key=lambda h: h[0])
    return hits[0][1], hits[1][1]


# Filler words stripped when building a crisp transaction description
_DESC_STOP_RE = re.compile(
    r'\b(?:bugun|bugunku|dun|evvelsi|onceki|gun|once|gecen|hafta|tl|try|lira|liralik|'
    r'bin|milyon|bucuk|harcadim|harcadik|kazandim|kazandik|odedim|verdim|aldim|'
    r'geldi|yatti|yatirildi|ekle|kaydet|yaz|isle|not\s+al|bir\s+de|ayrica|ve|ile|'
    r'icin|surdan|oradan|buradan|su|bu|o|bir|tane|kadar|tuttu|cikti|kesildi|'
    r'aktardim|transfer|ettim|cektim|nakit|nakitten|nakitle|karttan|kartla|hesaptan|'
    r'gelir|gider|masraf|harcama)\b',
    re.I,
)


def _build_description(original_clause: str, category: str, txn_type: str, account_name: str = '') -> str:
    """Create a clean, readable Turkish description preserving user context."""
    # Remove numbers & currency from original casing while keeping Turkish letters intact
    txt = re.sub(r'\b\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?\b', ' ', original_clause)
    txt = re.sub(r'\b\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{1,2})?\s*(?:tl|try|lira|₺|bin|k|milyon)?\b', ' ', txt, flags=re.I)
    txt = re.sub(r'[₺.,;:!?()"\']+', ' ', txt)

    # Filter stop words word-by-word using folded comparison so original Turkish chars survive
    acc_tokens = set(re.findall(r'[a-z0-9]{3,}', tr_fold(account_name)))
    kept = []
    for word in txt.split():
        wf = tr_fold(word)
        if not wf or len(wf) <= 1:
            continue
        if _DESC_STOP_RE.fullmatch(wf):
            continue
        if wf in _NUMBER_WORDS:
            continue
        if wf in acc_tokens and wf not in ('market', 'kira', 'yemek'):
            continue
        kept.append(word)

    if kept:
        clean = ' '.join(kept).strip()
        if len(clean) >= 2:
            # Capitalize first character Turkish-safely
            first = 'İ' if clean[0] == 'i' else ('I' if clean[0] == 'ı' else clean[0].upper())
            return (first + clean[1:])[:160]

    if txn_type == 'income':
        return f"{category} geliri"
    if txn_type == 'transfer':
        return "Hesaplar arası transfer"
    return f"{category} harcaması"


# ---------------------------------------------------------------------------
# Multi-clause splitter
# ---------------------------------------------------------------------------
_CLAUSE_SPLIT_RE = re.compile(
    r'\s*(?:[;\n]|,\s+(?=[a-zA-ZçğıöşüÇĞİÖŞÜ0-9])|'
    r'\b(?:bir\s+de|ayrica|ayrıca|sonra\s+da|ardindan|ardından)\b|'
    r'\s+ve\s+)\s*',
    re.I,
)


def _split_clauses(text: str) -> List[str]:
    """Split a multi-transaction sentence ONLY when multiple sub-clauses carry amounts."""
    raw = (text or '').strip()
    if not raw:
        return []
    parts = [p.strip(' ,.;') for p in _CLAUSE_SPLIT_RE.split(raw) if p and p.strip(' ,.;')]
    if len(parts) <= 1:
        return [raw]

    # Only keep the split if >= 2 parts actually contain an extractable amount
    with_amt = []
    for p in parts:
        _, f_no_date = extract_date(p)
        amt, _ = extract_amount(f_no_date)
        with_amt.append((p, amt is not None))

    if sum(1 for _, ok in with_amt if ok) >= 2:
        # Merge any trailing/leading amount-less modifier clause into its neighbor
        merged: List[str] = []
        for p, has_amt in with_amt:
            if has_amt or not merged:
                merged.append(p)
            else:
                merged[-1] = merged[-1] + ' ' + p
        return merged

    return [raw]


_BUSINESS_SCOPE_RE = re.compile(
    r'\b(?:isten|isden|musteri\w*|dukkan\w*|ofis\w*|proje\w*|cekim\w*|satis\w*|sattim|'
    r'tedarik\w*|sirket\w*|esnaf\w*|ek\s+is|tamir\s+isi|freelance|is\s+gider|is\s+gelir|ticari)\b'
)


def _detect_scope(folded: str) -> str:
    return 'business' if _BUSINESS_SCOPE_RE.search(folded) else 'personal'


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------
def parse_assistant_command(
    text: str,
    accounts: Sequence[Dict[str, Any]] = (),
    custom_categories: Sequence[str] = (),
    ref_today: Optional[date] = None,
) -> Dict[str, Any]:
    """Parse a Turkish voice/text assistant message.

    Returns a dict:
      - mode: 'query' | 'transaction' | 'unknown'
      - query: {'scope': ..., 'metric': ...} (when mode == 'query')
      - items: list of parsed transaction/transfer dicts (when mode == 'transaction')
      - reply: friendly Turkish assistant response string
    """
    raw = (text or '').strip()
    if not raw:
        return {
            'mode': 'unknown',
            'items': [],
            'reply': 'Bir komut yazabilir veya mikrofona basıp konuşabilirsin. Örnek: "Bugün markette 100 TL harcadım".',
        }

    today = ref_today or tr_today()
    folded_full = tr_fold(raw)

    # 0) Check if the user wants to DELETE an existing transaction (must run BEFORE add/query!)
    del_intent = detect_delete_intent(
        raw,
        accounts=accounts,
        custom_categories=custom_categories,
        ref_today=today,
    )
    if del_intent is not None:
        return {
            'mode': 'delete',
            'delete_query': del_intent,
            'items': [],
            'reply': 'Silinecek kaydı arıyorum...',
        }

    # 1) Check if it's a live balance / spending query
    q_intent = detect_query_intent(folded_full)
    if q_intent is not None:
        return {
            'mode': 'query',
            'query': q_intent,
            'items': [],
            'reply': '',
        }

    # 2) Global fallback date & direction from the whole sentence
    global_date, _ = extract_date(raw, ref_today=today)
    global_direction = _detect_direction(folded_full)

    # 3) Parse one or multiple clauses
    clauses = _split_clauses(raw)
    parsed_items: List[Dict[str, Any]] = []

    for clause in clauses:
        c_date, folded_no_date = extract_date(clause, ref_today=today)
        eff_date = c_date or global_date or today
        amount, rest_folded = extract_amount(folded_no_date)
        if amount is None:
            continue

        # Check transfer between two known accounts
        transfer_pair = _detect_transfer(folded_no_date, accounts)
        if transfer_pair is not None:
            from_acc, to_acc = transfer_pair
            desc = f"{from_acc['name']} → {to_acc['name']}"
            parsed_items.append({
                'type': 'transfer',
                'amount': float(amount),
                'category': 'Transfer',
                'description': desc,
                'date': eff_date.isoformat(),
                'account_id': from_acc['id'],
                'account_name': from_acc['name'],
                'to_account_id': to_acc['id'],
                'to_account_name': to_acc['name'],
                'confidence': 0.92,
            })
            continue

        # Direction for this clause (fall back to sentence-level direction if clause omits verb)
        has_own_verb = bool(_STRONG_INCOME_RE.search(folded_no_date) or _STRONG_EXPENSE_RE.search(folded_no_date))
        txn_type = _detect_direction(folded_no_date) if has_own_verb else global_direction
        category = _match_category(folded_no_date, txn_type, custom_categories=custom_categories)
        matched_acc = _match_account(folded_no_date, accounts)
        acc_name = matched_acc['name'] if matched_acc else ''
        desc = _build_description(clause, category, txn_type, account_name=acc_name)
        scope = _detect_scope(folded_no_date)

        parsed_items.append({
            'type': txn_type,
            'amount': float(amount),
            'category': category,
            'description': desc,
            'scope': scope,
            'date': eff_date.isoformat(),
            'account_id': matched_acc['id'] if matched_acc else None,
            'account_name': acc_name,
            'confidence': 0.95 if has_own_verb else 0.85,
        })

    if not parsed_items:
        return {
            'mode': 'unknown',
            'items': [],
            'reply': (
                'Tutarı tam yakalayamadım. Şöyle söyleyebilir veya yazabilirsin:\n'
                '• "Bugün markette 100 TL harcadım"\n'
                '• "Bugün çekim işinden 10.000 TL kazandım"\n'
                '• "Bu ay ne kadar harcadım?"'
            ),
        }

    if len(parsed_items) == 1:
        it = parsed_items[0]
        kind_tr = 'Transfer' if it['type'] == 'transfer' else ('Gelir' if it['type'] == 'income' else 'Gider')
        reply = f"Anladım: {it['category']} · {format_tl(it['amount'])} ({kind_tr}). Kontrol edip tek tıkla kaydedebilirsin."
    else:
        total = sum(Decimal(str(it['amount'])) for it in parsed_items)
        reply = f"{len(parsed_items)} ayrı hareket anlaşıldı (Toplam {format_tl(total)}). Kontrol edip hepsini tek tıkla kaydedebilirsin."

    return {
        'mode': 'transaction',
        'items': parsed_items,
        'reply': reply,
    }
