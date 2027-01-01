import calendar
from datetime import date, timedelta
from decimal import Decimal
from flask import Blueprint, render_template, request, session
from sqlalchemy import func
from sqlalchemy.orm import joinedload
from models import db, Account, Transaction, UpcomingPayment, Budget, SavingsGoal, RecurringTransaction, to_money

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


def _tr_pct_acc(n: int) -> str:
    """Turkish accusative suffix for percentage integers (e.g. %52'sini, %60'ını, %80'ini)."""
    n = abs(int(round(n)))
    last = n % 10
    if last == 0:
        tens = (n // 10) % 10
        if tens in (1, 3, 4, 6, 9):
            return f"%{n}'ını" if tens in (4, 6, 9) else f"%{n}'unu"
        if tens in (2, 5, 7, 8):
            return f"%{n}'sini" if tens in (2, 5) else f"%{n}'ini"
        return f"%{n}'ünü"  # 0 or 100 (yüzünü)
    if last in (2, 7):
        return f"%{n}'sini"
    if last == 6:
        return f"%{n}'sını"
    if last in (1, 5, 8):
        return f"%{n}'ini"
    if last in (3, 4):
        return f"%{n}'ünü"
    return f"%{n}'unu"  # 9


def _tr_pct_poss(n: int) -> str:
    """Turkish possessive suffix for percentage integers (e.g. %71'i, %52'si, %60'ı)."""
    n = abs(int(round(n)))
    last = n % 10
    if last == 0:
        tens = (n // 10) % 10
        if tens in (4, 6, 9):
            return f"%{n}'ı"
        if tens in (1, 3):
            return f"%{n}'u"
        if tens in (2, 5):
            return f"%{n}'si"
        if tens in (7, 8):
            return f"%{n}'i"
        return f"%{n}'ü"
    if last in (2, 7):
        return f"%{n}'si"
    if last == 6:
        return f"%{n}'sı"
    if last in (1, 5, 8):
        return f"%{n}'i"
    if last in (3, 4):
        return f"%{n}'ü"
    return f"%{n}'u"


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

    from services.finance_insights import is_credit_card_account, summarize_liquid_and_cards
    all_accounts = Account.query.filter_by(user_id=uid).all()
    liquid_summary = summarize_liquid_and_cards(all_accounts)
    total_balance = liquid_summary['total_balance']
    card_account_ids = [a.id for a in all_accounts if is_credit_card_account(a)]

    income_sum = to_money(db.session.query(func.sum(Transaction.amount)).filter(
        Transaction.user_id == uid,
        Transaction.type == 'income',
        Transaction.category != 'Transfer',
        Transaction.date >= month_start,
        Transaction.date <= month_end,
    ).scalar() or 0)
    expense_sum = to_money(db.session.query(func.sum(Transaction.amount)).filter(
        Transaction.user_id == uid,
        Transaction.type == 'expense',
        Transaction.category != 'Transfer',
        Transaction.date >= month_start,
        Transaction.date <= month_end,
    ).scalar() or 0)
    card_expense_sum = Decimal('0.00')
    if card_account_ids:
        card_expense_sum = to_money(db.session.query(func.sum(Transaction.amount)).filter(
            Transaction.user_id == uid,
            Transaction.account_id.in_(card_account_ids),
            Transaction.type == 'expense',
            Transaction.category != 'Transfer',
            Transaction.date >= month_start,
            Transaction.date <= month_end,
        ).scalar() or 0)
    cash_expense_sum = max(Decimal('0.00'), expense_sum - card_expense_sum)
    net_month = income_sum - expense_sum
    savings_rate = float(net_month / income_sum * 100) if income_sum > 0 else None
    cash_flow_after_min = income_sum - cash_expense_sum - liquid_summary['card_min_payment_total']

    pending_payments = UpcomingPayment.query.filter_by(user_id=uid, status='pending').all()
    pending_payables_count = sum(1 for p in pending_payments if p.direction != 'receivable')
    pending_receivables_count = sum(1 for p in pending_payments if p.direction == 'receivable')

    category_data = db.session.query(
        Transaction.category, func.sum(Transaction.amount)
    ).filter(
        Transaction.user_id == uid,
        Transaction.type == 'expense',
        Transaction.category != 'Transfer',
        Transaction.date >= month_start,
        Transaction.date <= month_end,
    ).group_by(Transaction.category).all()
    categories = [c for c, _ in category_data]
    category_amounts = [float(to_money(amt or 0)) for _, amt in category_data]

    # 6-month trend ending at the selected month (excluding inter-account transfers)
    labels = []
    balance_trend = []
    monthly_expenses = []
    for i in range(5, -1, -1):
        month = _shift_month(month_start.year, month_start.month, -i)
        next_m = _shift_month(month.year, month.month, 1)
        month_income = to_money(db.session.query(func.sum(Transaction.amount)).filter(
            Transaction.user_id == uid,
            Transaction.type == 'income',
            Transaction.category != 'Transfer',
            Transaction.date >= month,
            Transaction.date < next_m,
        ).scalar() or 0)
        month_expense = to_money(db.session.query(func.sum(Transaction.amount)).filter(
            Transaction.user_id == uid,
            Transaction.type == 'expense',
            Transaction.category != 'Transfer',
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
        Transaction.category != 'Transfer',
        Transaction.date >= month_start,
        Transaction.date <= month_end,
    ).group_by(Transaction.category).all()
    prev_month_data = db.session.query(
        Transaction.category, func.sum(Transaction.amount)
    ).filter(
        Transaction.user_id == uid,
        Transaction.type == 'expense',
        Transaction.category != 'Transfer',
        Transaction.date >= prev_month_start,
        Transaction.date <= prev_month_end,
    ).group_by(Transaction.category).all()
    this_dict = {c: to_money(amt or 0) for c, amt in this_month_data}
    prev_dict = {c: to_money(amt or 0) for c, amt in prev_month_data}

    prev_month_total_expense = sum(prev_dict.values(), Decimal('0.00'))
    prev_month_total_income = to_money(db.session.query(func.sum(Transaction.amount)).filter(
        Transaction.user_id == uid,
        Transaction.type == 'income',
        Transaction.category != 'Transfer',
        Transaction.date >= prev_month_start,
        Transaction.date <= prev_month_end,
    ).scalar() or 0)
    income_delta_pct = (
        float((income_sum - prev_month_total_income) / prev_month_total_income * 100)
        if prev_month_total_income > 0 else None
    )
    expense_delta_pct = (
        float((expense_sum - prev_month_total_expense) / prev_month_total_expense * 100)
        if prev_month_total_expense > 0 else None
    )

    # Current-month spending pace & end-of-month projection
    # Use liquid cash/bank spending when credit card spending exists so a large card debt entry
    # doesn't falsely project 31x daily cash burn against monthly salary.
    spending_pace = None
    pace_basis_expense = cash_expense_sum if (card_expense_sum > 0 and liquid_summary['has_card_debt']) else expense_sum
    if is_current_month and pace_basis_expense > 0:
        days_in_month = calendar.monthrange(today.year, today.month)[1]
        days_elapsed = max(1, today.day)
        daily_avg = to_money(pace_basis_expense / Decimal(days_elapsed))
        projected_eom = to_money(daily_avg * Decimal(days_in_month))
        vs_prev_pct = (
            float((projected_eom - prev_month_total_expense) / prev_month_total_expense * 100)
            if prev_month_total_expense > 0 else None
        )
        spending_pace = {
            'days_elapsed': days_elapsed,
            'days_in_month': days_in_month,
            'days_remaining': days_in_month - days_elapsed,
            'month_progress_pct': round(days_elapsed / days_in_month * 100, 1),
            'daily_avg': daily_avg,
            'projected_eom': projected_eom,
            'prev_month_expense': prev_month_total_expense,
            'vs_prev_pct': vs_prev_pct,
            'exceeds_income': (income_sum > 0 and (projected_eom + liquid_summary['card_min_payment_total']) > income_sum),
        }

    insights = []
    if overdue_items:
        overdue_sum = sum((p.remaining_amount for p in overdue_items), Decimal('0.00'))
        insights.append(
            f"Vadesi geçmiş {len(overdue_items)} adet bekleyen kaydınız var (toplam {_fmt_tl_inline(overdue_sum)})."
        )
    if income_sum > 0:
        if liquid_summary['has_card_debt'] and card_expense_sum > 0 and net_month < 0:
            if cash_flow_after_min >= 0:
                insights.append(
                    f"Kredi kartı borcunuz {_fmt_tl_inline(liquid_summary['card_debt_total'])} "
                    f"(tahmini asgari ödeme: {_fmt_tl_inline(liquid_summary['card_min_payment_total'])}). "
                    f"Nakit harcama ve kart asgarisi düşülünce bu dönem gelirinizden {_fmt_tl_inline(cash_flow_after_min)} kalıyor."
                )
            else:
                insights.append(
                    f"Nakit harcama ({_fmt_tl_inline(cash_expense_sum)}) ve tahmini kart asgari ödemesi "
                    f"({_fmt_tl_inline(liquid_summary['card_min_payment_total'])}) toplamı dönem gelirinizi "
                    f"{_fmt_tl_inline(abs(cash_flow_after_min))} aşıyor."
                )
        elif net_month >= 0:
            insights.append(
                f"Bu dönem gelirinizin {_tr_pct_acc(savings_rate)} ({_fmt_tl_inline(net_month)}) korudunuz."
            )
        else:
            insights.append(
                f"Bu dönem giderleriniz gelirinizi {_fmt_tl_inline(abs(net_month))} aştı."
            )
    if this_dict and expense_sum > 0:
        top_cat, top_amt = max(this_dict.items(), key=lambda kv: kv[1])
        share_pct = float(top_amt / expense_sum * 100)
        insights.append(
            f"En yüksek harcama kalemi '{top_cat}': {_fmt_tl_inline(top_amt)} (toplam giderin {_tr_pct_poss(share_pct)})."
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

    # Recent 5 transactions (eager-loaded account, zero N+1)
    recent_transactions = (
        Transaction.query
        .options(joinedload(Transaction.account))
        .filter_by(user_id=uid)
        .order_by(Transaction.date.desc(), Transaction.id.desc())
        .limit(5)
        .all()
    )
    active_goals = (
        SavingsGoal.query
        .filter_by(user_id=uid)
        .order_by(SavingsGoal.id.desc())
        .limit(3)
        .all()
    )
    goals_summary = []
    for g in active_goals:
        pct = float(g.current_amount / g.target_amount * 100) if g.target_amount > 0 else 0.0
        goals_summary.append({
            'id': g.id,
            'name': g.name,
            'current': g.current_amount,
            'target': g.target_amount,
            'percent': pct,
            'completed': g.current_amount >= g.target_amount and g.target_amount > 0,
        })
    accounts_count = Account.query.filter_by(user_id=uid).count()
    has_multiple_accounts = accounts_count >= 2
    due_recurring_count = RecurringTransaction.query.filter(
        RecurringTransaction.user_id == uid,
        RecurringTransaction.active.is_(True),
        RecurringTransaction.next_run_date <= today,
    ).count()

    from routes.reports import compute_cashflow_forecast
    from routes.assets import compute_portfolio_summary
    from services.finance_insights import (
        compute_cards_and_installment_load,
        compute_daily_safe_spend,
    )
    cashflow_forecast = compute_cashflow_forecast(uid, days=30, today=today)
    cashflow_alert = cashflow_forecast if cashflow_forecast['cash_crunch'] else None
    portfolio_summary = compute_portfolio_summary(uid)
    daily_safe_spend = compute_daily_safe_spend(uid, today=today)
    cards_summary = compute_cards_and_installment_load(uid, today=today)

    return render_template(
        'dashboard.html',
        total_balance=total_balance,
        liquid_summary=liquid_summary,
        income_sum=income_sum,
        expense_sum=expense_sum,
        cash_expense_sum=cash_expense_sum,
        card_expense_sum=card_expense_sum,
        cash_flow_after_min=cash_flow_after_min,
        net_month=net_month,
        savings_rate=savings_rate,
        income_delta_pct=income_delta_pct,
        expense_delta_pct=expense_delta_pct,
        pending_payments=pending_payments,
        pending_payables_count=pending_payables_count,
        pending_receivables_count=pending_receivables_count,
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
        goals_summary=goals_summary,
        accounts_count=accounts_count,
        has_multiple_accounts=has_multiple_accounts,
        due_recurring_count=due_recurring_count,
        cashflow_alert=cashflow_alert,
        spending_pace=spending_pace,
        portfolio_summary=portfolio_summary,
        daily_safe_spend=daily_safe_spend,
        cards_summary=cards_summary,
        month_options=month_options,
        selected_month_value=selected_month_value,
        selected_month_label=selected_month_label,
        is_current_month=is_current_month,
    )
