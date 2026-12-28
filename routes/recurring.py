"""Recurring monthly income & expense rules blueprint (/recurring)."""
import calendar
from datetime import date, datetime
from decimal import Decimal
from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from sqlalchemy.orm import joinedload
from models import Account, RecurringTransaction, Transaction, db
from routes._helpers import parse_money, safe_referrer

recurring_bp = Blueprint('recurring', __name__)


def _next_month_date(current: date, day_of_month: int) -> date:
    year = current.year + (1 if current.month == 12 else 0)
    month = 1 if current.month == 12 else current.month + 1
    max_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(max(1, day_of_month), max_day))


def _execute_rule(rule: RecurringTransaction, uid: int) -> bool:
    acct = Account.query.filter_by(id=rule.account_id, user_id=uid).first()
    if acct is None:
        return False
    txn = Transaction(
        user_id=uid,
        account_id=acct.id,
        type=rule.type,
        amount=rule.amount,
        category=rule.category,
        description=(rule.description or f'Düzenli işlem: {rule.name}')[:200],
        date=rule.next_run_date,
    )
    if rule.type == 'income':
        acct.current_balance += rule.amount
    else:
        acct.current_balance -= rule.amount
    rule.next_run_date = _next_month_date(rule.next_run_date, rule.day_of_month)
    db.session.add_all([txn, acct, rule])
    return True


@recurring_bp.route('/')
def list_recurring():
    uid = session['user_id']
    today = date.today()
    rules = (
        RecurringTransaction.query
        .options(joinedload(RecurringTransaction.account))
        .filter_by(user_id=uid)
        .order_by(RecurringTransaction.active.desc(), RecurringTransaction.next_run_date.asc())
        .all()
    )
    monthly_income = sum(
        (r.amount for r in rules if r.active and r.type == 'income'), Decimal('0.00')
    )
    monthly_expense = sum(
        (r.amount for r in rules if r.active and r.type == 'expense'), Decimal('0.00')
    )
    due_count = sum(1 for r in rules if r.active and r.next_run_date <= today)
    return render_template(
        'recurring.html',
        rules=rules,
        monthly_income=monthly_income,
        monthly_expense=monthly_expense,
        monthly_net=monthly_income - monthly_expense,
        due_count=due_count,
    )


@recurring_bp.route('/add', methods=['GET', 'POST'])
def add_recurring():
    uid = session['user_id']
    accounts = Account.query.filter_by(user_id=uid).order_by(
        Account.is_default.desc(), Account.id.asc()
    ).all()
    if request.method == 'POST':
        try:
            account_id = int(request.form.get('account_id') or '')
        except (TypeError, ValueError):
            flash('Geçerli bir hesap seçin.', 'error')
            return render_template('add_recurring.html', accounts=accounts), 400
        acct = Account.query.filter_by(id=account_id, user_id=uid).first()
        if acct is None:
            flash('Seçilen hesap bulunamadı veya size ait değil.', 'error')
            return render_template('add_recurring.html', accounts=accounts), 403

        name = (request.form.get('name') or '').strip()
        txn_type = request.form.get('type')
        amount = parse_money(request.form.get('amount'))
        category = (request.form.get('category') or '').strip() or 'Genel'
        description = (request.form.get('description') or '').strip()[:200] or None
        next_str = (request.form.get('next_run_date') or '').strip()
        try:
            next_run = datetime.strptime(next_str, '%Y-%m-%d').date() if next_str else date.today()
        except ValueError:
            next_run = None

        if not name or txn_type not in ('income', 'expense') or amount is None or next_run is None:
            flash('Lütfen tüm alanları geçerli şekilde doldurun.', 'error')
            return render_template('add_recurring.html', accounts=accounts), 400

        rule = RecurringTransaction(
            user_id=uid,
            account_id=acct.id,
            name=name[:100],
            type=txn_type,
            amount=amount,
            category=category[:50],
            description=description,
            day_of_month=next_run.day,
            next_run_date=next_run,
            active=True,
        )
        db.session.add(rule)
        db.session.commit()
        flash(f'"{rule.name}" düzenli işlem kuralı eklendi.', 'success')
        return redirect(url_for('recurring.list_recurring'))
    return render_template('add_recurring.html', accounts=accounts)


@recurring_bp.route('/edit/<int:id>', methods=['GET', 'POST'])
def edit_recurring(id):
    uid = session['user_id']
    rule = RecurringTransaction.query.filter_by(id=id, user_id=uid).first()
    if rule is None:
        flash('Düzenli işlem kuralı bulunamadı.', 'error')
        return redirect(url_for('recurring.list_recurring'))
    accounts = Account.query.filter_by(user_id=uid).all()
    if request.method == 'POST':
        try:
            account_id = int(request.form.get('account_id') or '')
        except (TypeError, ValueError):
            flash('Geçerli bir hesap seçin.', 'error')
            return render_template('edit_recurring.html', rule=rule, accounts=accounts), 400
        acct = Account.query.filter_by(id=account_id, user_id=uid).first()
        if acct is None:
            flash('Seçilen hesap bulunamadı veya size ait değil.', 'error')
            return render_template('edit_recurring.html', rule=rule, accounts=accounts), 403

        name = (request.form.get('name') or '').strip()
        txn_type = request.form.get('type')
        amount = parse_money(request.form.get('amount'))
        category = (request.form.get('category') or '').strip() or 'Genel'
        description = (request.form.get('description') or '').strip()[:200] or None
        next_str = (request.form.get('next_run_date') or '').strip()
        try:
            next_run = datetime.strptime(next_str, '%Y-%m-%d').date()
        except ValueError:
            next_run = None

        if not name or txn_type not in ('income', 'expense') or amount is None or next_run is None:
            flash('Lütfen tüm alanları geçerli şekilde doldurun.', 'error')
            return render_template('edit_recurring.html', rule=rule, accounts=accounts), 400

        rule.account_id = acct.id
        rule.name = name[:100]
        rule.type = txn_type
        rule.amount = amount
        rule.category = category[:50]
        rule.description = description
        rule.day_of_month = next_run.day
        rule.next_run_date = next_run
        rule.active = bool(request.form.get('active'))
        db.session.commit()
        flash('Düzenli işlem kuralı güncellendi.', 'success')
        return redirect(url_for('recurring.list_recurring'))
    return render_template('edit_recurring.html', rule=rule, accounts=accounts)


@recurring_bp.route('/run/<int:id>', methods=['POST'])
def run_one(id):
    uid = session['user_id']
    rule = RecurringTransaction.query.filter_by(id=id, user_id=uid).first()
    if rule is None:
        flash('Düzenli işlem kuralı bulunamadı.', 'error')
        return redirect(url_for('recurring.list_recurring'))
    if not _execute_rule(rule, uid):
        flash('Bağlı hesap bulunamadı.', 'error')
        return redirect(safe_referrer(url_for('recurring.list_recurring')))
    db.session.commit()
    flash(f'"{rule.name}" işlendi; sonraki tarih {rule.next_run_date.strftime("%d.%m.%Y")}.', 'success')
    return redirect(safe_referrer(url_for('recurring.list_recurring')))


@recurring_bp.route('/run-due', methods=['POST'])
def run_due():
    uid = session['user_id']
    today = date.today()
    due_rules = RecurringTransaction.query.filter(
        RecurringTransaction.user_id == uid,
        RecurringTransaction.active.is_(True),
        RecurringTransaction.next_run_date <= today,
    ).all()
    count = 0
    for rule in due_rules:
        if _execute_rule(rule, uid):
            count += 1
    db.session.commit()
    if count:
        flash(f'Vadesi gelen {count} düzenli işlem hesaplara işlendi.', 'success')
    else:
        flash('Vadesi gelmiş aktif düzenli işlem yok.', 'warning')
    return redirect(safe_referrer(url_for('recurring.list_recurring')))


@recurring_bp.route('/skip/<int:id>', methods=['POST'])
def skip_one(id):
    """Advance an active recurring rule by one month without creating a transaction."""
    uid = session['user_id']
    rule = RecurringTransaction.query.filter_by(id=id, user_id=uid).first()
    if rule is None:
        flash('Düzenli işlem kuralı bulunamadı.', 'error')
        return redirect(url_for('recurring.list_recurring'))
    rule.next_run_date = _next_month_date(rule.next_run_date, rule.day_of_month)
    db.session.commit()
    flash(f'"{rule.name}" 1 ay atlandı; yeni tarih {rule.next_run_date.strftime("%d.%m.%Y")}.', 'success')
    return redirect(safe_referrer(url_for('recurring.list_recurring')))


@recurring_bp.route('/toggle/<int:id>', methods=['POST'])
def toggle_active(id):
    uid = session['user_id']
    rule = RecurringTransaction.query.filter_by(id=id, user_id=uid).first()
    if rule is None:
        flash('Düzenli işlem kuralı bulunamadı.', 'error')
        return redirect(url_for('recurring.list_recurring'))
    rule.active = not rule.active
    db.session.commit()
    flash(f'"{rule.name}" {"aktifleştirildi" if rule.active else "duraklatıldı"}.', 'success')
    return redirect(safe_referrer(url_for('recurring.list_recurring')))


@recurring_bp.route('/delete/<int:id>', methods=['POST'])
def delete_recurring(id):
    uid = session['user_id']
    rule = RecurringTransaction.query.filter_by(id=id, user_id=uid).first()
    if rule is None:
        flash('Düzenli işlem kuralı bulunamadı.', 'error')
        return redirect(url_for('recurring.list_recurring'))
    db.session.delete(rule)
    db.session.commit()
    flash('Düzenli işlem kuralı silindi.', 'success')
    return redirect(url_for('recurring.list_recurring'))
