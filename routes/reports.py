"""Annual & Category Financial Reports + 30-Day Cashflow Forecast blueprint (/reports)."""
import calendar
import csv
import io
from datetime import date, timedelta
from decimal import Decimal
from flask import Blueprint, Response, render_template, request, session
from sqlalchemy import func
from models import Account, Asset, RecurringTransaction, Transaction, UpcomingPayment, db, to_money
from routes._helpers import csv_safe_cell

reports_bp = Blueprint('reports', __name__)

_TR_MONTHS_FULL = ['', 'Ocak', 'Şubat', 'Mart', 'Nisan', 'Mayıs', 'Haziran',
                   'Temmuz', 'Ağustos', 'Eylül', 'Ekim', 'Kasım', 'Aralık']


def _next_recurring_dates(rule: RecurringTransaction, start_day: date, end_day: date):
    """Return all occurrence dates for an active recurring rule inside [start_day, end_day]."""
    dates = []
    occ = rule.next_run_date
    if occ is None:
        return dates
    # Guard iteration count (covers any horizon up to 12 months safely)
    for _ in range(24):
        if occ > end_day:
            break
        if occ >= start_day:
            dates.append(occ)
        ny = occ.year + (occ.month // 12)
        nm = (occ.month % 12) + 1
        last_dom = calendar.monthrange(ny, nm)[1]
        occ = date(ny, nm, min(max(1, rule.day_of_month), last_dom))
    return dates


def compute_cashflow_forecast(uid: int, days: int = 30, today: date | None = None):
    """Project day-by-day liquid balance over the next `days` days from pending payments,
    active recurring rules, and estimated credit card minimum payments (NOT 100% of total card debt)."""
    from services.finance_insights import _days_until_day_of_month, summarize_liquid_and_cards

    today = today or date.today()
    horizon = today + timedelta(days=days)

    accounts = Account.query.filter_by(user_id=uid).all()
    liq = summarize_liquid_and_cards(accounts)
    start_balance = liq['liquid_balance']

    overdue_payables = UpcomingPayment.query.filter(
        UpcomingPayment.user_id == uid,
        UpcomingPayment.status == 'pending',
        UpcomingPayment.direction != 'receivable',
        UpcomingPayment.due_date < today,
    ).all()
    overdue_payables_total = sum((p.remaining_amount for p in overdue_payables), Decimal('0.00'))

    events = []
    # Schedule estimated monthly minimum payment for each credit card with debt
    for card in liq['cards_with_debt']:
        mp = to_money(card['min_payment'])
        if mp <= 0:
            continue
        due_offset = _days_until_day_of_month(card.get('due_day'), today)
        if due_offset is not None and due_offset <= days:
            ev_date = today + timedelta(days=due_offset)
        else:
            ev_date = today + timedelta(days=min(days, 25))
        if ev_date <= horizon:
            events.append({
                'date': ev_date,
                'title': f"{card['name']} — Tahmini Asgari Ödeme (%{card['rate']})",
                'source': 'Kredi Kartı Asgari',
                'delta': -mp,
            })

    upcoming = UpcomingPayment.query.filter(
        UpcomingPayment.user_id == uid,
        UpcomingPayment.status == 'pending',
        UpcomingPayment.due_date >= today,
        UpcomingPayment.due_date <= horizon,
    ).all()
    for p in upcoming:
        is_rec = (p.direction == 'receivable')
        amt = p.remaining_amount
        events.append({
            'date': p.due_date,
            'title': p.title,
            'source': 'Alacak' if is_rec else 'Ödeme / Borç',
            'delta': amt if is_rec else -amt,
        })

    rules = RecurringTransaction.query.filter_by(user_id=uid, active=True).all()
    for r in rules:
        amt = to_money(r.amount)
        for occ in _next_recurring_dates(r, today, horizon):
            events.append({
                'date': occ,
                'title': f"{r.name} ({r.category})",
                'source': 'Düzenli Gelir' if r.type == 'income' else 'Düzenli Gider',
                'delta': amt if r.type == 'income' else -amt,
            })

    events.sort(key=lambda e: (e['date'], 0 if e['delta'] >= 0 else 1, e['title']))

    running = start_balance
    min_balance = start_balance
    min_balance_date = today
    projected_in = Decimal('0.00')
    projected_out = Decimal('0.00')

    daily_deltas = {}
    for ev in events:
        running += ev['delta']
        ev['balance_after'] = running
        if ev['delta'] >= 0:
            projected_in += ev['delta']
        else:
            projected_out += abs(ev['delta'])
        if running < min_balance:
            min_balance = running
            min_balance_date = ev['date']
        daily_deltas[ev['date']] = daily_deltas.get(ev['date'], Decimal('0.00')) + ev['delta']

    chart_labels = []
    chart_balances = []
    cur = start_balance
    for i in range(days + 1):
        d = today + timedelta(days=i)
        cur += daily_deltas.get(d, Decimal('0.00'))
        chart_labels.append(d.strftime('%d.%m'))
        chart_balances.append(float(cur))

    return {
        'days': days,
        'start_balance': start_balance,
        'end_balance': running,
        'min_balance': min_balance,
        'min_balance_date': min_balance_date,
        'projected_in': projected_in,
        'projected_out': projected_out,
        'cash_crunch': min_balance < 0,
        'overdue_count': len(overdue_payables),
        'overdue_total': overdue_payables_total,
        'events': events,
        'chart_labels': chart_labels,
        'chart_balances': chart_balances,
    }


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
    cat_incomes = {}
    acct_flow = {}

    for t in txns:
        m = t.date.month
        amt = to_money(t.amount)
        is_transfer = (t.category == 'Transfer')
        if t.type == 'income':
            acct_flow.setdefault(t.account_id, {'in': Decimal('0.00'), 'out': Decimal('0.00')})['in'] += amt
            if not is_transfer:
                monthly[m]['income'] += amt
                cat_incomes[t.category] = cat_incomes.get(t.category, Decimal('0.00')) + amt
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

    income_category_rows = []
    for cat, amt in sorted(cat_incomes.items(), key=lambda kv: kv[1], reverse=True):
        pct = float(amt / annual_income * 100) if annual_income > 0 else 0.0
        income_category_rows.append({'category': cat, 'amount': amt, 'percent': pct})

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
    pending_payable_rows = UpcomingPayment.query.filter(
        UpcomingPayment.user_id == uid,
        UpcomingPayment.status == 'pending',
        UpcomingPayment.direction != 'receivable',
    ).all()
    pending_payables = sum((p.remaining_amount for p in pending_payable_rows), Decimal('0.00'))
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

    # Anchor Net Worth curve to live sum(current_balance) and walk backwards across months
    # so the current month always matches the exact live Toplam Bakiye shown on Dashboard.
    live_net_worth = sum((to_money(a.current_balance) for a in accounts), Decimal('0.00'))
    later_cutoff = today if year == today.year else year_end
    later_txns = Transaction.query.filter(
        Transaction.user_id == uid,
        Transaction.date > later_cutoff,
    ).all()
    later_delta = sum(
        (to_money(t.amount) if t.type == 'income' else -to_money(t.amount) for t in later_txns),
        Decimal('0.00'),
    )
    monthly_all_delta = {m: Decimal('0.00') for m in range(1, 13)}
    for t in txns:
        if year == today.year and t.date > today:
            continue
        amt = to_money(t.amount)
        monthly_all_delta[t.date.month] += amt if t.type == 'income' else -amt

    max_month = today.month if year == today.year else (0 if year > today.year else 12)
    net_worth_labels = []
    net_worth_values = []
    if max_month > 0:
        cursor_nw = live_net_worth - later_delta
        rev_vals = []
        for m in range(max_month, 0, -1):
            rev_vals.append(float(cursor_nw))
            cursor_nw -= monthly_all_delta[m]
        rev_vals.reverse()
        net_worth_labels = [_TR_MONTHS_FULL[m] for m in range(1, max_month + 1)]
        net_worth_values = rev_vals

    forecast = compute_cashflow_forecast(uid, days=30, today=today)

    # Month-over-month category comparison (current month vs previous month, Transfer excluded)
    cur_m_start = today.replace(day=1)
    prev_m_end = cur_m_start - timedelta(days=1)
    prev_m_start = prev_m_end.replace(day=1)
    mom_txns = Transaction.query.filter(
        Transaction.user_id == uid,
        Transaction.type == 'expense',
        Transaction.category != 'Transfer',
        Transaction.date >= prev_m_start,
        Transaction.date <= today,
    ).all()
    cur_cats = {}
    prev_cats = {}
    for t in mom_txns:
        amt = to_money(t.amount)
        if t.date >= cur_m_start:
            cur_cats[t.category] = cur_cats.get(t.category, Decimal('0.00')) + amt
        else:
            prev_cats[t.category] = prev_cats.get(t.category, Decimal('0.00')) + amt
    mom_category_rows = []
    for cat in set(cur_cats.keys()) | set(prev_cats.keys()):
        c_val = cur_cats.get(cat, Decimal('0.00'))
        p_val = prev_cats.get(cat, Decimal('0.00'))
        delta = c_val - p_val
        delta_pct = float((delta / p_val) * 100) if p_val > 0 else None
        mom_category_rows.append({
            'category': cat,
            'current': c_val,
            'previous': p_val,
            'delta': delta,
            'delta_pct': delta_pct,
        })
    mom_category_rows.sort(key=lambda r: (r['delta'], r['current']), reverse=True)

    # Fixed Monthly Commitments / Subscription Burden (active RecurringTransactions)
    active_rules = RecurringTransaction.query.filter_by(user_id=uid, active=True).order_by(
        RecurringTransaction.amount.desc()
    ).all()
    fixed_exp_rules = [r for r in active_rules if r.type == 'expense']
    fixed_inc_rules = [r for r in active_rules if r.type == 'income']
    fixed_expense_monthly = sum((to_money(r.amount) for r in fixed_exp_rules), Decimal('0.00'))
    fixed_income_monthly = sum((to_money(r.amount) for r in fixed_inc_rules), Decimal('0.00'))
    active_income_months = sum(1 for row in monthly_rows if row['income'] > 0)
    avg_monthly_income = (
        to_money(annual_income / Decimal(active_income_months))
        if active_income_months > 0 else Decimal('0.00')
    )
    income_basis = avg_monthly_income if avg_monthly_income > 0 else fixed_income_monthly
    fixed_ratio_pct = (
        round(float(fixed_expense_monthly / income_basis * 100), 1)
        if income_basis > 0 else None
    )
    fixed_burden = {
        'expense_count': len(fixed_exp_rules),
        'income_count': len(fixed_inc_rules),
        'monthly_expense': fixed_expense_monthly,
        'annual_expense': to_money(fixed_expense_monthly * Decimal('12')),
        'monthly_income': fixed_income_monthly,
        'income_ratio_pct': fixed_ratio_pct,
        'top_rules': fixed_exp_rules[:6],
    }

    # Portfolio total value for combined net wealth context
    portfolio_value = sum(
        (a.current_value for a in Asset.query.filter_by(user_id=uid).all()),
        Decimal('0.00'),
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
        income_category_rows=income_category_rows,
        account_rows=account_rows,
        txn_count=len(txns),
        avg_monthly_expense=avg_monthly_expense,
        runway_months=runway_months,
        debt_ratio=debt_ratio,
        positive_assets=positive_assets,
        total_liabilities=total_liabilities,
        forecast=forecast,
        net_worth_labels=net_worth_labels,
        net_worth_values=net_worth_values,
        mom_category_rows=mom_category_rows,
        mom_cur_label=f"{_TR_MONTHS_FULL[cur_m_start.month]} {cur_m_start.year}",
        mom_prev_label=f"{_TR_MONTHS_FULL[prev_m_start.month]} {prev_m_start.year}",
        fixed_burden=fixed_burden,
        portfolio_value=portfolio_value,
    )


@reports_bp.route('/export')
def export_annual_excel():
    """Export the selected year's monthly & category financial summary as Turkish Excel CSV (UTF-8 BOM + ';')."""
    uid = session['user_id']
    today = date.today()
    try:
        year = int(request.args.get('year', today.year))
        if not (2000 <= year <= 2100):
            year = today.year
    except (TypeError, ValueError):
        year = today.year

    txns = Transaction.query.filter(
        Transaction.user_id == uid,
        Transaction.date >= date(year, 1, 1),
        Transaction.date <= date(year, 12, 31),
    ).all()

    monthly = {m: {'income': Decimal('0.00'), 'expense': Decimal('0.00')} for m in range(1, 13)}
    cat_exp = {}
    cat_inc = {}
    for t in txns:
        if t.category == 'Transfer':
            continue
        amt = to_money(t.amount)
        if t.type == 'income':
            monthly[t.date.month]['income'] += amt
            cat_inc[t.category] = cat_inc.get(t.category, Decimal('0.00')) + amt
        else:
            monthly[t.date.month]['expense'] += amt
            cat_exp[t.category] = cat_exp.get(t.category, Decimal('0.00')) + amt

    def _tr_num(val):
        return f"{float(val):.2f}".replace('.', ',')

    out = io.StringIO()
    out.write('\ufeff')
    w = csv.writer(out, delimiter=';')
    w.writerow([f'{year} YILI AYLIK FINANSAL OZET'])
    w.writerow(['Ay', 'Gelir (₺)', 'Gider (₺)', 'Net Fark (₺)', 'Tasarruf Oranı (%)'])
    tot_inc = Decimal('0.00')
    tot_exp = Decimal('0.00')
    for m in range(1, 13):
        inc = monthly[m]['income']
        exp = monthly[m]['expense']
        net = inc - exp
        rate = _tr_num(float(net / inc * 100)) if inc > 0 else '-'
        tot_inc += inc
        tot_exp += exp
        w.writerow([_TR_MONTHS_FULL[m], _tr_num(inc), _tr_num(exp), _tr_num(net), rate])
    tot_net = tot_inc - tot_exp
    tot_rate = _tr_num(float(tot_net / tot_inc * 100)) if tot_inc > 0 else '-'
    w.writerow(['TOPLAM', _tr_num(tot_inc), _tr_num(tot_exp), _tr_num(tot_net), tot_rate])
    w.writerow([])

    w.writerow(['KATEGORI BAZLI GIDER DAGILIMI'])
    w.writerow(['Kategori', 'Toplam Gider (₺)', 'Pay (%)'])
    for cat, amt in sorted(cat_exp.items(), key=lambda kv: kv[1], reverse=True):
        pct = _tr_num(float(amt / tot_exp * 100)) if tot_exp > 0 else '0,00'
        w.writerow([csv_safe_cell(cat), _tr_num(amt), pct])
    w.writerow([])

    w.writerow(['YILLIK GELIR KAYNAKLARI'])
    w.writerow(['Kategori', 'Toplam Gelir (₺)', 'Pay (%)'])
    for cat, amt in sorted(cat_inc.items(), key=lambda kv: kv[1], reverse=True):
        pct = _tr_num(float(amt / tot_inc * 100)) if tot_inc > 0 else '0,00'
        w.writerow([csv_safe_cell(cat), _tr_num(amt), pct])

    return Response(
        out.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename=finans_raporu_{year}.csv'},
    )
