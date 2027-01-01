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

# Turkish BDDK credit card minimum payment regulation:
# Limit <= 50.000 TL -> 20%, Limit > 50.000 TL -> 40%
BDDK_HIGH_LIMIT_THRESHOLD = Decimal('50000.00')
BDDK_LOW_LIMIT_MIN_RATE = 20
BDDK_HIGH_LIMIT_MIN_RATE = 40


def is_credit_card_account(account: Account) -> bool:
    """Return True if an account is a credit card."""
    return canonical_account_type(getattr(account, 'type', '')) == 'CreditCard'


def effective_min_payment_rate(account: Account) -> int:
    """Return credit card minimum payment percentage (1-100): custom override or Turkish BDDK rule."""
    custom = getattr(account, 'min_payment_rate', None)
    if custom is not None:
        try:
            v = int(custom)
            if 1 <= v <= 100:
                return v
        except (TypeError, ValueError):
            pass
    limit = to_money(account.credit_limit or 0)
    if limit > BDDK_HIGH_LIMIT_THRESHOLD:
        return BDDK_HIGH_LIMIT_MIN_RATE
    return BDDK_LOW_LIMIT_MIN_RATE


def compute_card_min_payment(account: Account) -> Dict[str, Any]:
    """Return current debt, effective minimum payment rate, and estimated minimum payment for a credit card."""
    bal = to_money(account.current_balance)
    debt = abs(bal) if bal < 0 else Decimal('0.00')
    rate = effective_min_payment_rate(account)
    is_custom = getattr(account, 'min_payment_rate', None) is not None and 1 <= int(account.min_payment_rate) <= 100
    min_payment = to_money(debt * Decimal(rate) / Decimal(100)) if debt > 0 else Decimal('0.00')
    return {
        'debt': debt,
        'rate': rate,
        'is_custom_rate': is_custom,
        'min_payment': min_payment,
    }


def summarize_liquid_and_cards(accounts: List[Account]) -> Dict[str, Any]:
    """Separate liquid cash/bank balances from credit card debt and BDDK/custom minimum payments."""
    liquid_balance = Decimal('0.00')
    liquid_assets = Decimal('0.00')
    card_debt_total = Decimal('0.00')
    card_min_payment_total = Decimal('0.00')
    total_balance = Decimal('0.00')
    card_breakdown = []

    for a in accounts:
        bal = to_money(a.current_balance)
        total_balance += bal
        if is_credit_card_account(a):
            if bal < 0:
                cm = compute_card_min_payment(a)
                card_debt_total += cm['debt']
                card_min_payment_total += cm['min_payment']
                card_breakdown.append({
                    'id': a.id,
                    'name': a.name,
                    'debt': cm['debt'],
                    'rate': cm['rate'],
                    'is_custom_rate': cm['is_custom_rate'],
                    'min_payment': cm['min_payment'],
                    'due_day': a.due_day,
                    'credit_limit': to_money(a.credit_limit) if a.credit_limit else None,
                })
            elif bal > 0:
                liquid_assets += bal
        else:
            liquid_balance += bal
            if bal > 0:
                liquid_assets += bal

    cash_after_min_payment = liquid_balance - card_min_payment_total
    return {
        'liquid_balance': liquid_balance,
        'liquid_assets': liquid_assets,
        'card_debt_total': card_debt_total,
        'card_min_payment_total': card_min_payment_total,
        'cash_after_min_payment': cash_after_min_payment,
        'total_balance': total_balance,
        'has_card_debt': card_debt_total > 0,
        'cards_with_debt': card_breakdown,
    }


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
    card_min_payment_total = Decimal('0.00')
    today_effective_spent = today_spent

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
            if not is_credit_card_account(a)
        ]
        liquid_ids = [a.id for a in liquid_accounts]
        liquid_pos = sum(
            (to_money(a.current_balance) for a in liquid_accounts if to_money(a.current_balance) > 0),
            Decimal('0.00'),
        )
        # Reserve only estimated credit card minimum payments (BDDK 20%/40% or custom),
        # NOT 100% of total card debt, when computing monthly safe liquid spending.
        card_min_payment_total = summarize_liquid_and_cards(accounts)['card_min_payment_total']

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
        today_effective_spent = today_liquid_spent
        pending_due_month = UpcomingPayment.query.filter(
            UpcomingPayment.user_id == uid,
            UpcomingPayment.status == 'pending',
            UpcomingPayment.direction != 'receivable',
            UpcomingPayment.due_date >= today,
            UpcomingPayment.due_date <= month_end,
        ).all()
        pending_sum = sum((p.remaining_amount for p in pending_due_month), Decimal('0.00'))
        remaining_pool = max(
            Decimal('0.00'),
            (liquid_pos + today_liquid_spent) - pending_sum - card_min_payment_total,
        )

    daily_allowance = to_money(remaining_pool / Decimal(days_left)) if remaining_pool > 0 else Decimal('0.00')
    today_remaining = max(Decimal('0.00'), daily_allowance - today_effective_spent)
    on_track = (daily_allowance > 0 and today_effective_spent <= daily_allowance) or (remaining_pool == 0 and today_effective_spent == 0)

    if remaining_pool <= 0:
        headline = 'Bütçe veya hesap bakiyesi ekleyince günlük güvenli limitin otomatik hesaplanır.'
    elif today_effective_spent <= daily_allowance:
        headline = f'Bugün güvenle harcayabilirsin: {_fmt_tl(today_remaining)}'
    else:
        headline = f'Bugünkü günlük payın ({_fmt_tl(daily_allowance)}) doldu — yarın yeni pay açılır.'

    return {
        'basis': basis,
        'days_left': days_left,
        'remaining_pool': float(remaining_pool),
        'daily_allowance': float(daily_allowance),
        'today_spent': float(today_spent),
        'today_effective_spent': float(today_effective_spent),
        'today_remaining': float(today_remaining),
        'card_min_payment': float(card_min_payment_total),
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
        mp = compute_card_min_payment(a)
        cards.append({
            'id': a.id,
            'name': a.name,
            'limit': float(limit),
            'used': float(used),
            'available': float(available),
            'pct': pct,
            'min_payment_rate': mp['rate'],
            'is_custom_min_rate': mp['is_custom_rate'],
            'min_payment': float(mp['min_payment']),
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
