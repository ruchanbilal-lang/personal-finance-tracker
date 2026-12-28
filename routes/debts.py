from datetime import date, datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from models import db, UpcomingPayment, Transaction
from routes._helpers import debt_category_filter, default_account, parse_money, safe_referrer

debts_bp = Blueprint('debts', __name__)

@debts_bp.route('/')
def list_debts():
    uid = session['user_id']
    debts = UpcomingPayment.query.filter(
        UpcomingPayment.user_id == uid,
        debt_category_filter(UpcomingPayment.category),
    ).order_by(UpcomingPayment.due_date.asc()).all()
    return render_template('debts.html', debts=debts)

@debts_bp.route('/add', methods=['GET', 'POST'])
def add_debt():
    if request.method == 'POST':
        uid = session['user_id']
        title = (request.form.get('title') or '').strip()
        amount = parse_money(request.form.get('amount'))
        due_date_str = (request.form.get('due_date') or '').strip()
        category = (request.form.get('category') or '').strip() or 'Borç'
        try:
            due_date = datetime.strptime(due_date_str, '%Y-%m-%d').date()
        except ValueError:
            due_date = None
        if not title or amount is None or due_date is None:
            flash('Lütfen tüm alanları geçerli şekilde doldurun.', 'error')
            return render_template('add_debt.html'), 400
        # Ensure the category matches the debt filter so newly created debts always appear here.
        if not any(k in category.lower() for k in ('debt', 'borç', 'borc', 'kredi', 'alacak')):
            category = f'Borç - {category}'
        payment = UpcomingPayment(user_id=uid, title=title[:100], amount=amount,
                                  due_date=due_date, category=category[:50])
        db.session.add(payment)
        db.session.commit()
        flash('Borç/alacak kaydı eklendi.', 'success')
        return redirect(url_for('debts.list_debts'))
    return render_template('add_debt.html')

@debts_bp.route('/delete/<int:id>', methods=['POST'])
def delete_debt(id):
    uid = session['user_id']
    debt = UpcomingPayment.query.filter_by(id=id, user_id=uid).first()
    if debt is None:
        flash('Kayıt bulunamadı.', 'error')
        return redirect(url_for('debts.list_debts'))
    db.session.delete(debt)
    db.session.commit()
    flash('Borç/alacak kaydı silindi.', 'success')
    return redirect(safe_referrer(url_for('debts.list_debts')))

@debts_bp.route('/pay/<int:id>', methods=['POST'])
def mark_debt_paid(id):
    uid = session['user_id']
    debt = UpcomingPayment.query.filter_by(id=id, user_id=uid).first()
    if debt is None:
        flash('Kayıt bulunamadı.', 'error')
        return redirect(url_for('debts.list_debts'))
    if debt.status == 'paid':
        flash('Bu borç zaten ödendi olarak işaretlenmiş.', 'warning')
        return redirect(safe_referrer(url_for('debts.list_debts')))

    debt.status = 'paid'

    acct = default_account(uid)
    if acct is not None:
        txn = Transaction(
            user_id=uid,
            account_id=acct.id,
            type='expense',
            amount=debt.amount,
            category=debt.category or 'Borç',
            description='Borç: %s' % debt.title,
            date=date.today()
        )
        db.session.add(txn)
        acct.current_balance -= debt.amount

    db.session.commit()
    flash('Borç ödendi olarak işaretlendi.', 'success')
    return redirect(safe_referrer(url_for('debts.list_debts')))