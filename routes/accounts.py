from flask import Blueprint, render_template, request, redirect, url_for, flash, session
from models import db, Account
from routes._helpers import parse_money

accounts_bp = Blueprint('accounts', __name__)

@accounts_bp.route('/')
def list_accounts():
    uid = session['user_id']
    accounts = Account.query.filter_by(user_id=uid).all()
    return render_template('accounts.html', accounts=accounts)

@accounts_bp.route('/add', methods=['GET', 'POST'])
def add_account():
    if request.method == 'POST':
        uid = session['user_id']
        name = (request.form.get('name') or '').strip()
        acc_type = (request.form.get('type') or '').strip()
        raw_bal = request.form.get('initial_balance', '0')
        initial_balance = parse_money(raw_bal, allow_zero=True, allow_negative=True)
        if not name or not acc_type:
            flash('Hesap adı ve türü zorunludur.', 'error')
            return render_template('add_account.html'), 400
        if initial_balance is None:
            flash('Geçersiz başlangıç bakiyesi.', 'error')
            return render_template('add_account.html'), 400
        account = Account(user_id=uid, name=name[:100], type=acc_type[:50],
                          initial_balance=initial_balance, current_balance=initial_balance)
        db.session.add(account)
        db.session.commit()
        flash('Account added successfully', 'success')
        return redirect(url_for('accounts.list_accounts'))
    return render_template('add_account.html')

@accounts_bp.route('/delete/<int:id>', methods=['POST'])
def delete_account(id):
    uid = session['user_id']
    account = Account.query.filter_by(id=id, user_id=uid).first()
    if account is None:
        flash('Account not found', 'error')
        return redirect(url_for('accounts.list_accounts'))
    db.session.delete(account)
    db.session.commit()
    flash('Account deleted successfully', 'success')
    return redirect(url_for('accounts.list_accounts'))
