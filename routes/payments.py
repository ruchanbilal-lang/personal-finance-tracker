import calendar
from datetime import date, datetime
from decimal import Decimal
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from models import db, Account, UpcomingPayment, Transaction
from routes._helpers import default_account, parse_money, safe_referrer

payments_bp = Blueprint('payments', __name__)


def _add_one_month(d: date) -> date:
    """Advance *d* by one calendar month, clamping day (e.g. Jan 31 -> Feb 28/29)."""
    year = d.year + (1 if d.month == 12 else 0)
    month = 1 if d.month == 12 else d.month + 1
    max_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(d.day, max_day))


@payments_bp.route('/')
def list_payments():
    uid = session['user_id']
    today = date.today()
    status_filter = (request.args.get('status') or 'all').lower()

    all_payments = UpcomingPayment.query.filter(
        UpcomingPayment.user_id == uid,
        UpcomingPayment.direction != 'receivable',
    ).order_by(UpcomingPayment.due_date.asc()).all()
    pending_total = sum((p.remaining_amount for p in all_payments if p.status == 'pending'), Decimal('0.00'))
    overdue_total = sum(
        (p.remaining_amount for p in all_payments if p.status == 'pending' and p.due_date < today),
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
        is_recurring = bool(request.form.get('is_recurring'))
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
            is_recurring=is_recurring,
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
        is_recurring = bool(request.form.get('is_recurring'))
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
        payment.is_recurring = is_recurring
        db.session.commit()
        flash('Ödeme güncellendi.', 'success')
        return redirect(url_for('payments.list_payments'))
    return render_template('edit_payment.html', payment=payment)


@payments_bp.route('/clone-next/<int:id>', methods=['POST'])
def clone_next_month(id):
    uid = session['user_id']
    payment = UpcomingPayment.query.filter_by(id=id, user_id=uid).first()
    if payment is None:
        flash('Ödeme bulunamadı.', 'error')
        return redirect(url_for('payments.list_payments'))
    next_due = _add_one_month(payment.due_date)
    clone = UpcomingPayment(
        user_id=uid,
        title=payment.title,
        amount=payment.amount,
        due_date=next_due,
        status='pending',
        category=payment.category,
        direction=payment.direction,
        counterparty=payment.counterparty,
        is_recurring=payment.is_recurring,
    )
    db.session.add(clone)
    db.session.commit()
    flash(f'"{payment.title}" sonraki aya ({next_due.strftime("%d.%m.%Y")}) kopyalandı.', 'success')
    return redirect(safe_referrer(url_for('payments.list_payments')))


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

    pay_amt = payment.remaining_amount if payment.remaining_amount > 0 else payment.amount
    payment.paid_amount = payment.amount
    payment.status = 'paid'

    if acct is not None and pay_amt > 0:
        is_receivable = (payment.direction == 'receivable')
        txn_type = 'income' if is_receivable else 'expense'
        txn = Transaction(
            user_id=uid,
            account_id=acct.id,
            type=txn_type,
            amount=pay_amt,
            category=payment.category or 'Faturalar',
            description=('Tahsilat: %s' if is_receivable else 'Ödeme: %s') % payment.title,
            person_name=payment.counterparty or '',
            date=date.today()
        )
        db.session.add(txn)
        if is_receivable:
            acct.current_balance += pay_amt
        else:
            acct.current_balance -= pay_amt

    next_created = None
    if payment.is_recurring:
        next_due = _add_one_month(payment.due_date)
        next_created = UpcomingPayment(
            user_id=uid,
            title=payment.title,
            amount=payment.amount,
            due_date=next_due,
            status='pending',
            category=payment.category,
            direction=payment.direction,
            counterparty=payment.counterparty,
            is_recurring=True,
        )
        db.session.add(next_created)

    db.session.commit()
    if next_created is not None:
        flash(
            f'Ödeme ödendi; tekrarlayan kayıt {next_created.due_date.strftime("%d.%m.%Y")} için otomatik oluşturuldu.',
            'success',
        )
    else:
        flash('Ödeme ödendi olarak işaretlendi.', 'success')
    return redirect(safe_referrer(url_for('payments.list_payments')))


@payments_bp.route('/reopen/<int:id>', methods=['POST'])
def reopen_payment(id):
    uid = session['user_id']
    payment = UpcomingPayment.query.filter_by(id=id, user_id=uid).first()
    if payment is None:
        flash('Ödeme bulunamadı.', 'error')
        return redirect(url_for('payments.list_payments'))
    if payment.status == 'pending':
        flash('Bu ödeme zaten bekliyor durumunda.', 'warning')
        return redirect(safe_referrer(url_for('payments.list_payments')))
    payment.status = 'pending'
    db.session.commit()
    flash('Ödeme tekrar bekliyor durumuna alındı. Gerekirse Hareketler sayfasından ilgili işlemi silin.', 'success')
    return redirect(safe_referrer(url_for('payments.list_payments')))
