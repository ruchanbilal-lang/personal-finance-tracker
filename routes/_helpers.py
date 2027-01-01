"""Shared security & validation helpers for route blueprints."""
import hashlib
import math
import secrets
import urllib.parse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Optional, Tuple

from flask import request, session
from sqlalchemy import or_

from models import Account, ApiToken, db, to_money


_CSV_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')
_MAX_MONEY_ABS = Decimal('9999999999.99')  # Exact bound of SQL NUMERIC(12, 2)


def csv_safe_cell(value):
    """Neutralize spreadsheet formula injection in CSV string cells."""
    if value is None:
        return ''
    if isinstance(value, (int, float, Decimal)):
        return value
    text = str(value)
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return "'" + text
    return text


def parse_finite_float(value, *, allow_zero: bool = False,
                       allow_negative: bool = False) -> Optional[float]:
    """Parse a finite numeric value; return None on NaN/Inf/invalid/out-of-range."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        num = float(str(value).replace(',', '.').strip()) if isinstance(value, str) else float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    if not allow_negative and num < 0:
        return None
    if not allow_zero and num == 0:
        return None
    return num


def parse_money(value, *, allow_zero: bool = False,
                allow_negative: bool = False) -> Optional[Decimal]:
    """Parse a finite monetary amount directly into exact Decimal within NUMERIC(12, 2) bounds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        raw = value.replace(',', '.').strip()
        if not raw:
            return None
    elif isinstance(value, Decimal):
        raw = value
    elif isinstance(value, (int, float)):
        if not math.isfinite(value):
            return None
        raw = str(value)
    else:
        return None
    try:
        dec = raw if isinstance(raw, Decimal) else Decimal(raw)
    except (InvalidOperation, ValueError):
        return None
    if not dec.is_finite():
        return None
    if not allow_negative and dec < 0:
        return None
    if not allow_zero and dec == 0:
        return None
    if abs(dec) > _MAX_MONEY_ABS:
        return None
    return to_money(dec)


def format_tl(value) -> str:
    """Format a monetary amount in Turkish Lira format (e.g. 1.000,00 ₺)."""
    try:
        num = float(value if value is not None else 0)
    except (TypeError, ValueError):
        num = 0.0
    return f"{num:,.2f}".replace(',', '_').replace('.', ',').replace('_', '.') + ' ₺'


def canonical_account_type(raw: Optional[str]) -> str:
    """Normalize legacy/localized account types into canonical keys for grouping & editing."""
    clean = (raw or '').strip()
    low = clean.lower()
    if low in ('bank', 'banka', 'vadesiz', 'checking', 'savings'):
        return 'Bank'
    if low in ('cash', 'nakit', 'cüzdan', 'cuzdan'):
        return 'Cash'
    if low in ('creditcard', 'credit_card', 'credit card', 'kredi kartı', 'kredi karti', 'kart'):
        return 'CreditCard'
    if low in ('', 'other', 'diğer', 'diger'):
        return 'Other'
    return clean


def default_account(uid: int) -> Optional[Account]:
    """Return the user's explicit default account, or fall back to their first account."""
    acct = Account.query.filter_by(user_id=uid, is_default=True).order_by(Account.id.asc()).first()
    if acct is not None:
        return acct
    return Account.query.filter_by(user_id=uid).order_by(Account.id.asc()).first()


def debt_category_filter(column):
    """Match both English ('debt') and Turkish ('borç', 'borc', 'kredi', 'alacak') debt categories."""
    return or_(
        column.ilike('%debt%'),
        column.ilike('%borç%'),
        column.ilike('%borc%'),
        column.ilike('%kredi%'),
        column.ilike('%alacak%'),
    )


def safe_referrer(fallback_url: str) -> str:
    """Redirect back to referrer only when it belongs to the same host."""
    ref = request.referrer
    if not ref:
        return fallback_url
    parsed = urllib.parse.urlparse(ref)
    host = urllib.parse.urlparse(request.host_url)
    if parsed.scheme in ('http', 'https') and parsed.netloc == host.netloc:
        return ref
    return fallback_url


def generate_api_token() -> Tuple[str, str, str]:
    """Return (raw_token, sha256_hex, prefix). Store only the hash in DB."""
    raw = 'fpu_' + secrets.token_urlsafe(28)
    digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()
    return raw, digest, raw[:12]


def has_token_header() -> bool:
    """True when the request supplied Authorization or X-API-Key header."""
    return bool(request.headers.get('Authorization') or request.headers.get('X-API-Key'))


def extract_bearer_or_api_key() -> Optional[str]:
    """Extract raw API token from Authorization: Bearer ... or X-API-Key header."""
    auth = (request.headers.get('Authorization') or '').strip()
    if auth:
        if auth.lower().startswith('bearer '):
            token = auth[7:].strip()
            return token or ''
        return ''
    api_key = (request.headers.get('X-API-Key') or '').strip()
    if api_key:
        return api_key
    return None


def resolve_request_user_id() -> Tuple[Optional[int], bool]:
    """Resolve authenticated user_id from API token header or Flask session.

    CRITICAL SECURITY INVARIANT: when an Authorization or X-API-Key header is
    present, authenticate EXCLUSIVELY against ApiToken and NEVER fall back to
    session['user_id'] (prevents CSRF bypass via bogus Authorization headers).
    Returns (user_id_or_None, used_token_auth).
    """
    if has_token_header():
        raw_token = extract_bearer_or_api_key()
        if not raw_token:
            return None, True
        digest = hashlib.sha256(raw_token.encode('utf-8')).hexdigest()
        tok = ApiToken.query.filter_by(token_hash=digest, revoked=False).first()
        if tok is None:
            return None, True
        tok.last_used_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.commit()
        return tok.user_id, True
    return session.get('user_id'), False
