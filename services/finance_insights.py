"""v1.4.0 Turkish financial insights:
  1) Positive Daily Safe-to-Spend counter ("Bugün güvenle harcayabilirsin: X ₺")
  2) Credit Card billing cycle countdown + 6-month installment load projection
  3) WhatsApp debt/receivable summary message builder
"""
from __future__ import annotations

import calendar
import urllib.parse
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional

from sqlalchemy import func

from models import Account, Budget, Transaction, UpcomingPayment, db, to_money
from routes._helpers import canonical_account_type

_TR_MONTHS_SHORT = ['', 'Oca', 'Şub', 'Mar', 'Nis', 'May', 'Haz',
                    'Tem', 'Ağu', 'Eyl', 'Eki', 'Kas', 'Ara']


def _fmt_tl(val: Decimal | float) -> str:
    return f"{float(val):,.2f}".replace(',', '_').replace('.', ',').replace('_', '.') + ' ₺'


def _shift_month(year: int, month: int, delta: int) -> date:
    total = year * 12 + (month - 1) + delta
    y, m0 = divmod(total, 12)
    return date(y, m0 + 1, 1)


def _days_until_day_of_month(target_day: Optional[int], today: date) -> Optional[int]:
    """Return days (0..31) until the next occurrence of day-of-month `target_day`."""
    if not target_day or target_day < 1 or target_day > 31:
        return None
    max_this = calendar.monthrange(today.year, today.month)[1]
    this_d = date(today.year, today.month, min(target_day, max_this))
    if this_d >= today:
        return (this_d - today).days
    next_m = _shift_month(today.year, today.month, 1)
    max_next = calendar.monthrange(next_m.year, next_m.month)[1]
    next_d = date(next_m.year, next_m.month, min(target_day, max_next))
    return (next_d - today).days


def compute_daily_safe_spend(uid: int, today: Optional[date] = None) -> Dict[str, Any]:
    """Compute a positive, guilt-free daily safe spending allowance for the rest of the month."""
    today = today or date.today()
    month_start = today.replace(day=1)
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    month_end = date(today.year, today.month, days_in_month)
    days_left = max(1, days_in_month - today.day + 1)

    today_spent = to_money(
        db.session.query(func.sum(Transaction.amount)).filter(
            Transaction.user_id == uid,
            Transaction.type == 'expense',
            Transaction.category != 'Transfer',
            Transaction.date == today,
        ).scalar() or 0
    )

    budgets = Budget.query.filter_by(user_id=uid, month=month_start).all()
    basis = 'balance'
    remaining_pool = Decimal('0.00')

    if budgets:
        basis = 'budget'
        total_limit = sum((to_money(b.limit_amount) for b in budgets), Decimal('0.00'))
        cats = [b.category for b in budgets]
        spent_before_today = to_money(
            db.session.query(func.sum(Transaction.amount)).filter(
                Transaction.user_id == uid,
                Transaction.type == 'expense',
                Transaction.category.in_(cats),
                Transaction.date >= month_start,
                Transaction.date < today,
            ).scalar() or 0
        )
        remaining_pool = max(Decimal('0.00'), total_limit - spent_before_today)
    else:
        accounts = Account.query.filter_by(user_id=uid).all()
        liquid_accounts = [
            a for a in accounts
            if canonical_account_type(a.type) != 'CreditCard'
        ]
        liquid_ids = [a.id for a in liquid_accounts]
        liquid_pos = sum(
            (to_money(a.current_balance) for a in liquid_accounts if to_money(a.current_balance) > 0),
            Decimal('0.00'),
        )
        # Only expenses deducted from liquid accounts should be added back to reconstruct start-of-day cash.
        # Credit card expenses never reduced liquid_pos, so adding them back would falsely inflate the daily quota!
        today_liquid_spent = Decimal('0.00')
        if liquid_ids:
            today_liquid_spent = to_money(
                db.session.query(func.sum(Transaction.amount)).filter(
                    Transaction.user_id == uid,
                    Transaction.account_id.in_(liquid_ids),
                    Transaction.type == 'expense',
                    Transaction.category != 'Transfer',
                    Transaction.date == today,
                ).scalar() or 0
            )
        pending_due_month = UpcomingPayment.query.filter(
            UpcomingPayment.user_id == uid,
            UpcomingPayment.status == 'pending',
            UpcomingPayment.direction != 'receivable',
            UpcomingPayment.due_date >= today,
            UpcomingPayment.due_date <= month_end,
        ).all()
        pending_sum = sum((p.remaining_amount for p in pending_due_month), Decimal('0.00'))
        remaining_pool = max(Decimal('0.00'), (liquid_pos + today_liquid_spent) - pending_sum)

    daily_allowance = to_money(remaining_pool / Decimal(days_left)) if remaining_pool > 0 else Decimal('0.00')
    today_remaining = max(Decimal('0.00'), daily_allowance - today_spent)
    on_track = (daily_allowance > 0 and today_spent <= daily_allowance) or (remaining_pool == 0 and today_spent == 0)

    if remaining_pool <= 0:
        headline = 'Bütçe veya hesap bakiyesi ekleyince günlük güvenli limitin otomatik hesaplanır.'
    elif today_spent <= daily_allowance:
        headline = f'Bugün güvenle harcayabilirsin: {_fmt_tl(today_remaining)}'
    else:
        headline = f'Bugünkü günlük payın ({_fmt_tl(daily_allowance)}) doldu — yarın yeni pay açılır.'

    return {
        'basis': basis,
        'days_left': days_left,
        'remaining_pool': float(remaining_pool),
        'daily_allowance': float(daily_allowance),
        'today_spent': float(today_spent),
        'today_remaining': float(today_remaining),
        'on_track': on_track,
        'headline': headline,
    }


def compute_cards_and_installment_load(uid: int, today: Optional[date] = None) -> Dict[str, Any]:
    """Return credit card billing countdowns + 6-month upcoming installment/bill load."""
    today = today or date.today()
    accounts = Account.query.filter_by(user_id=uid).order_by(Account.id.asc()).all()

    cards = []
    for a in accounts:
        is_card = (canonical_account_type(a.type) == 'CreditCard') or (a.credit_limit is not None and a.credit_limit > 0)
        if not is_card:
            continue
        limit = to_money(a.credit_limit or 0)
        used = abs(to_money(a.current_balance)) if to_money(a.current_balance) < 0 else Decimal('0.00')
        available = max(Decimal('0.00'), limit - used) if limit > 0 else Decimal('0.00')
        pct = round(float(used / limit * 100), 1) if limit > 0 else 0.0
        cards.append({
            'id': a.id,
            'name': a.name,
            'limit': float(limit),
            'used': float(used),
            'available': float(available),
            'pct': pct,
            'statement_day': a.statement_day,
            'due_day': a.due_day,
            'days_to_statement': _days_until_day_of_month(a.statement_day, today),
            'days_to_due': _days_until_day_of_month(a.due_day, today),
        })

    # 6-month upcoming installment & payable obligation schedule
    first_month = today.replace(day=1)
    end_horizon = _shift_month(first_month.year, first_month.month, 6)
    pending = UpcomingPayment.query.filter(
        UpcomingPayment.user_id == uid,
        UpcomingPayment.status == 'pending',
        UpcomingPayment.direction != 'receivable',
        UpcomingPayment.due_date >= first_month,
        UpcomingPayment.due_date < end_horizon,
    ).order_by(UpcomingPayment.due_date.asc()).all()

    month_buckets: Dict[str, Dict[str, Any]] = {}
    ordered_keys: List[str] = []
    for i in range(6):
        ms = _shift_month(first_month.year, first_month.month, i)
        key = ms.strftime('%Y-%m')
        ordered_keys.append(key)
        month_buckets[key] = {
            'month': key,
            'label': f"{_TR_MONTHS_SHORT[ms.month]} {ms.year}",
            'installment_total': Decimal('0.00'),
            'bills_total': Decimal('0.00'),
            'total': Decimal('0.00'),
            'count': 0,
        }

    for p in pending:
        key = p.due_date.strftime('%Y-%m')
        if key not in month_buckets:
            continue
        rem = p.remaining_amount
        if rem <= 0:
            continue
        b = month_buckets[key]
        title_low = (p.title or '').lower()
        cat_low = (p.category or '').lower()
        is_inst = ('taksit' in title_low) or ('taksit' in cat_low) or ('/' in (p.title or '') and '(' in (p.title or ''))
        if is_inst:
            b['installment_total'] += rem
        else:
            b['bills_total'] += rem
        b['total'] += rem
        b['count'] += 1

    schedule = [
        {
            'month': month_buckets[k]['month'],
            'label': month_buckets[k]['label'],
            'installment_total': float(month_buckets[k]['installment_total']),
            'bills_total': float(month_buckets[k]['bills_total']),
            'total': float(month_buckets[k]['total']),
            'count': month_buckets[k]['count'],
        }
        for k in ordered_keys
    ]
    six_month_total = sum((m['total'] for m in schedule), 0.0)
    six_month_installments = sum((m['installment_total'] for m in schedule), 0.0)

    return {
        'cards': cards,
        'schedule': schedule,
        'six_month_total': round(six_month_total, 2),
        'six_month_installments': round(six_month_installments, 2),
    }


def build_whatsapp_debt_url(payment: UpcomingPayment) -> str:
    """Build a polite Turkish WhatsApp summary link for a debt/receivable."""
    cp = (payment.counterparty or 'Merhaba').strip()
    total = _fmt_tl(payment.amount)
    paid = _fmt_tl(payment.paid_amount or 0)
    rem = _fmt_tl(payment.remaining_amount)
    due = payment.due_date.strftime('%d.%m.%Y') if payment.due_date else ''
    if payment.direction == 'receivable':
        if (payment.paid_amount or 0) > 0:
            msg = (
                f"Merhaba {cp}, \"{payment.title}\" için toplam {total} hesabımızdan "
                f"{paid} tahsil edildi, kalan tutar {rem} (vade: {due}). Bilgin olsun."
            )
        else:
            msg = (
                f"Merhaba {cp}, \"{payment.title}\" için {rem} tutarındaki hesabımızı "
                f"hatırlatmak istedim (vade: {due})."
            )
    else:
        if (payment.paid_amount or 0) > 0:
            msg = (
                f"Merhaba {cp}, \"{payment.title}\" için toplam {total} borcumdan "
                f"{paid} ödedim, kalan {rem} (vade: {due})."
            )
        else:
            msg = (
                f"Merhaba {cp}, \"{payment.title}\" için {rem} ödemem notlarımda "
                f"(vade: {due})."
            )
    return 'https://wa.me/?text=' + urllib.parse.quote(msg)
