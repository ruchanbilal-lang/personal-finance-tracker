import calendar
from datetime import date, datetime
from decimal import Decimal
from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from sqlalchemy import or_
from models import db, Account, UpcomingPayment, Transaction, to_money
from routes._helpers import debt_category_filter, default_account, parse_money, safe_referrer

debts_bp = Blueprint('debts', __name__)


def _add_months(d: date, months: int) -> date:
    total = d.year * 12 + (d.month - 1) + months
    y, m0 = divmod(total, 12)
    m = m0 + 1
    max_day = calendar.monthrange(y, m)[1]
    return date(y, m, min(d.day, max_day))


def _user_debts_query(uid):
    return UpcomingPayment.query.filter(
        UpcomingPayment.user_id == uid,
        or_(
            debt_category_filter(UpcomingPayment.category),
            UpcomingPayment.direction == 'receivable',
        ),
    )


@debts_bp.route('/')
def list_debts():
    uid = session['user_id']
    today = date.today()
    status_filter = (request.args.get('status') or 'all').lower()
    cp_filter = (request.args.get('counterparty') or '').strip()

    all_debts = _user_debts_query(uid).order_by(UpcomingPayment.due_date.asc()).all()
    payable_pending = sum(
        (d.amount for d in all_debts if d.status == 'pending' and d.direction != 'receivable'),
        Decimal('0.00'),
    )
    receivable_pending = sum(
        (d.amount for d in all_debts if d.status == 'pending' and d.direction == 'receivable'),
        Decimal('0.00'),
    )
    net_debt_position = receivable_pending - payable_pending

    # Group pending debts/receivables by counterparty for quick visual summary & filtering
    cp_map = {}
    for d in all_debts:
        if d.status != 'pending' or not (d.counterparty or '').strip():
            continue
        name = d.counterparty.strip()
        key = name.lower()
        entry = cp_map.setdefault(key, {
            'name': name, 'count': 0, 'net': Decimal('0.00'),
            'payable': Decimal('0.00'), 'receivable': Decimal('0.00'),
        })
        entry['count'] += 1
        if d.direction == 'receivable':
            entry['receivable'] += d.amount
            entry['net'] += d.amount
        else:
            entry['payable'] += d.amount
            entry['net'] -= d.amount
    counterparty_summary = sorted(cp_map.values(), key=lambda x: abs(x['net']), reverse=True)

    if status_filter == 'pending':
        debts = [d for d in all_debts if d.status == 'pending']
    elif status_filter == 'overdue':
        debts = [d for d in all_debts if d.status == 'pending' and d.due_date < today]
    elif status_filter == 'paid':
        debts = [d for d in all_debts if d.status == 'paid']
    else:
        status_filter = 'all'
        debts = all_debts

    if cp_filter:
        cp_low = cp_filter.lower()
        debts = [d for d in debts if (d.counterparty or '').strip().lower() == cp_low]

    accounts = Account.query.filter_by(user_id=uid).order_by(
        Account.is_default.desc(), Account.id.asc()
    ).all()
    return render_template(
        'debts.html',
        debts=debts,
        accounts=accounts,
        status_filter=status_filter,
        cp_filter=cp_filter,
        counterparty_summary=counterparty_summary,
        payable_pending=payable_pending,
        receivable_pending=receivable_pending,
        net_debt_position=net_debt_position,
    )


@debts_bp.route('/add', methods=['GET', 'POST'])
def add_debt():
    if request.method == 'POST':
        uid = session['user_id']
        title = (request.form.get('title') or '').strip()
        amount = parse_money(request.form.get('amount'))
        due_date_str = (request.form.get('due_date') or '').strip()
        direction = request.form.get('direction', 'payable')
        if direction not in ('payable', 'receivable'):
            direction = 'payable'
        default_cat = 'Alacak' if direction == 'receivable' else 'Borç'
        category = (request.form.get('category') or '').strip() or default_cat
        counterparty = (request.form.get('counterparty') or '').strip()[:100] or None
        try:
            due_date = datetime.strptime(due_date_str, '%Y-%m-%d').date()
        except ValueError:
            due_date = None
        if not title or amount is None or due_date is None:
            flash('Lütfen tüm alanları geçerli şekilde doldurun.', 'error')
            return render_template('add_debt.html'), 400
        if not any(k in category.lower() for k in ('debt', 'borç', 'borc', 'kredi', 'alacak')):
            category = f'{default_cat} - {category}'

        try:
            installments = int(request.form.get('installments') or 1)
        except (TypeError, ValueError):
            installments = 1
        installments = max(1, min(36, installments))
        amount_mode = request.form.get('amount_mode', 'per_installment')

        if installments == 1:
            db.session.add(UpcomingPayment(
                user_id=uid, title=title[:100], amount=amount, due_date=due_date,
                category=category[:50], direction=direction, counterparty=counterparty,
            ))
            db.session.commit()
            flash('Borç/alacak kaydı eklendi.', 'success')
        else:
            if amount_mode == 'split_total':
                base_amt = to_money(amount / Decimal(installments))
                # Put rounding remainder on the final installment so exact total matches.
                last_amt = to_money(amount - base_amt * (installments - 1))
            else:
                base_amt = amount
                last_amt = amount
            for i in range(installments):
                inst_amt = last_amt if i == installments - 1 else base_amt
                inst_title = f'{title} ({i + 1}/{installments})'[:100]
                db.session.add(UpcomingPayment(
                    user_id=uid,
                    title=inst_title,
                    amount=inst_amt,
                    due_date=_add_months(due_date, i),
                    category=category[:50],
                    direction=direction,
                    counterparty=counterparty,
                ))
            db.session.commit()
            flash(f'{installments} taksitli borç/alacak planı oluşturuldu.', 'success')
        return redirect(url_for('debts.list_debts'))
    return render_template('add_debt.html')


@debts_bp.route('/edit/<int:id>', methods=['GET', 'POST'])
def edit_debt(id):
    uid = session['user_id']
    debt = UpcomingPayment.query.filter_by(id=id, user_id=uid).first()
    if debt is None:
        flash('Kayıt bulunamadı.', 'error')
        return redirect(url_for('debts.list_debts'))
    if request.method == 'POST':
        title = (request.form.get('title') or '').strip()
        amount = parse_money(request.form.get('amount'))
        due_date_str = (request.form.get('due_date') or '').strip()
        direction = request.form.get('direction', debt.direction or 'payable')
        if direction not in ('payable', 'receivable'):
            direction = 'payable'
        default_cat = 'Alacak' if direction == 'receivable' else 'Borç'
        category = (request.form.get('category') or '').strip() or default_cat
        counterparty = (request.form.get('counterparty') or '').strip()[:100] or None
        try:
            due_date = datetime.strptime(due_date_str, '%Y-%m-%d').date()
        except ValueError:
            due_date = None
        if not title or amount is None or due_date is None:
            flash('Lütfen tüm alanları geçerli şekilde doldurun.', 'error')
            return render_template('edit_debt.html', debt=debt), 400
        debt.title = title[:100]
        debt.amount = amount
        debt.due_date = due_date
        debt.category = category[:50]
        debt.direction = direction
        debt.counterparty = counterparty
        db.session.commit()
        flash('Borç/alacak kaydı güncellendi.', 'success')
        return redirect(url_for('debts.list_debts'))
    return render_template('edit_debt.html', debt=debt)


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
        flash('Bu kayıt zaten tamamlandı olarak işaretlenmiş.', 'warning')
        return redirect(safe_referrer(url_for('debts.list_debts')))

    raw_acc_id = request.form.get('account_id')
    if raw_acc_id:
        try:
            acct = Account.query.filter_by(id=int(raw_acc_id), user_id=uid).first()
        except (TypeError, ValueError):
            acct = None
        if acct is None:
            flash('Seçilen hesap bulunamadı veya size ait değil.', 'error')
            return redirect(safe_referrer(url_for('debts.list_debts')))
    else:
        acct = default_account(uid)

    debt.status = 'paid'
    is_receivable = (debt.direction == 'receivable')

    if acct is not None:
        txn = Transaction(
            user_id=uid,
            account_id=acct.id,
            type='income' if is_receivable else 'expense',
            amount=debt.amount,
            category=debt.category or ('Alacak' if is_receivable else 'Borç'),
            description=('Alacak tahsilatı: %s' if is_receivable else 'Borç ödemesi: %s') % debt.title,
            person_name=debt.counterparty or '',
            date=date.today()
        )
        db.session.add(txn)
        if is_receivable:
            acct.current_balance += debt.amount
        else:
            acct.current_balance -= debt.amount

    db.session.commit()
    flash('Alacak tahsil edildi olarak işaretlendi.' if is_receivable else 'Borç ödendi olarak işaretlendi.', 'success')
    return redirect(safe_referrer(url_for('debts.list_debts')))


@debts_bp.route('/reopen/<int:id>', methods=['POST'])
def reopen_debt(id):
    uid = session['user_id']
    debt = UpcomingPayment.query.filter_by(id=id, user_id=uid).first()
    if debt is None:
        flash('Kayıt bulunamadı.', 'error')
        return redirect(url_for('debts.list_debts'))
    if debt.status == 'pending':
        flash('Bu kayıt zaten bekliyor durumunda.', 'warning')
        return redirect(safe_referrer(url_for('debts.list_debts')))
    debt.status = 'pending'
    db.session.commit()
    flash('Kayıt tekrar bekliyor durumuna alındı. Gerekirse Hareketler sayfasından ilgili işlemi silin.', 'success')
    return redirect(safe_referrer(url_for('debts.list_debts')))
