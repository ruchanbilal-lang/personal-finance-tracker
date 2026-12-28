"""JSON API blueprint — programmatic access to all app data.

Endpoints (all require a logged-in session):
  GET    /api/health            → status, current user
  GET    /api/accounts          → list accounts
  POST   /api/accounts          → create account
  PUT    /api/accounts/<id>     → update account (name, type, is_default)
  DELETE /api/accounts/<id>     → delete account (cascades)
  GET    /api/transactions      → list transactions (filters: start_date, end_date, category, account_id)
  POST   /api/transactions      → create transaction
  PUT    /api/transactions/<id> → update transaction (balances adjusted)
  DELETE /api/transactions/<id> → delete transaction
  GET    /api/payments          → list upcoming payments
  PUT    /api/payments/<id>    → update payment
  GET    /api/debts            → list debts
  GET    /api/budgets          → list budgets
  PUT    /api/budgets/<id>     → update budget
  GET    /api/export/csv        → CSV download of filtered transactions

All responses are JSON. 401 → not logged in, 403 → not the owner,
404 → not found, 400 → validation error.
"""
import csv
import io
from datetime import date, datetime
from flask import Blueprint, request, session, Response, jsonify
from models import db, Account, Transaction, UpcomingPayment, Budget
from routes._helpers import csv_safe_cell, debt_category_filter, parse_money

api_bp = Blueprint('api', __name__)


def _require_login():
    """Return (uid, error_response, error_code)."""
    uid = session.get('user_id')
    if not uid:
        return None, jsonify(error='authentication required'), 401
    return uid, None, None


def _parse_date(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except ValueError:
        return None


@api_bp.route('/health', methods=['GET'])
def health():
    """Unauthenticated liveness probe for Docker/Render HEALTHCHECK."""
    return jsonify(status='ok'), 200


# --- Accounts ---
@api_bp.route('/accounts', methods=['GET'])
def list_accounts():
    uid, err, code = _require_login()
    if err:
        return err, code
    accounts = Account.query.filter_by(user_id=uid).all()
    return jsonify([
        {'id': a.id, 'name': a.name, 'type': a.type,
         'initial_balance': float(a.initial_balance), 'current_balance': float(a.current_balance)}
        for a in accounts
    ])


@api_bp.route('/accounts', methods=['POST'])
def create_account():
    uid, err, code = _require_login()
    if err:
        return err, code
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    acc_type = (data.get('type') or '').strip()
    if not name or not acc_type:
        return jsonify(error='name and type are required'), 400
    initial = parse_money(
        data.get('initial_balance', 0), allow_zero=True, allow_negative=True
    )
    if initial is None:
        return jsonify(error='initial_balance must be a finite number'), 400
    acct = Account(user_id=uid, name=name[:100], type=acc_type[:50],
                   initial_balance=initial, current_balance=initial)
    db.session.add(acct)
    db.session.commit()
    return jsonify(id=acct.id), 201


@api_bp.route('/accounts/<int:account_id>', methods=['PUT'])
def update_account(account_id):
    uid, err, code = _require_login()
    if err:
        return err, code
    acct = Account.query.filter_by(id=account_id, user_id=uid).first()
    if acct is None:
        return jsonify(error='account not found'), 404
    data = request.get_json(silent=True) or {}
    if 'name' in data:
        name = (data.get('name') or '').strip()
        if not name:
            return jsonify(error='name cannot be empty'), 400
        acct.name = name
    if 'type' in data:
        acc_type = (data.get('type') or '').strip()
        if not acc_type:
            return jsonify(error='type cannot be empty'), 400
        acct.type = acc_type
    if 'is_default' in data:
        acct.is_default = bool(data.get('is_default'))
    db.session.commit()
    return jsonify(id=acct.id, name=acct.name, type=acct.type, is_default=acct.is_default), 200


@api_bp.route('/accounts/<int:account_id>', methods=['DELETE'])
def delete_account(account_id):
    uid, err, code = _require_login()
    if err:
        return err, code
    acct = Account.query.filter_by(id=account_id, user_id=uid).first()
    if acct is None:
        return jsonify(error='account not found'), 404
    db.session.delete(acct)
    db.session.commit()
    return jsonify(deleted=account_id), 200


# --- Transactions ---
@api_bp.route('/transactions', methods=['GET'])
def list_transactions():
    uid, err, code = _require_login()
    if err:
        return err, code
    q = Transaction.query.filter_by(user_id=uid)
    start = _parse_date(request.args.get('start_date'))
    end = _parse_date(request.args.get('end_date'))
    cat = request.args.get('category')
    acc = request.args.get('account_id')
    if start:
        q = q.filter(Transaction.date >= start)
    if end:
        q = q.filter(Transaction.date <= end)
    if cat:
        q = q.filter(Transaction.category == cat)
    if acc:
        try:
            q = q.filter(Transaction.account_id == int(acc))
        except (TypeError, ValueError):
            return jsonify(error='account_id must be an integer'), 400
    items = q.order_by(Transaction.date.desc()).all()
    return jsonify([
        {'id': t.id, 'account_id': t.account_id, 'type': t.type, 'amount': float(t.amount),
         'category': t.category, 'description': t.description,
         'person_name': t.person_name, 'date': t.date.isoformat()}
        for t in items
    ])


@api_bp.route('/transactions', methods=['POST'])
def create_transaction():
    uid, err, code = _require_login()
    if err:
        return err, code
    data = request.get_json(silent=True) or {}
    account_id = data.get('account_id')
    if not account_id:
        return jsonify(error='account_id is required'), 400
    account = Account.query.filter_by(id=account_id, user_id=uid).first()
    if account is None:
        return jsonify(error='account not found or not yours'), 403
    trans_type = data.get('type')
    if trans_type not in ('income', 'expense'):
        return jsonify(error="type must be 'income' or 'expense'"), 400
    amount = parse_money(data.get('amount'))
    if amount is None:
        return jsonify(error='amount must be a positive finite number'), 400
    txn = Transaction(
        user_id=uid,
        account_id=account_id,
        type=trans_type,
        amount=amount,
        category=data.get('category') or 'General',
        description=data.get('description') or '',
        person_name=data.get('person_name') or '',
        date=_parse_date(data.get('date')) or date.today(),
    )
    db.session.add(txn)
    if trans_type == 'income':
        account.current_balance += amount
    else:
        account.current_balance -= amount
    db.session.commit()
    return jsonify(id=txn.id), 201


@api_bp.route('/transactions/<int:txn_id>', methods=['PUT'])
def update_transaction(txn_id):
    uid, err, code = _require_login()
    if err:
        return err, code
    txn = Transaction.query.filter_by(id=txn_id, user_id=uid).first()
    if txn is None:
        return jsonify(error='transaction not found'), 404
    data = request.get_json(silent=True) or {}
    account = Account.query.filter_by(id=txn.account_id, user_id=uid).first()

    old_type = txn.type
    old_amount = txn.amount

    if 'category' in data:
        cat = (data.get('category') or '').strip()
        if not cat:
            return jsonify(error='category cannot be empty'), 400
        txn.category = cat
    if 'description' in data:
        txn.description = data.get('description') or ''
    if 'person_name' in data:
        txn.person_name = data.get('person_name') or ''
    if 'date' in data:
        d = _parse_date(data.get('date'))
        if d is None:
            return jsonify(error='invalid date format (expected YYYY-MM-DD)'), 400
        txn.date = d
    if 'type' in data:
        trans_type = data.get('type')
        if trans_type not in ('income', 'expense'):
            return jsonify(error="type must be 'income' or 'expense'"), 400
        txn.type = trans_type
    if 'amount' in data:
        amount = parse_money(data.get('amount'), allow_zero=True)
        if amount is None:
            return jsonify(error='amount must be a non-negative finite number'), 400
        txn.amount = amount
    if 'account_id' in data:
        new_acc_id = data.get('account_id')
        new_acc = Account.query.filter_by(id=new_acc_id, user_id=uid).first()
        if new_acc is None:
            return jsonify(error='account not found or not yours'), 403
        if new_acc.id != txn.account_id:
            # reverse the old balance effect on the old account
            if account is not None:
                if old_type == 'income':
                    account.current_balance -= old_amount
                else:
                    account.current_balance += old_amount
            txn.account_id = new_acc.id
            # apply the new effect to the new account
            if txn.type == 'income':
                new_acc.current_balance += txn.amount
            else:
                new_acc.current_balance -= txn.amount
            account = None  # already handled above; skip the same-account block
    # If type/amount changed on the same account, adjust the balance.
    if account is not None and (txn.type != old_type or txn.amount != old_amount):
        if old_type == 'income':
            account.current_balance -= old_amount
        else:
            account.current_balance += old_amount
        if txn.type == 'income':
            account.current_balance += txn.amount
        else:
            account.current_balance -= txn.amount
    db.session.commit()
    return jsonify(
        id=txn.id, account_id=txn.account_id, type=txn.type, amount=float(txn.amount),
        category=txn.category, description=txn.description,
        person_name=txn.person_name, date=txn.date.isoformat()), 200


@api_bp.route('/transactions/<int:txn_id>', methods=['DELETE'])
def delete_transaction(txn_id):
    uid, err, code = _require_login()
    if err:
        return err, code
    txn = Transaction.query.filter_by(id=txn_id, user_id=uid).first()
    if txn is None:
        return jsonify(error='transaction not found'), 404
    account = Account.query.filter_by(id=txn.account_id, user_id=uid).first()
    if account is not None:
        if txn.type == 'income':
            account.current_balance -= txn.amount
        else:
            account.current_balance += txn.amount
        db.session.add(account)
    db.session.delete(txn)
    db.session.commit()
    return jsonify(deleted=txn_id), 200


# --- Payments / Debts / Budgets ---
@api_bp.route('/payments/<int:payment_id>', methods=['PUT'])
def update_payment(payment_id):
    uid, err, code = _require_login()
    if err:
        return err, code
    p = UpcomingPayment.query.filter_by(id=payment_id, user_id=uid).first()
    if p is None:
        return jsonify(error='payment not found'), 404
    data = request.get_json(silent=True) or {}
    if 'title' in data:
        t = (data.get('title') or '').strip()
        if not t:
            return jsonify(error='title cannot be empty'), 400
        p.title = t
    if 'amount' in data:
        amount = parse_money(data.get('amount'), allow_zero=True)
        if amount is None:
            return jsonify(error='amount must be a non-negative finite number'), 400
        p.amount = amount
    if 'due_date' in data:
        d = _parse_date(data.get('due_date'))
        if d is None:
            return jsonify(error='invalid due_date format (expected YYYY-MM-DD)'), 400
        p.due_date = d
    if 'category' in data:
        c = (data.get('category') or '').strip()
        if not c:
            return jsonify(error='category cannot be empty'), 400
        p.category = c
    if 'status' in data:
        s = data.get('status')
        if s not in ('pending', 'paid'):
            return jsonify(error="status must be 'pending' or 'paid'"), 400
        p.status = s
    db.session.commit()
    return jsonify(id=p.id, title=p.title, amount=float(p.amount),
                   due_date=p.due_date.isoformat(), status=p.status,
                   category=p.category), 200


@api_bp.route('/budgets/<int:budget_id>', methods=['PUT'])
def update_budget(budget_id):
    uid, err, code = _require_login()
    if err:
        return err, code
    b = Budget.query.filter_by(id=budget_id, user_id=uid).first()
    if b is None:
        return jsonify(error='budget not found'), 404
    data = request.get_json(silent=True) or {}
    if 'category' in data:
        c = (data.get('category') or '').strip()
        if not c:
            return jsonify(error='category cannot be empty'), 400
        b.category = c
    if 'limit_amount' in data:
        limit = parse_money(data.get('limit_amount'), allow_zero=True)
        if limit is None:
            return jsonify(error='limit_amount must be a non-negative finite number'), 400
        b.limit_amount = limit
    db.session.commit()
    return jsonify(id=b.id, category=b.category,
                   limit_amount=float(b.limit_amount), month=b.month.isoformat()), 200


@api_bp.route('/payments', methods=['GET'])
def list_payments():
    uid, err, code = _require_login()
    if err:
        return err, code
    items = UpcomingPayment.query.filter_by(user_id=uid)\
        .order_by(UpcomingPayment.due_date.asc()).all()
    return jsonify([
        {'id': p.id, 'title': p.title, 'amount': float(p.amount),
         'due_date': p.due_date.isoformat(), 'status': p.status,
         'category': p.category, 'direction': p.direction,
         'counterparty': p.counterparty}
        for p in items
    ])


@api_bp.route('/debts', methods=['GET'])
def list_debts():
    uid, err, code = _require_login()
    if err:
        return err, code
    from sqlalchemy import or_
    items = UpcomingPayment.query.filter(
        UpcomingPayment.user_id == uid,
        or_(
            debt_category_filter(UpcomingPayment.category),
            UpcomingPayment.direction == 'receivable',
        ),
    ).order_by(UpcomingPayment.due_date.asc()).all()
    return jsonify([
        {'id': p.id, 'title': p.title, 'amount': float(p.amount),
         'due_date': p.due_date.isoformat(), 'status': p.status,
         'category': p.category, 'direction': p.direction,
         'counterparty': p.counterparty}
        for p in items
    ])


@api_bp.route('/budgets', methods=['GET'])
def list_budgets():
    uid, err, code = _require_login()
    if err:
        return err, code
    month = date.today().replace(day=1)
    items = Budget.query.filter_by(user_id=uid, month=month).all()
    return jsonify([
        {'id': b.id, 'category': b.category, 'limit_amount': float(b.limit_amount),
         'month': b.month.isoformat()}
        for b in items
    ])


# --- CSV Export ---
@api_bp.route('/export/csv', methods=['GET'])
def export_csv():
    uid, err, code = _require_login()
    if err:
        return err, code
    q = Transaction.query.filter_by(user_id=uid)
    start = _parse_date(request.args.get('start_date'))
    end = _parse_date(request.args.get('end_date'))
    cat = request.args.get('category')
    acc = request.args.get('account_id')
    if start:
        q = q.filter(Transaction.date >= start)
    if end:
        q = q.filter(Transaction.date <= end)
    if cat:
        q = q.filter(Transaction.category == cat)
    if acc:
        try:
            q = q.filter(Transaction.account_id == int(acc))
        except (TypeError, ValueError):
            return jsonify(error='account_id must be an integer'), 400
    items = q.order_by(Transaction.date.desc()).all()

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['ID', 'Account', 'Type', 'Amount', 'Category',
                     'Description', 'Person', 'Date'])
    for t in items:
        writer.writerow([
            t.id,
            csv_safe_cell(t.account.name),
            csv_safe_cell(t.type),
            t.amount,
            csv_safe_cell(t.category),
            csv_safe_cell(t.description or ''),
            csv_safe_cell(t.person_name or ''),
            t.date.isoformat(),
        ])
    return Response(
        out.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': 'attachment; filename=transactions.csv'},
    )
