from datetime import date, timedelta
from decimal import Decimal
from flask import Blueprint, render_template, request, session
from sqlalchemy import func
from models import db, Account, Transaction, UpcomingPayment, Budget, to_money

dashboard_bp = Blueprint('dashboard', __name__)

_TR_MONTHS = ['', 'Oca', 'Şub', 'Mar', 'Nis', 'May', 'Haz',
              'Tem', 'Ağu', 'Eyl', 'Eki', 'Kas', 'Ara']
_TR_MONTHS_FULL = ['', 'Ocak', 'Şubat', 'Mart', 'Nisan', 'Mayıs', 'Haziran',
                   'Temmuz', 'Ağustos', 'Eylül', 'Ekim', 'Kasım', 'Aralık']


def _shift_month(year: int, month: int, delta: int) -> date:
    """Shift (year, month) by *delta* calendar months without 30-day drift."""
    total = year * 12 + (month - 1) + delta
    y, m0 = divmod(total, 12)
    return date(y, m0 + 1, 1)


def _fmt_tl_inline(amount) -> str:
    return f"{float(amount):,.2f}".replace(',', '_').replace('.', ',').replace('_', '.') + ' ₺'


def _parse_selected_month(raw: str, today: date) -> date:
    if not raw:
        return date(today.year, today.month, 1)
    try:
        parts = raw.strip().split('-')
        if len(parts) == 2:
            y, m = int(parts[0]), int(parts[1])
            if 2000 <= y <= 2100 and 1 <= m <= 12:
                return date(y, m, 1)
    except (TypeError, ValueError):
        pass
    return date(today.year, today.month, 1)


@dashboard_bp.route('/')
def dashboard():
    uid = session['user_id']
    today = date.today()
    month_start = _parse_selected_month(request.args.get('month', ''), today)
    next_month_start = _shift_month(month_start.year, month_start.month, 1)
    is_current_month = (month_start.year == today.year and month_start.month == today.month)
    month_end = today if is_current_month else (next_month_start - timedelta(days=1))

    # Build last-12-months selector options
    month_options = []
    for i in range(0, 12):
        m = _shift_month(today.year, today.month, -i)
        month_options.append({
            'value': m.strftime('%Y-%m'),
            'label': f"{_TR_MONTHS_FULL[m.month]} {m.year}",
        })
    selected_month_value = month_start.strftime('%Y-%m')
    selected_month_label = f"{_TR_MONTHS_FULL[month_start.month]} {month_start.year}"

    total_balance = to_money(db.session.query(func.sum(Account.current_balance)).filter(
        Account.user_id == uid
    ).scalar() or 0)

    income_sum = to_money(db.session.query(func.sum(Transaction.amount)).filter(
        Transaction.user_id == uid,
        Transaction.type == 'income',
        Transaction.date >= month_start,
        Transaction.date <= month_end,
    ).scalar() or 0)
    expense_sum = to_money(db.session.query(func.sum(Transaction.amount)).filter(
        Transaction.user_id == uid,
        Transaction.type == 'expense',
        Transaction.date >= month_start,
        Transaction.date <= month_end,
    ).scalar() or 0)
    net_month = income_sum - expense_sum
    savings_rate = float(net_month / income_sum * 100) if income_sum > 0 else None

    pending_payments = UpcomingPayment.query.filter_by(user_id=uid, status='pending').all()

    category_data = db.session.query(
        Transaction.category, func.sum(Transaction.amount)
    ).filter(
        Transaction.user_id == uid,
        Transaction.type == 'expense',
        Transaction.date >= month_start,
        Transaction.date <= month_end,
    ).group_by(Transaction.category).all()
    categories = [c for c, _ in category_data]
    category_amounts = [float(to_money(amt or 0)) for _, amt in category_data]

    # 6-month trend ending at the selected month
    labels = []
    balance_trend = []
    monthly_expenses = []
    for i in range(5, -1, -1):
        month = _shift_month(month_start.year, month_start.month, -i)
        next_m = _shift_month(month.year, month.month, 1)
        month_income = to_money(db.session.query(func.sum(Transaction.amount)).filter(
            Transaction.user_id == uid,
            Transaction.type == 'income',
            Transaction.date >= month,
            Transaction.date < next_m,
        ).scalar() or 0)
        month_expense = to_money(db.session.query(func.sum(Transaction.amount)).filter(
            Transaction.user_id == uid,
            Transaction.type == 'expense',
            Transaction.date >= month,
            Transaction.date < next_m,
        ).scalar() or 0)
        balance_trend.append(float(month_income - month_expense))
        monthly_expenses.append(float(month_expense))
        labels.append(f"{_TR_MONTHS[month.month]} {month.year}")

    budgets = Budget.query.filter_by(user_id=uid, month=month_start).all()
    budget_info = []
    over_budget_alerts = []
    for b in budgets:
        spent = to_money(db.session.query(func.sum(Transaction.amount)).filter(
            Transaction.user_id == uid,
            Transaction.type == 'expense',
            Transaction.category == b.category,
            Transaction.date >= month_start,
            Transaction.date <= month_end,
        ).scalar() or 0)
        limit_val = to_money(b.limit_amount)
        percent = float(spent / limit_val * 100) if limit_val else 0.0
        budget_info.append({
            'category': b.category,
            'limit': float(limit_val),
            'spent': float(spent),
            'percent': percent,
            'over': percent > 100,
        })
        if percent > 100:
            over_budget_alerts.append({
                'category': b.category,
                'limit': float(limit_val),
                'spent': float(spent),
                'over_by': float(spent - limit_val),
            })

    # Upcoming & overdue payments (within 5 days)
    days_max = today + timedelta(days=5)
    due_soon = (
        UpcomingPayment.query
        .filter(
            UpcomingPayment.user_id == uid,
            UpcomingPayment.status == 'pending',
            UpcomingPayment.due_date <= days_max,
        )
        .order_by(UpcomingPayment.due_date.asc())
        .all()
    )
    overdue_items = [p for p in due_soon if p.due_date < today]

    # Actionable Turkish insights (preserving month-over-month comparisons)
    prev_month_end = month_start - timedelta(days=1)
    prev_month_start = date(prev_month_end.year, prev_month_end.month, 1)
    this_month_data = db.session.query(
        Transaction.category, func.sum(Transaction.amount)
    ).filter(
        Transaction.user_id == uid,
        Transaction.type == 'expense',
        Transaction.date >= month_start,
        Transaction.date <= month_end,
    ).group_by(Transaction.category).all()
    prev_month_data = db.session.query(
        Transaction.category, func.sum(Transaction.amount)
    ).filter(
        Transaction.user_id == uid,
        Transaction.type == 'expense',
        Transaction.date >= prev_month_start,
        Transaction.date <= prev_month_end,
    ).group_by(Transaction.category).all()
    this_dict = {c: to_money(amt or 0) for c, amt in this_month_data}
    prev_dict = {c: to_money(amt or 0) for c, amt in prev_month_data}

    insights = []
    if overdue_items:
        overdue_sum = sum((p.amount for p in overdue_items), Decimal('0.00'))
        insights.append(
            f"Vadesi geçmiş {len(overdue_items)} adet bekleyen kaydınız var (toplam {_fmt_tl_inline(overdue_sum)})."
        )
    if income_sum > 0:
        if net_month >= 0:
            insights.append(
                f"Bu dönem gelirinizin %{savings_rate:.0f}'ini ({_fmt_tl_inline(net_month)}) korudunuz."
            )
        else:
            insights.append(
                f"Bu dönem giderleriniz gelirinizi {_fmt_tl_inline(abs(net_month))} aştı."
            )
    if this_dict and expense_sum > 0:
        top_cat, top_amt = max(this_dict.items(), key=lambda kv: kv[1])
        share_pct = float(top_amt / expense_sum * 100)
        insights.append(
            f"En yüksek harcama kalemi '{top_cat}': {_fmt_tl_inline(top_amt)} (toplam giderin %{share_pct:.0f}'i)."
        )

    mom_added = False
    for cat, this_amt in this_dict.items():
        prev_amt = prev_dict.get(cat, to_money(0))
        if prev_amt == 0:
            if this_amt > 0:
                insights.append(f"Bu ay '{cat}' kategorisinde yeni harcama tespit edildi: {_fmt_tl_inline(this_amt)}.")
                mom_added = True
        else:
            diff_pct = float((this_amt - prev_amt) / prev_amt * 100)
            if diff_pct > 10:
                insights.append(f"{cat.capitalize()} harcamaları geçen aya göre %{diff_pct:.0f} arttı. Harcamalarınızı gözden geçirmeniz önerilir.")
                mom_added = True
            elif diff_pct < -10:
                insights.append(f"{cat.capitalize()} harcamaları geçen aya göre %{abs(diff_pct):.0f} azaldı. Harcama yönetiminiz iyi gidiyor!")
                mom_added = True
    if not mom_added:
        insights.append('Harcamalarınız geçen aya göre dengeli seyrediyor.')

    # Recent 5 transactions for quick glance
    recent_transactions = (
        Transaction.query
        .filter_by(user_id=uid)
        .order_by(Transaction.date.desc(), Transaction.id.desc())
        .limit(5)
        .all()
    )
    has_multiple_accounts = Account.query.filter_by(user_id=uid).count() >= 2

    return render_template(
        'dashboard.html',
        total_balance=total_balance,
        income_sum=income_sum,
        expense_sum=expense_sum,
        net_month=net_month,
        savings_rate=savings_rate,
        pending_payments=pending_payments,
        categories=categories,
        amounts=category_amounts,
        trend_labels=labels,
        trend_data=balance_trend,
        monthly_expenses=monthly_expenses,
        budget_info=budget_info,
        insights=insights,
        due_soon=due_soon,
        over_budget_alerts=over_budget_alerts,
        recent_transactions=recent_transactions,
        has_multiple_accounts=has_multiple_accounts,
        month_options=month_options,
        selected_month_value=selected_month_value,
        selected_month_label=selected_month_label,
        is_current_month=is_current_month,
    )
