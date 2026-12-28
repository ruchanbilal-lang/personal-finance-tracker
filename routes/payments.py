from datetime import date, datetime
from decimal import Decimal
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from models import db, Account, UpcomingPayment, Transaction
from routes._helpers import default_account, parse_money, safe_referrer

payments_bp = Blueprint('payments', __name__)


@payments_bp.route('/')
def list_payments():
    uid = session['user_id']
    today = date.today()
    status_filter = (request.args.get('status') or 'all').lower()

    all_payments = UpcomingPayment.query.filter(
        UpcomingPayment.user_id == uid,
        UpcomingPayment.direction != 'receivable',
    ).order_by(UpcomingPayment.due_date.asc()).all()
    pending_total = sum((p.amount for p in all_payments if p.status == 'pending'), Decimal('0.00'))
    overdue_total = sum(
        (p.amount for p in all_payments if p.status == 'pending' and p.due_date < today),
        Decimal('0.00'),
    )
    paid_total = sum((p.amount for p in all_payments if p.status == 'paid'), Decimal('0.00'))

    if status_filter == 'pending':
        payments = [p for p in all_payments if p.status == 'pending']
    elif status_filter == 'overdue':
        payments = [p for p in all_payments if p.status == 'pending' and p.due_date < today]
    elif status_filter == 'paid':
        payments = [p for p in all_payments if p.status == 'paid']
    else:
        status_filter = 'all'
        payments = all_payments

    accounts = Account.query.filter_by(user_id=uid).order_by(
        Account.is_default.desc(), Account.id.asc()
    ).all()
    return render_template(
        'payments.html',
        payments=payments,
        accounts=accounts,
        status_filter=status_filter,
        pending_total=pending_total,
        overdue_total=overdue_total,
        paid_total=paid_total,
    )


@payments_bp.route('/add', methods=['GET', 'POST'])
def add_payment():
    if request.method == 'POST':
        uid = session['user_id']
        title = (request.form.get('title') or '').strip()
        amount = parse_money(request.form.get('amount'))
        due_date_str = (request.form.get('due_date') or '').strip()
        category = (request.form.get('category') or '').strip()
        counterparty = (request.form.get('counterparty') or '').strip()[:100] or None
        try:
            due_date = datetime.strptime(due_date_str, '%Y-%m-%d').date()
        except ValueError:
            due_date = None
        if not title or amount is None or due_date is None or not category:
            flash('Lütfen tüm alanları geçerli şekilde doldurun.', 'error')
            return render_template('add_payment.html'), 400
        payment = UpcomingPayment(
            user_id=uid,
            title=title[:100],
            amount=amount,
            due_date=due_date,
            category=category[:50],
            direction='payable',
            counterparty=counterparty,
        )
        db.session.add(payment)
        db.session.commit()
        flash('Ödeme başarıyla eklendi.', 'success')
        return redirect(url_for('payments.list_payments'))
    return render_template('add_payment.html')


@payments_bp.route('/edit/<int:id>', methods=['GET', 'POST'])
def edit_payment(id):
    uid = session['user_id']
    payment = UpcomingPayment.query.filter_by(id=id, user_id=uid).first()
    if payment is None:
        flash('Ödeme bulunamadı.', 'error')
        return redirect(url_for('payments.list_payments'))
    if request.method == 'POST':
        title = (request.form.get('title') or '').strip()
        amount = parse_money(request.form.get('amount'))
        due_date_str = (request.form.get('due_date') or '').strip()
        category = (request.form.get('category') or '').strip()
        counterparty = (request.form.get('counterparty') or '').strip()[:100] or None
        try:
            due_date = datetime.strptime(due_date_str, '%Y-%m-%d').date()
        except ValueError:
            due_date = None
        if not title or amount is None or due_date is None or not category:
            flash('Lütfen tüm alanları geçerli şekilde doldurun.', 'error')
            return render_template('edit_payment.html', payment=payment), 400
        payment.title = title[:100]
        payment.amount = amount
        payment.due_date = due_date
        payment.category = category[:50]
        payment.counterparty = counterparty
        db.session.commit()
        flash('Ödeme güncellendi.', 'success')
        return redirect(url_for('payments.list_payments'))
    return render_template('edit_payment.html', payment=payment)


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

    raw_acc_id = request.form.get('account_id')
    if raw_acc_id:
        try:
            acct = Account.query.filter_by(id=int(raw_acc_id), user_id=uid).first()
        except (TypeError, ValueError):
            acct = None
        if acct is None:
            flash('Seçilen hesap bulunamadı veya size ait değil.', 'error')
            return redirect(safe_referrer(url_for('payments.list_payments')))
    else:
        acct = default_account(uid)

    payment.status = 'paid'

    if acct is not None:
        is_receivable = (payment.direction == 'receivable')
        txn_type = 'income' if is_receivable else 'expense'
        txn = Transaction(
            user_id=uid,
            account_id=acct.id,
            type=txn_type,
            amount=payment.amount,
            category=payment.category or 'Faturalar',
            description=('Tahsilat: %s' if is_receivable else 'Ödeme: %s') % payment.title,
            person_name=payment.counterparty or '',
            date=date.today()
        )
        db.session.add(txn)
        if is_receivable:
            acct.current_balance += payment.amount
        else:
            acct.current_balance -= payment.amount

    db.session.commit()
    flash('Ödeme ödendi olarak işaretlendi.', 'success')
    return redirect(safe_referrer(url_for('payments.list_payments')))
