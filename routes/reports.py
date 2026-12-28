"""Annual & Category Financial Reports blueprint (/reports, print/PDF ready)."""
from datetime import date
from decimal import Decimal
from flask import Blueprint, render_template, request, session
from sqlalchemy import func
from models import Account, Transaction, UpcomingPayment, db, to_money

reports_bp = Blueprint('reports', __name__)

_TR_MONTHS_FULL = ['', 'Ocak', 'Şubat', 'Mart', 'Nisan', 'Mayıs', 'Haziran',
                   'Temmuz', 'Ağustos', 'Eylül', 'Ekim', 'Kasım', 'Aralık']


@reports_bp.route('/')
def index():
    uid = session['user_id']
    today = date.today()
    try:
        year = int(request.args.get('year', today.year))
        if not (2000 <= year <= 2100):
            year = today.year
    except (TypeError, ValueError):
        year = today.year

    year_start = date(year, 1, 1)
    year_end = date(year, 12, 31)
    year_options = [today.year - i for i in range(5)]

    # Fetch all transactions for the selected year once (zero N+1 queries)
    txns = Transaction.query.filter(
        Transaction.user_id == uid,
        Transaction.date >= year_start,
        Transaction.date <= year_end,
    ).all()

    monthly = {m: {'income': Decimal('0.00'), 'expense': Decimal('0.00')} for m in range(1, 13)}
    cat_expenses = {}
    acct_flow = {}

    for t in txns:
        m = t.date.month
        amt = to_money(t.amount)
        is_transfer = (t.category == 'Transfer')
        if t.type == 'income':
            acct_flow.setdefault(t.account_id, {'in': Decimal('0.00'), 'out': Decimal('0.00')})['in'] += amt
            if not is_transfer:
                monthly[m]['income'] += amt
        else:
            acct_flow.setdefault(t.account_id, {'in': Decimal('0.00'), 'out': Decimal('0.00')})['out'] += amt
            if not is_transfer:
                monthly[m]['expense'] += amt
                cat_expenses[t.category] = cat_expenses.get(t.category, Decimal('0.00')) + amt

    monthly_rows = []
    annual_income = Decimal('0.00')
    annual_expense = Decimal('0.00')
    active_expense_months = 0
    for m in range(1, 13):
        inc = monthly[m]['income']
        exp = monthly[m]['expense']
        net = inc - exp
        rate = float(net / inc * 100) if inc > 0 else None
        annual_income += inc
        annual_expense += exp
        if exp > 0:
            active_expense_months += 1
        monthly_rows.append({
            'month_num': m,
            'month_name': _TR_MONTHS_FULL[m],
            'income': inc,
            'expense': exp,
            'net': net,
            'savings_rate': rate,
        })

    annual_net = annual_income - annual_expense
    annual_rate = float(annual_net / annual_income * 100) if annual_income > 0 else None

    category_rows = []
    for cat, amt in sorted(cat_expenses.items(), key=lambda kv: kv[1], reverse=True):
        pct = float(amt / annual_expense * 100) if annual_expense > 0 else 0.0
        category_rows.append({'category': cat, 'amount': amt, 'percent': pct})

    accounts = Account.query.filter_by(user_id=uid).order_by(Account.id.asc()).all()
    account_rows = []
    positive_assets = Decimal('0.00')
    negative_debt = Decimal('0.00')
    for a in accounts:
        if a.current_balance > 0:
            positive_assets += a.current_balance
        elif a.current_balance < 0:
            negative_debt += abs(a.current_balance)
        flow = acct_flow.get(a.id, {'in': Decimal('0.00'), 'out': Decimal('0.00')})
        account_rows.append({
            'account': a,
            'inflow': flow['in'],
            'outflow': flow['out'],
            'net_flow': flow['in'] - flow['out'],
        })

    # Financial Health Metrics (Emergency Runway & Debt-to-Asset Ratio)
    pending_payables = to_money(db.session.query(func.sum(UpcomingPayment.amount)).filter(
        UpcomingPayment.user_id == uid,
        UpcomingPayment.status == 'pending',
        UpcomingPayment.direction != 'receivable',
    ).scalar() or 0)
    total_liabilities = negative_debt + pending_payables
    avg_monthly_expense = (
        to_money(annual_expense / Decimal(active_expense_months))
        if active_expense_months > 0 else Decimal('0.00')
    )
    runway_months = (
        round(float(positive_assets / avg_monthly_expense), 1)
        if avg_monthly_expense > 0 else None
    )
    debt_ratio = (
        round(float(total_liabilities / positive_assets * 100), 1)
        if positive_assets > 0 else (100.0 if total_liabilities > 0 else 0.0)
    )

    return render_template(
        'reports.html',
        year=year,
        year_options=year_options,
        annual_income=annual_income,
        annual_expense=annual_expense,
        annual_net=annual_net,
        annual_rate=annual_rate,
        monthly_rows=monthly_rows,
        category_rows=category_rows,
        account_rows=account_rows,
        txn_count=len(txns),
        avg_monthly_expense=avg_monthly_expense,
        runway_months=runway_months,
        debt_ratio=debt_ratio,
        positive_assets=positive_assets,
        total_liabilities=total_liabilities,
    )
