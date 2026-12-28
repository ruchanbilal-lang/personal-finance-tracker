import math
from datetime import date, timedelta
from decimal import Decimal
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from sqlalchemy import func
from models import db, Budget, Transaction, to_money
from routes._helpers import parse_money, safe_referrer

budgets_bp = Blueprint('budgets', __name__)

_TR_MONTHS_FULL = ['', 'Ocak', 'Şubat', 'Mart', 'Nisan', 'Mayıs', 'Haziran',
                   'Temmuz', 'Ağustos', 'Eylül', 'Ekim', 'Kasım', 'Aralık']


def _shift_month(year: int, month: int, delta: int) -> date:
    total = year * 12 + (month - 1) + delta
    y, m0 = divmod(total, 12)
    return date(y, m0 + 1, 1)


def _parse_month(raw: str, today: date) -> date:
    if raw:
        try:
            y, m = map(int, raw.strip().split('-'))
            if 2000 <= y <= 2100 and 1 <= m <= 12:
                return date(y, m, 1)
        except (TypeError, ValueError):
            pass
    return today.replace(day=1)


@budgets_bp.route('/')
def list_budgets():
    uid = session['user_id']
    today = date.today()
    month_start = _parse_month(request.args.get('month', ''), today)
    next_month_start = _shift_month(month_start.year, month_start.month, 1)
    is_current = (month_start.year == today.year and month_start.month == today.month)
    month_end = today if is_current else (next_month_start - timedelta(days=1))

    month_options = [
        {
            'value': m.strftime('%Y-%m'),
            'label': f"{_TR_MONTHS_FULL[m.month]} {m.year}",
        }
        for m in (_shift_month(today.year, today.month, -i) for i in range(12))
    ]
    selected_month_value = month_start.strftime('%Y-%m')
    selected_month_label = f"{_TR_MONTHS_FULL[month_start.month]} {month_start.year}"

    budgets = Budget.query.filter_by(user_id=uid, month=month_start).order_by(Budget.category.asc()).all()

    spent_rows = db.session.query(
        Transaction.category, func.sum(Transaction.amount)
    ).filter(
        Transaction.user_id == uid,
        Transaction.type == 'expense',
        Transaction.category != 'Transfer',
        Transaction.date >= month_start,
        Transaction.date <= month_end,
    ).group_by(Transaction.category).all()
    spent_map = {cat.lower(): to_money(amt or 0) for cat, amt in spent_rows}

    budget_rows = []
    total_limit = Decimal('0.00')
    total_spent = Decimal('0.00')
    for b in budgets:
        limit_val = to_money(b.limit_amount)
        spent_val = spent_map.get(b.category.lower(), Decimal('0.00'))
        remaining = limit_val - spent_val
        percent = float(spent_val / limit_val * 100) if limit_val > 0 else 0.0
        total_limit += limit_val
        total_spent += spent_val
        budget_rows.append({
            'budget': b,
            'limit': limit_val,
            'spent': spent_val,
            'remaining': remaining,
            'percent': percent,
            'over': spent_val > limit_val,
            'warning': (not (spent_val > limit_val)) and percent >= 80.0,
        })

    prev_month = _shift_month(month_start.year, month_start.month, -1)
    has_prev_budgets = Budget.query.filter_by(user_id=uid, month=prev_month).count() > 0

    # Smart 3-month spending-based budget suggestions for unbudgeted categories
    existing_budget_cats = {b.category.lower() for b in budgets}
    hist_start = _shift_month(month_start.year, month_start.month, -3)
    hist_rows = db.session.query(
        Transaction.category,
        func.sum(Transaction.amount),
    ).filter(
        Transaction.user_id == uid,
        Transaction.type == 'expense',
        Transaction.category != 'Transfer',
        Transaction.date >= hist_start,
        Transaction.date <= month_end,
    ).group_by(Transaction.category).all()
    # Count distinct active months in the window (at least 1)
    hist_dates = db.session.query(Transaction.date).filter(
        Transaction.user_id == uid,
        Transaction.type == 'expense',
        Transaction.category != 'Transfer',
        Transaction.date >= hist_start,
        Transaction.date <= month_end,
    ).all()
    active_months = max(1, len({(d.year, d.month) for (d,) in hist_dates}))
    suggestions = []
    for cat, total_amt in hist_rows:
        if not cat or cat.lower() in existing_budget_cats:
            continue
        avg_val = to_money(to_money(total_amt) / Decimal(active_months))
        if avg_val <= 0:
            continue
        # Round up nicely to nearest 100 TL (min 100 TL)
        suggested_limit = Decimal(max(100, math.ceil(float(avg_val) / 100.0) * 100)).quantize(Decimal('0.01'))
        suggestions.append({
            'category': cat,
            'avg_spent': avg_val,
            'suggested_limit': suggested_limit,
        })
    suggestions.sort(key=lambda s: s['avg_spent'], reverse=True)
    suggestions = suggestions[:5]

    return render_template(
        'budgets.html',
        budgets=budgets,
        budget_rows=budget_rows,
        total_limit=total_limit,
        total_spent=total_spent,
        total_remaining=total_limit - total_spent,
        month_options=month_options,
        selected_month_value=selected_month_value,
        selected_month_label=selected_month_label,
        month_start_iso=month_start.isoformat(),
        month_end_iso=(next_month_start - timedelta(days=1)).isoformat(),
        has_prev_budgets=has_prev_budgets,
        suggestions=suggestions,
    )


@budgets_bp.route('/copy-previous', methods=['POST'])
def copy_previous_month():
    uid = session['user_id']
    today = date.today()
    target_month = _parse_month(request.form.get('month', ''), today)
    prev_month = _shift_month(target_month.year, target_month.month, -1)

    prev_budgets = Budget.query.filter_by(user_id=uid, month=prev_month).all()
    if not prev_budgets:
        flash('Önceki ayda kopyalanacak bütçe bulunamadı.', 'warning')
        return redirect(url_for('budgets.list_budgets', month=target_month.strftime('%Y-%m')))

    existing_cats = {
        b.category.lower()
        for b in Budget.query.filter_by(user_id=uid, month=target_month).all()
    }
    copied = 0
    for pb in prev_budgets:
        if pb.category.lower() not in existing_cats:
            db.session.add(Budget(
                user_id=uid,
                category=pb.category,
                limit_amount=pb.limit_amount,
                month=target_month,
            ))
            copied += 1
    db.session.commit()
    if copied:
        flash(f'Önceki aydan {copied} bütçe kopyalandı.', 'success')
    else:
        flash('Önceki aydaki tüm bütçe kategorileri bu ayda zaten mevcut.', 'warning')
    return redirect(url_for('budgets.list_budgets', month=target_month.strftime('%Y-%m')))


@budgets_bp.route('/add', methods=['GET', 'POST'])
def add_budget():
    today = date.today()
    default_month = _parse_month(request.args.get('month', ''), today)
    if request.method == 'POST':
        uid = session['user_id']
        category = (request.form.get('category') or '').strip()
        limit_amount = parse_money(request.form.get('limit_amount'), allow_zero=True)
        month = _parse_month(request.form.get('month', ''), today)
        if not category or limit_amount is None:
            flash('Geçerli bir kategori ve limit tutarı girin.', 'error')
            return render_template('add_budget.html', selected_month_value=month.strftime('%Y-%m')), 400
        existing = Budget.query.filter(
            Budget.user_id == uid,
            Budget.month == month,
            func.lower(Budget.category) == category.lower(),
        ).first()
        if existing is not None:
            existing.limit_amount = limit_amount
            db.session.commit()
            flash(f'"{existing.category}" bütçe limiti güncellendi.', 'success')
            return redirect(url_for('budgets.list_budgets', month=month.strftime('%Y-%m')))

        budget = Budget(user_id=uid, category=category[:50], limit_amount=limit_amount, month=month)
        db.session.add(budget)
        db.session.commit()
        flash('Bütçe başarıyla eklendi.', 'success')
        return redirect(url_for('budgets.list_budgets', month=month.strftime('%Y-%m')))
    return render_template('add_budget.html', selected_month_value=default_month.strftime('%Y-%m'))


@budgets_bp.route('/edit/<int:id>', methods=['GET', 'POST'])
def edit_budget(id):
    uid = session['user_id']
    budget = Budget.query.filter_by(id=id, user_id=uid).first()
    if budget is None:
        flash('Bütçe bulunamadı.', 'error')
        return redirect(url_for('budgets.list_budgets'))
    if request.method == 'POST':
        category = (request.form.get('category') or '').strip()
        limit_amount = parse_money(request.form.get('limit_amount'), allow_zero=True)
        if not category or limit_amount is None:
            flash('Geçerli bir kategori ve limit tutarı girin.', 'error')
            return render_template('edit_budget.html', budget=budget), 400
        dup = Budget.query.filter(
            Budget.user_id == uid,
            Budget.month == budget.month,
            Budget.id != budget.id,
            func.lower(Budget.category) == category.lower(),
        ).first()
        if dup is not None:
            flash(f'"{dup.category}" için bu ayda zaten bir bütçe tanımlı.', 'error')
            return render_template('edit_budget.html', budget=budget), 400
        budget.category = category[:50]
        budget.limit_amount = limit_amount
        db.session.commit()
        flash('Bütçe güncellendi.', 'success')
        return redirect(url_for('budgets.list_budgets', month=budget.month.strftime('%Y-%m')))
    return render_template('edit_budget.html', budget=budget)


@budgets_bp.route('/delete/<int:id>', methods=['POST'])
def delete_budget(id):
    uid = session['user_id']
    budget = Budget.query.filter_by(id=id, user_id=uid).first()
    if budget is None:
        flash('Bütçe bulunamadı.', 'error')
        return redirect(url_for('budgets.list_budgets'))
    db.session.delete(budget)
    db.session.commit()
    flash('Bütçe silindi.', 'success')
    return redirect(safe_referrer(url_for('budgets.list_budgets')))
