from datetime import date
from decimal import Decimal
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from sqlalchemy import func
from models import db, Budget, Transaction, to_money
from routes._helpers import parse_money, safe_referrer

budgets_bp = Blueprint('budgets', __name__)


@budgets_bp.route('/')
def list_budgets():
    uid = session['user_id']
    today = date.today()
    month_start = today.replace(day=1)
    budgets = Budget.query.filter_by(user_id=uid, month=month_start).order_by(Budget.category.asc()).all()

    spent_rows = db.session.query(
        Transaction.category, func.sum(Transaction.amount)
    ).filter(
        Transaction.user_id == uid,
        Transaction.type == 'expense',
        Transaction.date >= month_start,
        Transaction.date <= today,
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

    return render_template(
        'budgets.html',
        budgets=budgets,
        budget_rows=budget_rows,
        total_limit=total_limit,
        total_spent=total_spent,
        total_remaining=total_limit - total_spent,
    )


@budgets_bp.route('/add', methods=['GET', 'POST'])
def add_budget():
    if request.method == 'POST':
        uid = session['user_id']
        category = (request.form.get('category') or '').strip()
        limit_amount = parse_money(request.form.get('limit_amount'), allow_zero=True)
        if not category or limit_amount is None:
            flash('Geçerli bir kategori ve limit tutarı girin.', 'error')
            return render_template('add_budget.html'), 400
        month = date.today().replace(day=1)
        # Prevent duplicate budget for the same category in the same month: update existing instead.
        existing = Budget.query.filter(
            Budget.user_id == uid,
            Budget.month == month,
            func.lower(Budget.category) == category.lower(),
        ).first()
        if existing is not None:
            existing.limit_amount = limit_amount
            db.session.commit()
            flash(f'"{existing.category}" bütçe limiti güncellendi.', 'success')
            return redirect(url_for('budgets.list_budgets'))

        budget = Budget(user_id=uid, category=category[:50], limit_amount=limit_amount, month=month)
        db.session.add(budget)
        db.session.commit()
        flash('Bütçe başarıyla eklendi.', 'success')
        return redirect(url_for('budgets.list_budgets'))
    return render_template('add_budget.html')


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
        budget.category = category[:50]
        budget.limit_amount = limit_amount
        db.session.commit()
        flash('Bütçe güncellendi.', 'success')
        return redirect(url_for('budgets.list_budgets'))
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
