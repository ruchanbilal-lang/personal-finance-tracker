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
    (re.compile(r"ziraat\s*banka", re.I), "Ziraat Bankası"),
    (re.compile(r"garanti\s*(?:banka|bbva|g\s*?b)", re.I), "Garanti Bankası"),
    (re.compile(r"iş\s*banka|is\s*banka", re.I), "İş Bankası"),
    (re.compile(r"yapı\s*kredi|yapi\s*kredi", re.I), "Yapı Kredi"),
    (re.compile(r"akbank", re.I), "Akbank"),
    (re.compile(r"halk\s*banka|halkbank", re.I), "Halkbank"),
    (re.compile(r"vakıf\s*bank|vakif\s*bank", re.I), "VakıfBank"),
    (re.compile(r"qnb\s*finans|finansbank", re.I), "QNB Finansbank"),
    (re.compile(r"deniz\s*bank", re.I), "DenizBank"),
    (re.compile(r"enpara", re.I), "Enpara"),
    (re.compile(r"\bteb\b|türk\s*ekonomi\s*bank", re.I), "TEB"),
    (re.compile(r"\bing\s*bank|\bing\b", re.I), "ING"),
    (re.compile(r"kuveyt\s*türk|kuveyt\s*turk", re.I), "Kuveyt Türk"),
    (re.compile(r"papara", re.I), "Papara"),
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
    if has_mixed:
        # e.g. 1.234,56 -> 1234.56
        s = s.replace('.', '').replace(',', '.')
    elif has_thousands_dot:
        # e.g. 1.500 or 12.345.678 -> thousands separator
        s = s.replace('.', '')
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
    r"(?:(?P<pre>\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)\s*(?:TL\b|TRY\b|₺))"
    r"|(?:(?:TL|TRY|₺)\s*(?P<post>\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?))",
    re.I,
)


def _find_amount(text: str, card_last4: Optional[str] = None) -> Optional[float]:
    """Find the transaction amount, preferring currency-tagged numbers and
    excluding dates and card last-4 digits."""
    # Remove date tokens first so they can't be picked up as amounts.
    cleaned = re.sub(r"\d{2}[./]\d{2}[./]\d{4}|\d{4}-\d{2}-\d{2}", "", text)

    # 1) Prefer numbers explicitly accompanied by TL / TRY / ₺.
    currency_candidates = []
    for m in _CURRENCY_AMOUNT_RE.finditer(cleaned):
        raw = m.group("pre") or m.group("post")
        if not raw:
            continue
        try:
            val = _to_float(raw)
        except ValueError:
            continue
        if 0 < val <= 10_000_000:
            currency_candidates.append(val)
    if currency_candidates:
        return max(currency_candidates)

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
    """Extract the merchant / store name that follows the bank mention."""
    if bank_name:
        m = re.search(
            re.escape(bank_name) + r"[^.\n]*(?:mağaza|magaza|market|işyeri|isyeri|merchant)\s*:\s*"
            r"([A-Z\u00c7\u011e\u00d6\u015e\u00dc\u015ea-z\u00e7\u011f\u00ec\u00f6\u015f\u00fc0-9 ]+?)(?=\s*[.,]|\s*$|\s+kart)",
            message, re.I)
        if m:
            return m.group(1).strip()
    # Look for the last named entity before "TL" or at end of line
    m = re.search(r"mağaza\s*:\s*([^\n.,]+)", message, re.I)
    if m:
        return m.group(1).strip()
    return None


def parse_bank_sms(message: str) -> Dict:
    """Parse a Turkish bank SMS / push-notification message.

    Returns a dict with keys: bank, amount, date, card_last4, merchant,
    category, account, raw.  All non-matching fields are None / empty.
    """
    if not message:
        return {}

    bank_name: Optional[str] = None
    for pattern, name in _BANK_PATTERNS:
        if pattern.search(message):
            bank_name = name
            break

    card_last4 = _find_last4(message)
    merchant = _find_merchant(message, bank_name)
    return {
        "bank": bank_name,
        "amount": _find_amount(message, card_last4=card_last4),
        "date": _find_date(message),
        "card_last4": card_last4,
        "merchant": merchant,
        "category": _guess_category(merchant, bank_name, message),
        "account": "",
        "raw": message.strip()[:500],
    }