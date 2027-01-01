"""Bank SMS / notification message parser.

Parses Turkish bank SMS templates and returns a dict that can be used to
pre-fill a Transaction record:

    {
        "bank":      "Ziraat Bankasi",
        "amount":    1234.56,
        "date":      date(2025, 6, 1),
        "card_last4": "1234",
        "merchant":  "BIM",
        "category":  "Market",
        "account":   "VHS-1234",
        "raw":       "Ziraat Bankasi ... 1.234,56 TL ... Bim Market ..."
    }

The parser is intentionally conservative -- if it cannot identify a known
bank template it still returns a dict with `bank: None` so the caller can
decide whether to fall back to the OCR / manual flow.
"""
import re
from datetime import date
from typing import Dict, Optional
import datetime

# Turkish bank SMS templates (case-insensitive, flexible whitespace).
# Each entry: (compiled regex, bank name).  The regex may capture a named
# "merchant" group; it will NOT capture the amount -- that's done separately.
_BANK_PATTERNS = [
    (re.compile(r"ziraat\s*kat[ıiİI]l[ıiİI]m", re.I), "Ziraat Katılım"),
    (re.compile(r"ziraat\s*banka", re.I), "Ziraat Bankası"),
    (re.compile(r"garanti\s*(?:banka|bbva|g\s*?b)", re.I), "Garanti Bankası"),
    (re.compile(r"[iİıI][sşŞ]\s*banka|[iİıI][sşŞ]cep|maximum", re.I), "İş Bankası"),
    (re.compile(r"yap[ıiİI]\s*kredi", re.I), "Yapı Kredi"),
    (re.compile(r"akbank|juzdan", re.I), "Akbank"),
    (re.compile(r"halk\s*banka|halkbank", re.I), "Halkbank"),
    (re.compile(r"vak[ıiİI]f\s*kat[ıiİI]l[ıiİI]m", re.I), "Vakıf Katılım"),
    (re.compile(r"vak[ıiİI]f\s*bank", re.I), "VakıfBank"),
    (re.compile(r"qnb\s*finans|finansbank|\bqnb\b", re.I), "QNB Finansbank"),
    (re.compile(r"deniz\s*bank|mobildeniz", re.I), "DenizBank"),
    (re.compile(r"enpara", re.I), "Enpara"),
    (re.compile(r"\bteb\b|cepteteb|t[üuÜU]rk\s*ekonomi\s*bank", re.I), "TEB"),
    (re.compile(r"\bing\s*bank|\bing\b", re.I), "ING"),
    (re.compile(r"kuveyt\s*t[üuÜU]rk", re.I), "Kuveyt Türk"),
    (re.compile(r"t[üuÜU]rkiye\s*finans", re.I), "Türkiye Finans"),
    (re.compile(r"fibabanka", re.I), "Fibabanka"),
    (re.compile(r"albaraka", re.I), "Albaraka"),
    (re.compile(r"odeabank", re.I), "Odeabank"),
    (re.compile(r"papara", re.I), "Papara"),
    (re.compile(r"\bnays\b", re.I), "Nays"),
    (re.compile(r"\btosla\b", re.I), "Tosla"),
    (re.compile(r"paycell", re.I), "Paycell"),
    (re.compile(r"\bparam\b", re.I), "Param"),
    (re.compile(r"\bsipay\b", re.I), "Sipay"),
    (re.compile(r"\bhadi\b", re.I), "Hadi"),
]

# Amount regex -- captures Turkish-format numbers: 1.234,56 or 234,56 or 500
# Supports multiple thousands groups: 12.345.678,90
# The regex is deliberately greedy so "1.500" is captured as the full string
# "1.500" rather than "1" + "500".
_AMOUNT_RE = re.compile(r"\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:,\d{1,2})?|\d+")


def _to_float(num: str) -> float:
    """Parse a possibly Turkish-formatted number: 1.250,50 -> 1250.50.

    Rules:
      * "1.500"      -> 1500.0     ('.' followed by exact 3-digit groups = thousands)
      * "12.50"      -> 12.5       ('.' followed by 1-2 digits = decimal dot)
      * "1.234,56"   -> 1234.56    ('.' thousands, ',' decimal)
      * "234,56"     -> 234.56     (no '.', ',' decimal)
      * "1250"       -> 1250.0     (no separators)
    """
    s = num.strip()
    has_mixed = '.' in s and ',' in s
    has_thousands_dot = bool(re.fullmatch(r"\d{1,3}(?:\.\d{3})+", s))
    has_thousands_comma = bool(re.fullmatch(r"\d{1,3}(?:,\d{3})+", s))
    if has_mixed:
        if s.rfind(',') > s.rfind('.'):
            # Turkish format: 1.234,56 -> 1234.56
            s = s.replace('.', '').replace(',', '.')
        else:
            # English format: 1,234.56 -> 1234.56
            s = s.replace(',', '')
    elif has_thousands_dot:
        # e.g. 1.500 or 12.345.678 -> thousands separator
        s = s.replace('.', '')
    elif has_thousands_comma:
        # e.g. 1,500 -> thousands separator
        s = s.replace(',', '')
    elif ',' in s:
        # e.g. 234,56 -> 234.56
        s = s.replace(',', '.')
    return float(s)


# Common Turkish merchant/category keywords (supports both ASCII & Turkish diacritics).
_MERCHANT_CATEGORY_MAP = {
    "market": ["bim", "bİm", "a101", "sok", "şok", "migros", "carrefour", "seyir", "market", "getir", "yemeksepeti"],
    "entertainment": ["sinema", "konser", "oyun", "spotify", "netflix", "youtube"],
    "fuel": ["akaryakit", "akaryakıt", "benzin", "motorin", "petrol", "opet", "shell", "istasyon", "otomotiv"],
    "health": ["eczane", "pharmacy", "hastane", "doktor", "sağlık", "saglik"],
    "transport": ["metro", "otobus", "otobüs", "taksi", "taxi", "ulasim", "ulaşım", "bilet", "thy", "pegasus"],
    "personal": ["trendyol", "hepsiburada", "lcw", "zara", "giyim", "kozmetik"],
    "bills": ["fatura", "elektrik", "doğalgaz", "dogalgaz", "su ", "internet", "turkcell", "vodafone", "türk telekom", "abon"],
    "debt": ["taksit", "borc", "borç", "odunc", "ödünç"],
}


def _guess_category(merchant: Optional[str], bank: Optional[str], raw_message: str = "") -> str:
    # Prefer merchant text first; fall back to full message (excluding bank name so "kredi kartı" doesn't misclassify).
    for source in (merchant or "", re.sub(r"kredi\s*kart\w*", "", raw_message or "", flags=re.I)):
        text = source.lower()
        if not text:
            continue
        for category, keywords in _MERCHANT_CATEGORY_MAP.items():
            for kw in keywords:
                if kw.lower() in text:
                    return category.title()
    return "Market"


def _find_date(text: str) -> Optional[date]:
    """Extract a date (DD.MM.YYYY or YYYY-MM-DD) from the SMS body."""
    m = re.search(r"\b(\d{2})[./](\d{2})[./](\d{4})\b", text)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            pass
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    return None
def _find_last4(text: str) -> Optional[str]:
    """Find the last-4 card number -- the first 4-digit group that isn't a date."""
    current_year = datetime.date.today().year

    # Look for patterns like "Kart: 1234" or "kartiniz 1234"
    m = re.search(r"kart(?:iniz|inizi)?\s*:\s*(\d{4})\b", text, re.I)
    if m:
        return m.group(1)

    # Fallback: any 4-digit number not in a date pattern (exclude years +/-10 range)
    min_year = current_year - 10
    max_year = current_year + 10
    for m in re.finditer(r"\b(\d{4})\b", text):
        num = m.group(1)
        try:
            year_val = int(num)
            if not (min_year <= year_val <= max_year):
                return num
        except ValueError:
            return num
    return None


_CURRENCY_AMOUNT_RE = re.compile(
    r"(?:(?P<pre>\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)\s*(?:TL\b|TRY\b|₺|USD\b|EUR\b|\$|€))"
    r"|(?:(?:TL|TRY|₺|USD|EUR|\$|€)\s*(?P<post>\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?))",
    re.I,
)

# Phrases immediately preceding/labeling balance, limit, or loyalty-bonus amounts
# so we NEVER pick "Kalan limitiniz: 48.200,00 TL" or "4,50 TL bonus kazandınız"
# instead of the actual transaction amount ("185,50 TL").
_BALANCE_OR_LIMIT_PRE_RE = re.compile(
    r"(?:kalan\s*(?:kart\s*|kullan[ıiİI]labilir\s*)?(?:limit(?:iniz)?|bakiye(?:niz)?|bor[çc](?:unuz)?)|"
    r"kullan[ıiİI]labilir\s*(?:limit(?:iniz)?|bakiye(?:niz)?)|"
    r"(?:g[üuÜU]ncel|hesap|yeni|son|toplam)\s*(?:bakiye(?:niz)?|limit(?:iniz)?|bor[çc](?:unuz)?)|"
    r"d[öoÖO]nem\s*borcu|asgari\s*[öoÖO]deme|limit(?:iniz)?\s*[:=]|bakiye(?:niz)?\s*[:=])\s*[:=-]?\s*$",
    re.I,
)
_BONUS_OR_LIMIT_POST_RE = re.compile(
    r"^\s*(?:bonus|puan|chip-?para|worldpuan|maxipuan|parapuan|mil\s*puan|taksit\s*puan|"
    r"kalan\s*limit|kullan[ıiİI]labilir\s*limit|bakiye)",
    re.I,
)


def _find_amount(text: str, card_last4: Optional[str] = None) -> Optional[float]:
    """Find the transaction amount, preferring currency-tagged transaction amounts
    and excluding dates, card last-4 digits, remaining credit limits, account
    balances, and loyalty bonus/points mentions."""
    # Remove date tokens first so they can't be picked up as amounts.
    cleaned = re.sub(r"\d{2}[./]\d{2}[./]\d{4}|\d{4}-\d{2}-\d{2}", "", text)

    # 1) Prefer numbers explicitly accompanied by currency symbols/codes.
    tx_candidates = []
    fallback_currency = []
    for m in _CURRENCY_AMOUNT_RE.finditer(cleaned):
        raw = m.group("pre") or m.group("post")
        if not raw:
            continue
        try:
            val = _to_float(raw)
        except ValueError:
            continue
        if not (0 < val <= 10_000_000):
            continue
        fallback_currency.append(val)
        before_ctx = cleaned[max(0, m.start() - 55):m.start()]
        after_ctx = cleaned[m.end():min(len(cleaned), m.end() + 35)]
        if _BALANCE_OR_LIMIT_PRE_RE.search(before_ctx) or _BONUS_OR_LIMIT_POST_RE.search(after_ctx):
            continue
        tx_candidates.append(val)
    if tx_candidates:
        # First non-balance/non-bonus currency amount is the transaction itself
        return tx_candidates[0]
    if fallback_currency:
        return fallback_currency[0]

    # 2) Fallback: scan remaining numeric tokens while skipping card last-4.
    cleaned_no_card = re.sub(
        r"(?:kart(?:iniz|inizi|ınız|ınızı)?\s*[:#-]?\s*|\*+)\d{4}\b|\b\d{4}\s*(?:nolu|numaral[ıi])",
        "",
        cleaned,
        flags=re.I,
    )
    candidates = []
    for m in _AMOUNT_RE.finditer(cleaned_no_card):
        token = m.group(0)
        if card_last4 and token == card_last4:
            continue
        try:
            val = _to_float(token)
        except ValueError:
            continue
        if 0 < val <= 10_000_000:
            candidates.append(val)
    return max(candidates) if candidates else None


def _find_merchant(message: str, bank_name: Optional[str]) -> Optional[str]:
    """Extract the merchant / store name from Turkish bank SMS messages."""
    if bank_name:
        m = re.search(
            re.escape(bank_name) + r"[^.\n]*(?:mağaza|magaza|market|işyeri|isyeri|merchant)\s*:\s*"
            r"([A-Z\u00c7\u011e\u00d6\u015e\u00dc\u015ea-z\u00e7\u011f\u00ec\u00f6\u015f\u00fc0-9 ]+?)(?=\s*[.,]|\s*$|\s+kart)",
            message, re.I)
        if m:
            return m.group(1).strip()
    # Explicit colon syntax ("Mağaza: BİM", "İşyeri: MIGROS")
    m = re.search(r"(?:mağaza|magaza|işyeri|isyeri)\s*:\s*([^\n.,]+)", message, re.I)
    if m:
        return m.group(1).strip()
    # Natural Turkish phrasing: "... tarihinde MIGROS işyerinde 315,50 TL ...", "... OPET istasyonunda ...", "... BİM mağazasında ..."
    m = re.search(
        r"(?:tarihinde|tarihli|kartınızdan|kartinizdan|kartıyla|kartiyla|hesabınızdan|hesabinizdan|saatinde|,|:)\s+"
        r"([A-Z\u00c7\u011e\u0130\u00d6\u015e\u00dca-z\u00e7\u011f\u0131\u00f6\u015f\u00fc0-9&'.\- ]{2,45}?)\s+"
        r"(?:üye\s*iş\s*yerinde|uye\s*is\s*yerinde|iş\s*yerinde|is\s*yerinde|iş\s*yerinden|is\s*yerinden|"
        r"firmasında|firmasinda|firmasından|firmasindan|mağazasında|magazasinda|mağazasından|magazasindan|"
        r"şubesinde|subesinde|istasyonunda)\b",
        message,
        re.I,
    )
    if m:
        cand = re.sub(r"^\d{2}[./]\d{2}[./]\d{4}\s*(?:tarihinde\s*)?", "", m.group(1).strip(), flags=re.I).strip(" -:")
        if cand and not re.fullmatch(r"[\d.,\s]+", cand):
            return cand
    return None


# English internal category keys -> Turkish UI category names.
CATEGORY_TR = {
    "Market": "Market",
    "Entertainment": "Eğlence",
    "Fuel": "Akaryakıt",
    "Health": "Sağlık",
    "Transport": "Ulaşım",
    "Personal": "Alışveriş",
    "Bills": "Faturalar",
    "Debt": "Borç",
}

# Incoming-money phrases (credit to the user's account).
_INCOME_RE = re.compile(
    r"yatırıl|yatiril|yatırıld|gelen\s*(?:havale|eft|fast|para|transfer)|"
    r"hesabınıza\s+[^.]*?(?:gönder|aktar|yatır|gelmiş|geçti)|hesabiniza\s+[^.]*?(?:gonder|aktar|yatir|gelmis|gecti)|"
    r"\biade\b|iade\s*edil|maaş|maas\b|alacak\s*kayd|tahsil\s*edildi\s*hesabınıza|"
    r"size\s+[^.]*?gönderdi|size\s+[^.]*?gonderdi|hesabınıza\s+geçmiş|para\s*geldi",
    re.I,
)
# Outgoing-money phrases that override weak income hints.
_EXPENSE_RE = re.compile(
    r"harcama|çekil|cekil|ödeme\s*yap|odeme\s*yap|giden\s*(?:havale|eft|fast)|"
    r"gönderilen|gonderilen|borçland|borclan|alışveriş|alisveris|tahsil\s*edil|çekim|cekim",
    re.I,
)
# One-time passwords / security codes / promos are NOT transactions.
_NOISE_RE = re.compile(
    r"şifre|sifre|doğrulama\s*kod|dogrulama\s*kod|tek\s*kullanımlık|tek\s*kullanimlik|"
    r"\botp\b|onay\s*kodu|güvenlik\s*kodu|guvenlik\s*kodu|kimseyle\s*paylaşma|kimseyle\s*paylasma",
    re.I,
)


def detect_direction(message: str) -> str:
    """Return 'income' for incoming money SMS, otherwise 'expense'."""
    text = message or ""
    inc = _INCOME_RE.search(text)
    if not inc:
        return "expense"
    exp = _EXPENSE_RE.search(text)
    # 'iade' (refund) is always income even when the word 'harcama' appears nearby.
    if re.search(r"\b[iİıI]ade\b|[iİıI]ade\s*edil", text, re.I):
        return "income"
    if exp and exp.start() < inc.start():
        return "expense"
    return "income"


def is_noise_message(message: str) -> bool:
    """True for OTP / security code / verification SMS that must not be recorded."""
    return bool(_NOISE_RE.search(message or ""))


def parse_bank_sms(message: str) -> Dict:
    """Parse a Turkish bank SMS / push-notification message.

    Returns a dict with keys: bank, amount, date, card_last4, merchant,
    category (English key), category_tr (Turkish UI name), direction
    ('income'/'expense'), is_transaction, account, raw.
    """
    if not message:
        return {}

    bank_name: Optional[str] = None
    for pattern, name in _BANK_PATTERNS:
        if pattern.search(message):
            bank_name = name
            break

    noise = is_noise_message(message)
    card_last4 = None if noise else _find_last4(message)
    merchant = None if noise else _find_merchant(message, bank_name)
    amount = None if noise else _find_amount(message, card_last4=card_last4)
    direction = detect_direction(message)
    category = _guess_category(merchant, bank_name, message)
    category_tr = CATEGORY_TR.get(category, category)
    if direction == "income":
        lowered = message.lower()
        if "maaş" in lowered or "maas" in lowered:
            category_tr = "Maaş"
        elif "iade" in lowered:
            category_tr = "İade"
        else:
            category_tr = "Gelen Transfer"
    return {
        "bank": bank_name,
        "amount": amount,
        "date": _find_date(message),
        "card_last4": card_last4,
        "merchant": merchant,
        "category": category,
        "category_tr": category_tr,
        "direction": direction,
        "is_noise": noise,
        "is_transaction": bool(amount) and not noise,
        "account": "",
        "raw": message.strip()[:500],
    }


def split_sms_batch(text: str, limit: int = 200):
    """Split a pasted block of many SMS into individual messages.

    Rules: blank lines or '---' separate messages. When there are no blank
    lines but several lines each contain a TL amount, every such line is
    treated as its own SMS (continuation lines are appended to the previous one).
    """
    if not text:
        return []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    chunks = [c.strip() for c in re.split(r"\n\s*\n|\n-{3,}\n", normalized) if c.strip()]
    if len(chunks) == 1:
        lines = [ln.strip() for ln in chunks[0].split("\n") if ln.strip()]
        money_lines = [ln for ln in lines if _CURRENCY_AMOUNT_RE.search(ln)]
        if len(money_lines) >= 2:
            merged = []
            for ln in lines:
                if _CURRENCY_AMOUNT_RE.search(ln) or not merged:
                    merged.append(ln)
                else:
                    merged[-1] = merged[-1] + " " + ln
            chunks = merged
    # Drop exact duplicates inside the same paste while preserving order.
    seen = set()
    result = []
    for c in chunks:
        key = re.sub(r"\s+", " ", c.lower())
        if key in seen:
            continue
        seen.add(key)
        result.append(c)
        if len(result) >= limit:
            break
    return result