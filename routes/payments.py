from datetime import date, datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from models import db, UpcomingPayment, Transaction
from routes._helpers import default_account, parse_money, safe_referrer

payments_bp = Blueprint('payments', __name__)

@payments_bp.route('/')
def list_payments():
    uid = session['user_id']
    payments = UpcomingPayment.query.filter_by(user_id=uid).order_by(UpcomingPayment.due_date.asc()).all()
    return render_template('payments.html', payments=payments)

@payments_bp.route('/add', methods=['GET', 'POST'])
def add_payment():
    if request.method == 'POST':
        uid = session['user_id']
        title = (request.form.get('title') or '').strip()
        amount = parse_money(request.form.get('amount'))
        due_date_str = (request.form.get('due_date') or '').strip()
        category = (request.form.get('category') or '').strip()
        try:
            due_date = datetime.strptime(due_date_str, '%Y-%m-%d').date()
        except ValueError:
            due_date = None
        if not title or amount is None or due_date is None or not category:
            flash('Lütfen tüm alanları geçerli şekilde doldurun.', 'error')
            return render_template('add_payment.html'), 400
        payment = UpcomingPayment(user_id=uid, title=title[:100], amount=amount,
                                  due_date=due_date, category=category[:50])
        db.session.add(payment)
        db.session.commit()
        flash('Ödeme başarıyla eklendi.', 'success')
        return redirect(url_for('payments.list_payments'))
    return render_template('add_payment.html')

@payments_bp.route('/delete/<int:id>', methods=['POST'])
def delete_payment(id):
    uid = session['user_id']
    payment = UpcomingPayment.query.filter_by(id=id, user_id=uid).first()
    if payment is None:
        flash('Ödeme bulunamadı.', 'error')
        return redirect(url_for('payments.list_payments'))
    db.session.delete(payment)
    db.session.commit()
    flash('Ödeme silindi.', 'success')
    return redirect(safe_referrer(url_for('payments.list_payments')))

@payments_bp.route('/pay/<int:id>', methods=['POST'])
def mark_payment_paid(id):
    uid = session['user_id']
    payment = UpcomingPayment.query.filter_by(id=id, user_id=uid).first()
    if payment is None:
        flash('Ödeme bulunamadı.', 'error')
        return redirect(url_for('payments.list_payments'))
    if payment.status == 'paid':
        flash('Bu ödeme zaten ödendi olarak işaretlenmiş.', 'warning')
        return redirect(safe_referrer(url_for('payments.list_payments')))

    payment.status = 'paid'

    acct = default_account(uid)
    if acct is not None:
        txn = Transaction(
            user_id=uid,
            account_id=acct.id,
            type='expense',
            amount=payment.amount,
            category=payment.category or 'Faturalar',
            description='Ödeme: %s' % payment.title,
            date=date.today()
        )
        db.session.add(txn)
        acct.current_balance -= payment.amount

    db.session.commit()
    flash('Ödeme ödendi olarak işaretlendi.', 'success')
    return redirect(safe_referrer(url_for('payments.list_payments')))