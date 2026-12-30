"""Bank statement parser: Excel (.xlsx), CSV and text-based PDF statements.

Turkish bank exports differ wildly: header rows are often preceded by account
info lines, columns may be a single signed 'Tutar' or separate 'Borç'/'Alacak'
columns, and numbers use Turkish formatting (1.234,56). This module turns any
of those into a uniform list of dicts:

    {'date': date, 'description': str, 'amount': Decimal (>0), 'type': 'income'|'expense'}
"""
import csv
import io
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import List, Optional, Tuple

MAX_STATEMENT_ROWS = 2000
_MAX_ABS = Decimal('9999999999.99')

_TR_FOLD = str.maketrans({
    'ı': 'i', 'İ': 'i', 'I': 'i', 'ş': 's', 'Ş': 's', 'ğ': 'g', 'Ğ': 'g',
    'ü': 'u', 'Ü': 'u', 'ö': 'o', 'Ö': 'o', 'ç': 'c', 'Ç': 'c',
})


def fold(text) -> str:
    """Lowercase + fold Turkish diacritics for robust header/keyword matching."""
    return str(text or '').translate(_TR_FOLD).lower().strip()


def parse_amount_tr(raw) -> Optional[Decimal]:
    """Parse a signed money value: '1.234,56', '-450,00', '1.500', '1250.50', '450,00 TL', '(120,00)'."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float, Decimal)):
        try:
            val = Decimal(str(raw))
        except InvalidOperation:
            return None
        if not val.is_finite() or abs(val) > _MAX_ABS:
            return None
        return val.quantize(Decimal('0.01'))
    s = str(raw).strip()
    if not s:
        return None
    negative = False
    if s.startswith('(') and s.endswith(')'):
        negative = True
        s = s[1:-1]
    s = re.sub(r'(?i)\b(tl|try)\b|₺|\s', '', s)
    if s.endswith('-'):
        negative = True
        s = s[:-1]
    if s.startswith('-'):
        negative = True
        s = s[1:]
    elif s.startswith('+'):
        s = s[1:]
    if not s or not re.fullmatch(r'[\d.,]+', s):
        return None
    if '.' in s and ',' in s:
        if s.rfind(',') > s.rfind('.'):
            s = s.replace('.', '').replace(',', '.')   # 1.234,56
        else:
            s = s.replace(',', '')                     # 1,234.56
    elif ',' in s:
        if re.fullmatch(r'\d{1,3}(?:,\d{3})+', s):
            s = s.replace(',', '')                     # 1,500 (EN thousands)
        else:
            s = s.replace(',', '.')                    # 234,56
    elif re.fullmatch(r'\d{1,3}(?:\.\d{3})+', s):
        s = s.replace('.', '')                         # 1.500 (TR thousands)
    try:
        val = Decimal(s)
    except InvalidOperation:
        return None
    if not val.is_finite() or val > _MAX_ABS:
        return None
    val = val.quantize(Decimal('0.01'))
    return -val if negative else val


def parse_date_any(raw) -> Optional[date]:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    s = str(raw).strip()
    if not s:
        return None
    s = s.split(' ')[0].split('T')[0]
    for fmt in ('%d.%m.%Y', '%d/%m/%Y', '%d-%m-%Y', '%Y-%m-%d', '%Y/%m/%d', '%d.%m.%y', '%d/%m/%y'):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _classify_header(cell: str) -> Optional[str]:
    h = fold(cell)
    if not h:
        return None
    if 'bakiye' in h or 'balance' in h:
        return 'balance'
    if 'valor' in h:
        return 'value_date'
    if 'tarih' in h or h in ('date', 'islem tar.', 'tar.'):
        return 'date'
    if 'kategori' in h or h == 'category':
        return 'category'
    if h in ('tur', 'type', 'yon', 'b/a', 'borc/alacak'):
        return 'type'
    if h in ('borc', 'cikan', 'giden', 'debit', 'cikis', 'borc tutari', 'cekilen'):
        return 'debit'
    if h in ('alacak', 'gelen', 'giren', 'credit', 'giris', 'alacak tutari', 'yatan'):
        return 'credit'
    if 'tutar' in h or 'amount' in h or 'miktar' in h:
        return 'amount'
    if 'aciklama' in h or 'description' in h or 'detay' in h or h in ('islem', 'islem adi', 'karsi taraf', 'isyeri', 'magaza'):
        return 'description'
    if h in ('kisi', 'person', 'alici', 'gonderen'):
        return 'person'
    return None


def detect_header(rows: List[list]) -> Tuple[int, dict]:
    """Find the header row within the first 40 rows; return (index, {role: column_index})."""
    for idx, row in enumerate(rows[:40]):
        colmap = {}
        for ci, cell in enumerate(row):
            role = _classify_header(cell)
            if role and role not in colmap:
                colmap[role] = ci
        if 'date' not in colmap and 'value_date' in colmap:
            colmap['date'] = colmap['value_date']
        if 'date' in colmap and ({'amount', 'debit', 'credit'} & colmap.keys()):
            return idx, colmap
    return -1, {}


def extract_statement_rows(rows: List[list], card_mode: bool = False) -> List[dict]:
    """Convert raw table rows into normalized transactions.

    card_mode=True: credit card statements list spending as POSITIVE amounts
    (payments/refunds negative), so the sign convention is inverted.
    """
    header_idx, colmap = detect_header(rows)
    if header_idx < 0:
        return []

    def cell(row, role):
        ci = colmap.get(role)
        if ci is None or ci >= len(row):
            return None
        return row[ci]

    items = []
    for row in rows[header_idx + 1:]:
        if len(items) >= MAX_STATEMENT_ROWS:
            break
        if not row or all((c is None or str(c).strip() == '') for c in row):
            continue
        d = parse_date_any(cell(row, 'date'))
        if d is None:
            continue
        txn_type = None
        amount = None
        if 'debit' in colmap or 'credit' in colmap:
            debit = parse_amount_tr(cell(row, 'debit'))
            credit = parse_amount_tr(cell(row, 'credit'))
            if debit is not None and debit != 0:
                amount, txn_type = abs(debit), 'expense'
            elif credit is not None and credit != 0:
                amount, txn_type = abs(credit), 'income'
        if amount is None and 'amount' in colmap:
            signed = parse_amount_tr(cell(row, 'amount'))
            if signed is None or signed == 0:
                continue
            amount = abs(signed)
            if card_mode:
                txn_type = 'income' if signed < 0 else 'expense'
            else:
                txn_type = 'expense' if signed < 0 else 'income'
        if amount is None or amount == 0:
            continue
        raw_type = fold(cell(row, 'type'))
        if raw_type in ('gelir', 'income', 'alacak', 'a', '+', 'giris'):
            txn_type = 'income'
        elif raw_type in ('gider', 'expense', 'borc', 'b', '-', 'cikis'):
            txn_type = 'expense'
        desc = str(cell(row, 'description') or '').strip()
        cat = str(cell(row, 'category') or '').strip()
        person = str(cell(row, 'person') or '').strip()
        items.append({
            'date': d,
            'description': desc[:200],
            'amount': amount,
            'type': txn_type,
            'category': cat[:50] or None,
            'person': person[:100],
        })
    return items


def infer_statement_category(description: str, txn_type: str) -> str:
    """Infer a Turkish category name for a bank statement row."""
    from services.sms_parser import CATEGORY_TR, _MERCHANT_CATEGORY_MAP

    text = (description or '').lower()
    if txn_type == 'income':
        if 'maaş' in text or 'maas' in text:
            return 'Maaş'
        if 'iade' in text:
            return 'İade'
        return 'Gelir'
    if text:
        for cat_key, keywords in _MERCHANT_CATEGORY_MAP.items():
            for kw in keywords:
                if kw.lower() in text:
                    titled = cat_key.title()
                    return CATEGORY_TR.get(titled, titled)
    return 'Genel'


def rows_from_csv_text(text: str) -> List[list]:
    lines = text.splitlines()
    sample = '\n'.join(lines[:40])
    delimiter = ';'
    if sample.count(';') < sample.count(',') and sample.count(';') == 0:
        delimiter = ','
    if sample.count('\t') > max(sample.count(';'), sample.count(',')):
        delimiter = '\t'
    return [row for row in csv.reader(io.StringIO(text), delimiter=delimiter)]


def rows_from_xlsx(raw: bytes) -> List[list]:
    import openpyxl  # optional dependency
    wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    ws = wb.worksheets[0]
    rows = []
    for i, row in enumerate(ws.iter_rows(values_only=True)):
        if i > MAX_STATEMENT_ROWS + 60:
            break
        rows.append(['' if v is None else v for v in row])
    wb.close()
    return rows


_PDF_LINE_RE = re.compile(
    r'^\s*(\d{2}[./]\d{2}[./]\d{2,4})\s+(.+?)\s+([+-]?\d{1,3}(?:\.\d{3})*,\d{2}-?|[+-]?\d+,\d{2}-?)'
    r'(?:\s*(?:TL|TRY))?(?:\s+([+-]?\d{1,3}(?:\.\d{3})*,\d{2}|[+-]?\d+,\d{2})(?:\s*(?:TL|TRY))?)?\s*$',
    re.I,
)


def parse_pdf_statement_text(text: str, card_mode: bool = False) -> List[dict]:
    """Heuristic line parser for text-based PDF statements: 'DD.MM.YYYY  description  -1.234,56  [balance]'."""
    items = []
    prev_balance = None
    for line in (text or '').splitlines():
        if len(items) >= MAX_STATEMENT_ROWS:
            break
        m = _PDF_LINE_RE.match(line)
        if not m:
            continue
        d = parse_date_any(m.group(1))
        raw_amt = m.group(3)
        signed = parse_amount_tr(raw_amt)
        if d is None or signed is None or signed == 0:
            continue
        balance = parse_amount_tr(m.group(4)) if m.group(4) else None
        explicit_sign = raw_amt.strip().startswith(('-', '+')) or raw_amt.strip().endswith('-')
        if explicit_sign:
            if card_mode:
                txn_type = 'income' if signed < 0 else 'expense'
            else:
                txn_type = 'expense' if signed < 0 else 'income'
        elif balance is not None and prev_balance is not None:
            txn_type = 'income' if balance > prev_balance else 'expense'
        else:
            txn_type = 'expense'
        if balance is not None:
            prev_balance = balance
        items.append({
            'date': d,
            'description': m.group(2).strip()[:200],
            'amount': abs(signed),
            'type': txn_type,
            'category': None,
        })
    return items


def pdf_bytes_to_text(raw: bytes) -> str:
    for mod_name in ('pypdf', 'PyPDF2'):
        try:
            mod = __import__(mod_name)
            reader = mod.PdfReader(io.BytesIO(raw))
            return '\n'.join((page.extract_text() or '') for page in reader.pages)
        except Exception:
            continue
    return ''


def parse_statement_file(filename: str, raw: bytes, card_mode: bool = False) -> Tuple[List[dict], Optional[str]]:
    """Dispatch by extension. Returns (items, error_message)."""
    name = (filename or '').lower()
    if not raw:
        return [], 'Dosya boş.'
    try:
        if name.endswith('.xlsx') or name.endswith('.xlsm'):
            try:
                rows = rows_from_xlsx(raw)
            except ImportError:
                return [], 'Excel (.xlsx) desteği için sunucuda openpyxl kurulu olmalı. Dosyayı CSV olarak kaydedip tekrar deneyin.'
            items = extract_statement_rows(rows, card_mode=card_mode)
        elif name.endswith('.xls'):
            return [], 'Eski .xls formatı desteklenmiyor. Excel’de "Farklı Kaydet → .xlsx veya CSV" ile kaydedip yükleyin.'
        elif name.endswith('.pdf'):
            text = pdf_bytes_to_text(raw)
            if not text.strip():
                return [], 'PDF’ten metin okunamadı (taranmış/görsel PDF olabilir). Bankanızdan Excel/CSV ekstre indirmeyi deneyin.'
            items = parse_pdf_statement_text(text, card_mode=card_mode)
        else:
            text = None
            for enc in ('utf-8-sig', 'utf-8', 'cp1254', 'latin-1'):
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if not text or not text.strip():
                return [], 'Dosya okunamadı.'
            items = extract_statement_rows(rows_from_csv_text(text), card_mode=card_mode)
    except Exception:
        return [], 'Dosya işlenirken hata oluştu; formatı kontrol edin.'
    if not items:
        return [], 'Dosyada tarih ve tutar sütunu olan hareket satırı bulunamadı.'
    return items, None
