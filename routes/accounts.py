import csv
import io
import re
from datetime import date, datetime
from decimal import Decimal
from flask import Blueprint, Response, render_template, request, redirect, url_for, flash, session
from models import db, Account, Transaction, to_money
from routes._helpers import canonical_account_type, csv_safe_cell, parse_money

accounts_bp = Blueprint('accounts', __name__)


def _credit_metrics(account: Account):
    """Return credit card utilization and BDDK/custom minimum payment metrics."""
    from services.finance_insights import compute_card_min_payment, is_credit_card_account
    is_card = is_credit_card_account(account)
    has_limit = bool(account.credit_limit and account.credit_limit > 0)
    if not has_limit and not is_card:
        return None
    limit = to_money(account.credit_limit or 0)
    used = abs(to_money(account.current_balance)) if account.current_balance < 0 else Decimal('0.00')
    available = max(Decimal('0.00'), limit - used) if has_limit else Decimal('0.00')
    pct = float(used / limit * 100) if has_limit and limit > 0 else 0.0
    mp = compute_card_min_payment(account) if is_card else None
    return {
        'has_limit': has_limit,
        'limit': limit,
        'used': used,
        'available': available,
        'pct': pct,
        'over_limit': has_limit and used > limit,
        'high': has_limit and pct >= 80.0,
        'is_card': is_card,
        'min_payment_rate': mp['rate'] if mp else None,
        'is_custom_min_rate': mp['is_custom_rate'] if mp else False,
        'min_payment': mp['min_payment'] if mp else Decimal('0.00'),
    }


@accounts_bp.route('/')
def list_accounts():
    uid = session['user_id']
    accounts = Account.query.filter_by(user_id=uid).order_by(
        Account.is_default.desc(), Account.id.asc()
    ).all()
    total_assets = sum((a.current_balance for a in accounts if a.current_balance > 0), Decimal('0.00'))
    total_liabilities = sum((abs(a.current_balance) for a in accounts if a.current_balance < 0), Decimal('0.00'))
    net_worth = total_assets - total_liabilities
    by_type = {}
    credit_map = {}
    for a in accounts:
        cm = _credit_metrics(a)
        if cm is not None:
            credit_map[a.id] = cm
        key = canonical_account_type(a.type)
        entry = by_type.setdefault(key, {'type': key, 'count': 0, 'balance': Decimal('0.00'), 'positive': Decimal('0.00')})
        entry['count'] += 1
        entry['balance'] += to_money(a.current_balance)
        if a.current_balance > 0:
            entry['positive'] += to_money(a.current_balance)
    type_breakdown = []
    for entry in sorted(by_type.values(), key=lambda x: x['balance'], reverse=True):
        share = float(entry['positive'] / total_assets * 100) if total_assets > 0 else 0.0
        entry['share'] = share
        type_breakdown.append(entry)
    from services.finance_insights import compute_cards_and_installment_load, summarize_liquid_and_cards
    cards_summary = compute_cards_and_installment_load(uid)
    liquid_summary = summarize_liquid_and_cards(accounts)
    return render_template(
        'accounts.html',
        accounts=accounts,
        credit_map=credit_map,
        cards_summary=cards_summary,
        liquid_summary=liquid_summary,
        total_assets=total_assets,
        total_liabilities=total_liabilities,
        net_worth=net_worth,
        type_breakdown=type_breakdown,
    )


def _build_statement_rows(account: Account, transactions):
    """Compute bank-grade running balance after each transaction (anchored to live current_balance)."""
    running_bal = to_money(account.current_balance)
    rows = []
    for t in transactions:
        rows.append({'txn': t, 'balance_after': running_bal})
        if t.type == 'income':
            running_bal -= to_money(t.amount)
        else:
            running_bal += to_money(t.amount)
    return rows


@accounts_bp.route('/<int:id>')
def account_detail(id):
    uid = session['user_id']
    account = Account.query.filter_by(id=id, user_id=uid).first()
    if account is None:
        flash('Hesap bulunamadı.', 'error')
        return redirect(url_for('accounts.list_accounts'))
    transactions = (
        Transaction.query
        .filter_by(user_id=uid, account_id=account.id)
        .order_by(Transaction.date.desc(), Transaction.id.desc())
        .all()
    )
    total_in = sum((t.amount for t in transactions if t.type == 'income'), Decimal('0.00'))
    total_out = sum((t.amount for t in transactions if t.type == 'expense'), Decimal('0.00'))
    statement_rows = _build_statement_rows(account, transactions)
    return render_template(
        'account_detail.html',
        account=account,
        credit_info=_credit_metrics(account),
        transactions=transactions,
        statement_rows=statement_rows,
        total_in=total_in,
        total_out=total_out,
    )


@accounts_bp.route('/<int:id>/statement.csv')
def export_statement(id):
    """Export an account's bank-grade statement (including running balance) as Excel-ready CSV."""
    uid = session['user_id']
    account = Account.query.filter_by(id=id, user_id=uid).first()
    if account is None:
        flash('Hesap bulunamadı.', 'error')
        return redirect(url_for('accounts.list_accounts'))
    transactions = (
        Transaction.query
        .filter_by(user_id=uid, account_id=account.id)
        .order_by(Transaction.date.desc(), Transaction.id.desc())
        .all()
    )
    statement_rows = _build_statement_rows(account, transactions)
    buf = io.StringIO()
    buf.write('\ufeff')
    writer = csv.writer(buf, delimiter=';')
    writer.writerow(['Tarih', 'Tür', 'Kategori', 'Açıklama', 'Tutar (TL)', 'Bakiye (TL)'])
    for row in statement_rows:
        t = row['txn']
        signed_amount = to_money(t.amount) if t.type == 'income' else -to_money(t.amount)
        writer.writerow([
            t.date.strftime('%Y-%m-%d'),
            'Gelir' if t.type == 'income' else 'Gider',
            csv_safe_cell(t.category),
            csv_safe_cell(t.description or ''),
            f'{signed_amount:.2f}'.replace('.', ','),
            f'{row["balance_after"]:.2f}'.replace('.', ','),
        ])
    safe_slug = re.sub(r'[^A-Za-z0-9_-]+', '_', account.name).strip('_') or f'hesap_{account.id}'
    filename = f'ekstre_{safe_slug}_{date.today().isoformat()}.csv'
    return Response(
        buf.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'},
    )


@accounts_bp.route('/reconcile/<int:id>', methods=['POST'])
def reconcile_balance(id):
    """Recalculate account current_balance from initial_balance + all its transactions."""
    uid = session['user_id']
    account = Account.query.filter_by(id=id, user_id=uid).first()
    if account is None:
        flash('Hesap bulunamadı.', 'error')
        return redirect(url_for('accounts.list_accounts'))
    txns = Transaction.query.filter_by(user_id=uid, account_id=account.id).all()
    computed = to_money(account.initial_balance)
    for t in txns:
        computed += t.amount if t.type == 'income' else -t.amount
    diff = computed - to_money(account.current_balance)
    account.current_balance = computed
    db.session.commit()
    if diff == 0:
        flash(f'"{account.name}" bakiyesi hareketlerle birebir tutarlı.', 'success')
    else:
        flash(f'"{account.name}" bakiyesi hareketlerden yeniden hesaplanarak eşitlendi.', 'success')
    return redirect(url_for('accounts.account_detail', id=account.id))


@accounts_bp.route('/add', methods=['GET', 'POST'])
def add_account():
    if request.method == 'POST':
        uid = session['user_id']
        name = (request.form.get('name') or '').strip()
        acc_type = (request.form.get('type') or '').strip()
        raw_bal = request.form.get('initial_balance', '0')
        raw_limit = (request.form.get('credit_limit') or '').strip()
        raw_stmt = (request.form.get('statement_day') or '').strip()
        raw_due = (request.form.get('due_day') or '').strip()
        raw_min_rate = (request.form.get('min_payment_rate') or '').strip()
        is_default = bool(request.form.get('is_default'))
        initial_balance = parse_money(raw_bal, allow_zero=True, allow_negative=True)
        credit_limit = parse_money(raw_limit) if raw_limit else None
        statement_day = int(raw_stmt) if raw_stmt.isdigit() and 1 <= int(raw_stmt) <= 31 else None
        due_day = int(raw_due) if raw_due.isdigit() and 1 <= int(raw_due) <= 31 else None
        min_payment_rate = int(raw_min_rate) if raw_min_rate.isdigit() and 1 <= int(raw_min_rate) <= 100 else None
        if not name or not acc_type:
            flash('Hesap adı ve türü zorunludur.', 'error')
            return render_template('add_account.html'), 400
        if initial_balance is None:
            flash('Geçersiz başlangıç bakiyesi.', 'error')
            return render_template('add_account.html'), 400
        if raw_limit and credit_limit is None:
            flash('Kart limiti sıfırdan büyük geçerli bir tutar olmalıdır.', 'error')
            return render_template('add_account.html'), 400
        if raw_min_rate and min_payment_rate is None:
            flash('Asgari ödeme oranı 1 ile 100 arasında bir tam sayı olmalıdır.', 'error')
            return render_template('add_account.html'), 400
        if is_default:
            Account.query.filter_by(user_id=uid, is_default=True).update({'is_default': False})
        account = Account(
            user_id=uid,
            name=name[:100],
            type=canonical_account_type(acc_type)[:50],
            is_default=is_default,
            initial_balance=initial_balance,
            current_balance=initial_balance,
            credit_limit=credit_limit,
            statement_day=statement_day,
            due_day=due_day,
            min_payment_rate=min_payment_rate,
        )
        db.session.add(account)
        db.session.commit()
        flash('Hesap başarıyla eklendi.', 'success')
        return redirect(url_for('accounts.list_accounts'))
    return render_template('add_account.html')


@accounts_bp.route('/edit/<int:id>', methods=['GET', 'POST'])
def edit_account(id):
    uid = session['user_id']
    account = Account.query.filter_by(id=id, user_id=uid).first()
    if account is None:
        flash('Hesap bulunamadı.', 'error')
        return redirect(url_for('accounts.list_accounts'))
    canonical_type = canonical_account_type(account.type)
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()
        acc_type = (request.form.get('type') or '').strip()
        raw_limit = (request.form.get('credit_limit') or '').strip()
        raw_stmt = (request.form.get('statement_day') or '').strip()
        raw_due = (request.form.get('due_day') or '').strip()
        raw_min_rate = (request.form.get('min_payment_rate') or '').strip()
        credit_limit = parse_money(raw_limit) if raw_limit else None
        statement_day = int(raw_stmt) if raw_stmt.isdigit() and 1 <= int(raw_stmt) <= 31 else None
        due_day = int(raw_due) if raw_due.isdigit() and 1 <= int(raw_due) <= 31 else None
        min_payment_rate = int(raw_min_rate) if raw_min_rate.isdigit() and 1 <= int(raw_min_rate) <= 100 else None
        is_default = bool(request.form.get('is_default'))
        if not name or not acc_type:
            flash('Hesap adı ve türü zorunludur.', 'error')
            return render_template('edit_account.html', account=account, canonical_type=canonical_type), 400
        if raw_limit and credit_limit is None:
            flash('Kart limiti sıfırdan büyük geçerli bir tutar olmalıdır.', 'error')
            return render_template('edit_account.html', account=account, canonical_type=canonical_type), 400
        if raw_min_rate and min_payment_rate is None:
            flash('Asgari ödeme oranı 1 ile 100 arasında bir tam sayı olmalıdır.', 'error')
            return render_template('edit_account.html', account=account, canonical_type=canonical_type), 400
        if is_default:
            Account.query.filter(
                Account.user_id == uid, Account.id != account.id, Account.is_default.is_(True)
            ).update({'is_default': False})
        account.name = name[:100]
        account.type = canonical_account_type(acc_type)[:50]
        account.credit_limit = credit_limit
        account.statement_day = statement_day
        account.due_day = due_day
        account.min_payment_rate = min_payment_rate
        account.is_default = is_default
        db.session.commit()
        flash('Hesap güncellendi.', 'success')
        return redirect(url_for('accounts.list_accounts'))
    return render_template('edit_account.html', account=account, canonical_type=canonical_type)


@accounts_bp.route('/set-default/<int:id>', methods=['POST'])
def set_default_account(id):
    uid = session['user_id']
    account = Account.query.filter_by(id=id, user_id=uid).first()
    if account is None:
        flash('Hesap bulunamadı.', 'error')
        return redirect(url_for('accounts.list_accounts'))
    Account.query.filter_by(user_id=uid, is_default=True).update({'is_default': False})
    account.is_default = True
    db.session.commit()
    flash(f'"{account.name}" varsayılan hesap olarak ayarlandı.', 'success')
    return redirect(url_for('accounts.list_accounts'))


@accounts_bp.route('/transfer', methods=['GET', 'POST'])
def transfer():
    uid = session['user_id']
    accounts = Account.query.filter_by(user_id=uid).order_by(Account.id.asc()).all()
    if request.method == 'POST':
        try:
            from_id = int(request.form.get('from_account_id') or '')
            to_id = int(request.form.get('to_account_id') or '')
        except (TypeError, ValueError):
            flash('Geçerli kaynak ve hedef hesap seçin.', 'error')
            return render_template('transfer.html', accounts=accounts), 400

        if from_id == to_id:
            flash('Kaynak ve hedef hesap aynı olamaz.', 'error')
            return render_template('transfer.html', accounts=accounts), 400

        from_acc = Account.query.filter_by(id=from_id, user_id=uid).first()
        to_acc = Account.query.filter_by(id=to_id, user_id=uid).first()
        if from_acc is None or to_acc is None:
            flash('Seçilen hesaplar bulunamadı veya size ait değil.', 'error')
            return render_template('transfer.html', accounts=accounts), 403

        amount = parse_money(request.form.get('amount'))
        if amount is None:
            flash('Transfer tutarı sıfırdan büyük olmalıdır.', 'error')
            return render_template('transfer.html', accounts=accounts), 400

        date_str = (request.form.get('date') or '').strip()
        try:
            txn_date = datetime.strptime(date_str, '%Y-%m-%d').date() if date_str else date.today()
        except ValueError:
            flash('Geçersiz tarih formatı.', 'error')
            return render_template('transfer.html', accounts=accounts), 400

        note = (request.form.get('description') or '').strip()[:120]
        out_desc = f"Transfer -> {to_acc.name}" + (f" ({note})" if note else "")
        in_desc = f"Transfer <- {from_acc.name}" + (f" ({note})" if note else "")

        txn_out = Transaction(
            user_id=uid,
            account_id=from_acc.id,
            type='expense',
            amount=amount,
            category='Transfer',
            description=out_desc[:200],
            date=txn_date,
        )
        txn_in = Transaction(
            user_id=uid,
            account_id=to_acc.id,
            type='income',
            amount=amount,
            category='Transfer',
            description=in_desc[:200],
            date=txn_date,
        )
        from_acc.current_balance -= to_money(amount)
        to_acc.current_balance += to_money(amount)
        db.session.add_all([txn_out, txn_in, from_acc, to_acc])
        db.session.commit()
        flash(f'{from_acc.name} hesabından {to_acc.name} hesabına transfer tamamlandı.', 'success')
        return redirect(url_for('accounts.list_accounts'))

    return render_template('transfer.html', accounts=accounts)


@accounts_bp.route('/delete/<int:id>', methods=['POST'])
def delete_account(id):
    uid = session['user_id']
    account = Account.query.filter_by(id=id, user_id=uid).first()
    if account is None:
        flash('Hesap bulunamadı.', 'error')
        return redirect(url_for('accounts.list_accounts'))
    db.session.delete(account)
    db.session.commit()
    flash('Hesap silindi.', 'success')
    return redirect(url_for('accounts.list_accounts'))
