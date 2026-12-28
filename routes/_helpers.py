"""Shared security & validation helpers for route blueprints."""
import math
import urllib.parse
from decimal import Decimal
from typing import Optional

from flask import request
from sqlalchemy import or_

from models import Account, to_money


_CSV_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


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
    """Parse a finite monetary amount into an exact 2-decimal-place Decimal."""
    num = parse_finite_float(value, allow_zero=allow_zero, allow_negative=allow_negative)
    if num is None:
        return None
    return to_money(num)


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
