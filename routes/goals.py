"""Savings Goals (Birikim Kumbaraları) blueprint (/goals)."""
import math
from datetime import date, datetime
from decimal import Decimal
from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from models import Account, SavingsGoal, Transaction, db, to_money
from routes._helpers import parse_money, safe_referrer

goals_bp = Blueprint('goals', __name__)


def _months_until(target_date: date, today: date) -> int:
    if target_date <= today:
        return 0
    days = (target_date - today).days
    return max(1, math.ceil(days / 30.0))


@goals_bp.route('/')
def list_goals():
    uid = session['user_id']
    today = date.today()
    goals = SavingsGoal.query.filter_by(user_id=uid).order_by(SavingsGoal.id.desc()).all()
    accounts = Account.query.filter_by(user_id=uid).order_by(
        Account.is_default.desc(), Account.id.asc()
    ).all()

    goal_cards = []
    total_target = Decimal('0.00')
    total_saved = Decimal('0.00')
    for g in goals:
        target = to_money(g.target_amount)
        current = to_money(g.current_amount)
        remaining = max(Decimal('0.00'), target - current)
        percent = float(current / target * 100) if target > 0 else 0.0
        completed = current >= target and target > 0
        monthly_needed = None
        if not completed and g.target_date:
            m = _months_until(g.target_date, today)
            if m > 0:
                monthly_needed = to_money(remaining / Decimal(m))
        total_target += target
        total_saved += current
        goal_cards.append({
            'goal': g,
            'target': target,
            'current': current,
            'remaining': remaining,
            'percent': percent,
            'completed': completed,
            'monthly_needed': monthly_needed,
        })

    overall_pct = float(total_saved / total_target * 100) if total_target > 0 else 0.0
    return render_template(
        'goals.html',
        goal_cards=goal_cards,
        accounts=accounts,
        total_target=total_target,
        total_saved=total_saved,
        overall_pct=overall_pct,
    )


@goals_bp.route('/add', methods=['GET', 'POST'])
def add_goal():
    if request.method == 'POST':
        uid = session['user_id']
        name = (request.form.get('name') or '').strip()
        target_amount = parse_money(request.form.get('target_amount'))
        current_amount = parse_money(request.form.get('current_amount') or '0', allow_zero=True)
        category = (request.form.get('category') or '').strip() or 'Birikim'
        date_str = (request.form.get('target_date') or '').strip()
        target_date = None
        if date_str:
            try:
                target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                flash('Geçersiz hedef tarihi.', 'error')
                return render_template('add_goal.html'), 400
        if not name or target_amount is None or current_amount is None:
            flash('Hedef adı ve geçerli tutarlar zorunludur.', 'error')
            return render_template('add_goal.html'), 400

        goal = SavingsGoal(
            user_id=uid,
            name=name[:100],
            target_amount=target_amount,
            current_amount=current_amount,
            target_date=target_date,
            category=category[:50],
        )
        db.session.add(goal)
        db.session.commit()
        flash(f'"{goal.name}" birikim hedefi oluşturuldu.', 'success')
        return redirect(url_for('goals.list_goals'))
    return render_template('add_goal.html')


@goals_bp.route('/edit/<int:id>', methods=['GET', 'POST'])
def edit_goal(id):
    uid = session['user_id']
    goal = SavingsGoal.query.filter_by(id=id, user_id=uid).first()
    if goal is None:
        flash('Hedef bulunamadı.', 'error')
        return redirect(url_for('goals.list_goals'))
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()
        target_amount = parse_money(request.form.get('target_amount'))
        current_amount = parse_money(request.form.get('current_amount') or '0', allow_zero=True)
        category = (request.form.get('category') or '').strip() or 'Birikim'
        date_str = (request.form.get('target_date') or '').strip()
        target_date = None
        if date_str:
            try:
                target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                flash('Geçersiz hedef tarihi.', 'error')
                return render_template('edit_goal.html', goal=goal), 400
        if not name or target_amount is None or current_amount is None:
            flash('Hedef adı ve geçerli tutarlar zorunludur.', 'error')
            return render_template('edit_goal.html', goal=goal), 400
        goal.name = name[:100]
        goal.target_amount = target_amount
        goal.current_amount = current_amount
        goal.target_date = target_date
        goal.category = category[:50]
        db.session.commit()
        flash('Birikim hedefi güncellendi.', 'success')
        return redirect(url_for('goals.list_goals'))
    return render_template('edit_goal.html', goal=goal)


@goals_bp.route('/contribute/<int:id>', methods=['POST'])
def contribute(id):
    uid = session['user_id']
    goal = SavingsGoal.query.filter_by(id=id, user_id=uid).first()
    if goal is None:
        flash('Hedef bulunamadı.', 'error')
        return redirect(url_for('goals.list_goals'))

    amount = parse_money(request.form.get('amount'))
    if amount is None:
        flash('Eklenecek tutar sıfırdan büyük olmalıdır.', 'error')
        return redirect(safe_referrer(url_for('goals.list_goals')))

    raw_acc_id = (request.form.get('account_id') or '').strip()
    if raw_acc_id:
        try:
            acct = Account.query.filter_by(id=int(raw_acc_id), user_id=uid).first()
        except (TypeError, ValueError):
            acct = None
        if acct is None:
            flash('Seçilen hesap bulunamadı veya size ait değil.', 'error')
            return redirect(safe_referrer(url_for('goals.list_goals')))
        txn = Transaction(
            user_id=uid,
            account_id=acct.id,
            type='expense',
            amount=amount,
            category='Birikim',
            description=f'Hedef katkısı: {goal.name}'[:200],
            date=date.today(),
        )
        acct.current_balance -= amount
        db.session.add_all([txn, acct])

    goal.current_amount = to_money(goal.current_amount) + amount
    db.session.commit()
    if goal.current_amount >= goal.target_amount:
        flash(f'Tebrikler! "{goal.name}" hedefine ulaştınız!', 'success')
    else:
        flash(f'"{goal.name}" hedefine katkı eklendi.', 'success')
    return redirect(safe_referrer(url_for('goals.list_goals')))


@goals_bp.route('/withdraw/<int:id>', methods=['POST'])
def withdraw(id):
    """Withdraw funds from a savings goal and optionally credit a chosen account."""
    uid = session['user_id']
    goal = SavingsGoal.query.filter_by(id=id, user_id=uid).first()
    if goal is None:
        flash('Hedef bulunamadı.', 'error')
        return redirect(url_for('goals.list_goals'))

    amount = parse_money(request.form.get('amount'))
    if amount is None:
        flash('Çekilecek tutar sıfırdan büyük olmalıdır.', 'error')
        return redirect(safe_referrer(url_for('goals.list_goals')))

    current = to_money(goal.current_amount)
    if amount > current:
        flash('Hedefte biriken tutardan fazla çekim yapılamaz.', 'error')
        return redirect(safe_referrer(url_for('goals.list_goals')))

    raw_acc_id = (request.form.get('account_id') or '').strip()
    if raw_acc_id:
        try:
            acct = Account.query.filter_by(id=int(raw_acc_id), user_id=uid).first()
        except (TypeError, ValueError):
            acct = None
        if acct is None:
            flash('Seçilen hesap bulunamadı veya size ait değil.', 'error')
            return redirect(safe_referrer(url_for('goals.list_goals')))
        txn = Transaction(
            user_id=uid,
            account_id=acct.id,
            type='income',
            amount=amount,
            category='Birikim İadesi',
            description=f'Hedeften çekim: {goal.name}'[:200],
            date=date.today(),
        )
        acct.current_balance += amount
        db.session.add_all([txn, acct])

    goal.current_amount = current - amount
    db.session.commit()
    flash(f'"{goal.name}" hedefinden çekim yapıldı.', 'success')
    return redirect(safe_referrer(url_for('goals.list_goals')))


@goals_bp.route('/delete/<int:id>', methods=['POST'])
def delete_goal(id):
    uid = session['user_id']
    goal = SavingsGoal.query.filter_by(id=id, user_id=uid).first()
    if goal is None:
        flash('Hedef bulunamadı.', 'error')
        return redirect(url_for('goals.list_goals'))
    db.session.delete(goal)
    db.session.commit()
    flash('Birikim hedefi silindi.', 'success')
    return redirect(url_for('goals.list_goals'))
