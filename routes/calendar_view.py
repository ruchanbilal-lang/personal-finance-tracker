"""Visual Monthly Financial Calendar blueprint (/calendar)."""
import calendar
from datetime import date
from decimal import Decimal
from flask import Blueprint, render_template, request, session
from models import RecurringTransaction, Transaction, UpcomingPayment, to_money
from routes.reports import _next_recurring_dates

calendar_bp = Blueprint('calendar', __name__)

_TR_MONTHS_FULL = ['', 'Ocak', 'Şubat', 'Mart', 'Nisan', 'Mayıs', 'Haziran',
                   'Temmuz', 'Ağustos', 'Eylül', 'Ekim', 'Kasım', 'Aralık']
_TR_WEEKDAYS = ['Pzt', 'Sal', 'Çar', 'Per', 'Cum', 'Cmt', 'Paz']


def _parse_ym(raw: str, today: date):
    if raw:
        try:
            y, m = map(int, raw.strip().split('-'))
            if 2000 <= y <= 2100 and 1 <= m <= 12:
                return y, m
        except (TypeError, ValueError):
            pass
    return today.year, today.month


def _shift_ym(y: int, m: int, delta: int):
    total = y * 12 + (m - 1) + delta
    ny, nm0 = divmod(total, 12)
    return ny, nm0 + 1


@calendar_bp.route('/')
def index():
    uid = session['user_id']
    today = date.today()
    year, month = _parse_ym(request.args.get('month', ''), today)

    first_day = date(year, month, 1)
    last_day = date(year, month, calendar.monthrange(year, month)[1])
    prev_y, prev_m = _shift_ym(year, month, -1)
    next_y, next_m = _shift_ym(year, month, 1)

    events_by_day = {}

    def _add(d: date, item: dict):
        events_by_day.setdefault(d, []).append(item)

    actual_income = Decimal('0.00')
    actual_expense = Decimal('0.00')
    planned_income = Decimal('0.00')
    planned_expense = Decimal('0.00')

    # 1. Realized transactions in this month
    txns = Transaction.query.filter(
        Transaction.user_id == uid,
        Transaction.date >= first_day,
        Transaction.date <= last_day,
    ).order_by(Transaction.date.asc(), Transaction.id.asc()).all()
    for t in txns:
        amt = to_money(t.amount)
        is_transfer = (t.category == 'Transfer')
        if not is_transfer:
            if t.type == 'income':
                actual_income += amt
            else:
                actual_expense += amt
        _add(t.date, {
            'kind': 'txn',
            'label': t.description or t.category,
            'category': t.category,
            'direction': 'in' if t.type == 'income' else 'out',
            'amount': amt,
            'is_transfer': is_transfer,
            'badge': 'Transfer' if is_transfer else 'Gerçekleşti',
        })

    # 2. Pending payments & debts/receivables due in this month
    pays = UpcomingPayment.query.filter(
        UpcomingPayment.user_id == uid,
        UpcomingPayment.status == 'pending',
        UpcomingPayment.due_date >= first_day,
        UpcomingPayment.due_date <= last_day,
    ).order_by(UpcomingPayment.due_date.asc()).all()
    for p in pays:
        amt = p.remaining_amount
        is_rec = (p.direction == 'receivable')
        if is_rec:
            planned_income += amt
        else:
            planned_expense += amt
        _add(p.due_date, {
            'kind': 'payment',
            'label': p.title,
            'category': p.category,
            'direction': 'in' if is_rec else 'out',
            'amount': amt,
            'badge': 'Alacak' if is_rec else ('Gecikmiş' if p.due_date < today else 'Ödeme'),
        })

    # 3. Active recurring rules scheduled inside this month
    rules = RecurringTransaction.query.filter_by(user_id=uid, active=True).all()
    for r in rules:
        amt = to_money(r.amount)
        for occ in _next_recurring_dates(r, first_day, last_day):
            if r.type == 'income':
                planned_income += amt
            else:
                planned_expense += amt
            _add(occ, {
                'kind': 'recurring',
                'label': r.name,
                'category': r.category,
                'direction': 'in' if r.type == 'income' else 'out',
                'amount': amt,
                'badge': 'Düzenli',
            })

    # Build Monday-first weeks grid
    cal = calendar.Calendar(firstweekday=0)
    weeks = []
    agenda_days = []
    for week in cal.monthdatescalendar(year, month):
        week_cells = []
        for d in week:
            day_items = events_by_day.get(d, [])
            in_month = (d.month == month)
            day_in = sum((i['amount'] for i in day_items if i['direction'] == 'in' and not i.get('is_transfer')), Decimal('0.00'))
            day_out = sum((i['amount'] for i in day_items if i['direction'] == 'out' and not i.get('is_transfer')), Decimal('0.00'))
            cell = {
                'date': d,
                'day': d.day,
                'in_month': in_month,
                'is_today': (d == today),
                'entries': day_items,
                'day_in': day_in,
                'day_out': day_out,
            }
            week_cells.append(cell)
            if in_month and day_items:
                agenda_days.append(cell)
        weeks.append(week_cells)

    return render_template(
        'calendar.html',
        year=year,
        month=month,
        month_label=f"{_TR_MONTHS_FULL[month]} {year}",
        prev_month=f"{prev_y:04d}-{prev_m:02d}",
        next_month=f"{next_y:04d}-{next_m:02d}",
        current_month=today.strftime('%Y-%m'),
        weekdays=_TR_WEEKDAYS,
        weeks=weeks,
        agenda_days=agenda_days,
        actual_income=actual_income,
        actual_expense=actual_expense,
        planned_income=planned_income,
        planned_expense=planned_expense,
    )
