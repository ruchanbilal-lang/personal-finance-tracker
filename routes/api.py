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
from datetime import date, datetime, timedelta
from flask import Blueprint, request, session, Response, jsonify
from sqlalchemy import func
from sqlalchemy.orm import joinedload
from models import (
    db, Account, ApiToken, Asset, Transaction, UpcomingPayment,
    Budget, SavingsGoal, RecurringTransaction, SmsInbox, User, to_money,
)
from routes._helpers import (
    csv_safe_cell, debt_category_filter, default_account,
    generate_api_token, parse_money, resolve_request_user_id,
)

api_bp = Blueprint('api', __name__)


def _require_login():
    """Return (uid, error_response, error_code). Supports session cookie or Bearer/X-API-Key."""
    uid, _ = resolve_request_user_id()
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
         'initial_balance': float(a.initial_balance), 'current_balance': float(a.current_balance),
         'credit_limit': float(a.credit_limit) if a.credit_limit is not None else None}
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
    credit_limit = None
    if data.get('credit_limit') not in (None, ''):
        credit_limit = parse_money(data.get('credit_limit'))
        if credit_limit is None:
            return jsonify(error='credit_limit must be a positive finite number'), 400
    acct = Account(user_id=uid, name=name[:100], type=acc_type[:50],
                   initial_balance=initial, current_balance=initial,
                   credit_limit=credit_limit)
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
        acct.name = name[:100]
    if 'type' in data:
        acc_type = (data.get('type') or '').strip()
        if not acc_type:
            return jsonify(error='type cannot be empty'), 400
        acct.type = acc_type[:50]
    if 'credit_limit' in data:
        if data.get('credit_limit') in (None, ''):
            acct.credit_limit = None
        else:
            cl = parse_money(data.get('credit_limit'))
            if cl is None:
                return jsonify(error='credit_limit must be a positive finite number'), 400
            acct.credit_limit = cl
    if 'is_default' in data:
        want_default = bool(data.get('is_default'))
        if want_default:
            Account.query.filter(
                Account.user_id == uid, Account.id != acct.id, Account.is_default.is_(True)
            ).update({'is_default': False})
        acct.is_default = want_default
    db.session.commit()
    return jsonify(
        id=acct.id, name=acct.name, type=acct.type, is_default=acct.is_default,
        credit_limit=float(acct.credit_limit) if acct.credit_limit is not None else None,
    ), 200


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
    txn_type = (request.args.get('type') or '').strip()
    search_q = (request.args.get('q') or '').strip()
    if start:
        q = q.filter(Transaction.date >= start)
    if end:
        q = q.filter(Transaction.date <= end)
    if cat:
        q = q.filter(Transaction.category == cat)
    if txn_type in ('income', 'expense'):
        q = q.filter(Transaction.type == txn_type)
    if acc:
        try:
            q = q.filter(Transaction.account_id == int(acc))
        except (TypeError, ValueError):
            return jsonify(error='account_id must be an integer'), 400
    if search_q:
        from sqlalchemy import or_
        like = f'%{search_q}%'
        q = q.filter(or_(
            Transaction.description.ilike(like),
            Transaction.category.ilike(like),
            Transaction.person_name.ilike(like),
        ))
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
    raw_date = data.get('date')
    if raw_date:
        parsed_date = _parse_date(raw_date)
        if parsed_date is None:
            return jsonify(error='invalid date format (expected YYYY-MM-DD)'), 400
    else:
        parsed_date = date.today()
    txn = Transaction(
        user_id=uid,
        account_id=account_id,
        type=trans_type,
        amount=amount,
        category=((data.get('category') or '').strip() or 'General')[:50],
        description=(data.get('description') or '').strip()[:200],
        person_name=(data.get('person_name') or '').strip()[:100],
        date=parsed_date,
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
    q = Transaction.query.options(joinedload(Transaction.account)).filter_by(user_id=uid)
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


# --- Savings Goals & Summary API ---
@api_bp.route('/goals', methods=['GET'])
def list_goals():
    uid, err, code = _require_login()
    if err:
        return err, code
    items = SavingsGoal.query.filter_by(user_id=uid).order_by(SavingsGoal.id.desc()).all()
    return jsonify([
        {
            'id': g.id,
            'name': g.name,
            'category': g.category,
            'target_amount': float(g.target_amount),
            'current_amount': float(g.current_amount),
            'target_date': g.target_date.isoformat() if g.target_date else None,
        }
        for g in items
    ])


@api_bp.route('/goals', methods=['POST'])
def create_goal():
    uid, err, code = _require_login()
    if err:
        return err, code
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    target = parse_money(data.get('target_amount'))
    current = parse_money(data.get('current_amount', 0), allow_zero=True)
    if not name or target is None or current is None:
        return jsonify(error='name and valid target_amount/current_amount are required'), 400
    g = SavingsGoal(
        user_id=uid,
        name=name[:100],
        target_amount=target,
        current_amount=current,
        category=(data.get('category') or 'Birikim').strip()[:50] or 'Birikim',
        target_date=_parse_date(data.get('target_date')),
    )
    db.session.add(g)
    db.session.commit()
    return jsonify(id=g.id), 201


@api_bp.route('/goals/<int:goal_id>', methods=['PUT'])
def update_goal(goal_id):
    uid, err, code = _require_login()
    if err:
        return err, code
    g = SavingsGoal.query.filter_by(id=goal_id, user_id=uid).first()
    if g is None:
        return jsonify(error='goal not found'), 404
    data = request.get_json(silent=True) or {}
    if 'name' in data:
        name = (data.get('name') or '').strip()
        if not name:
            return jsonify(error='name cannot be empty'), 400
        g.name = name[:100]
    if 'target_amount' in data:
        t = parse_money(data.get('target_amount'))
        if t is None:
            return jsonify(error='target_amount must be a positive finite number'), 400
        g.target_amount = t
    if 'current_amount' in data:
        c = parse_money(data.get('current_amount'), allow_zero=True)
        if c is None:
            return jsonify(error='current_amount must be a non-negative finite number'), 400
        g.current_amount = c
    if 'category' in data:
        cat = (data.get('category') or '').strip()
        if cat:
            g.category = cat[:50]
    if 'target_date' in data:
        g.target_date = _parse_date(data.get('target_date'))
    db.session.commit()
    return jsonify(
        id=g.id, name=g.name, category=g.category,
        target_amount=float(g.target_amount), current_amount=float(g.current_amount),
        target_date=g.target_date.isoformat() if g.target_date else None,
    ), 200


@api_bp.route('/goals/<int:goal_id>', methods=['DELETE'])
def delete_goal(goal_id):
    uid, err, code = _require_login()
    if err:
        return err, code
    g = SavingsGoal.query.filter_by(id=goal_id, user_id=uid).first()
    if g is None:
        return jsonify(error='goal not found'), 404
    db.session.delete(g)
    db.session.commit()
    return jsonify(deleted=goal_id), 200


@api_bp.route('/summary', methods=['GET'])
def api_summary():
    uid, err, code = _require_login()
    if err:
        return err, code
    today = date.today()
    month_start = today.replace(day=1)
    total_balance = to_money(db.session.query(func.sum(Account.current_balance)).filter(
        Account.user_id == uid
    ).scalar() or 0)
    month_income = to_money(db.session.query(func.sum(Transaction.amount)).filter(
        Transaction.user_id == uid, Transaction.type == 'income',
        Transaction.category != 'Transfer',
        Transaction.date >= month_start, Transaction.date <= today,
    ).scalar() or 0)
    month_expense = to_money(db.session.query(func.sum(Transaction.amount)).filter(
        Transaction.user_id == uid, Transaction.type == 'expense',
        Transaction.category != 'Transfer',
        Transaction.date >= month_start, Transaction.date <= today,
    ).scalar() or 0)
    pending_count = UpcomingPayment.query.filter_by(user_id=uid, status='pending').count()
    return jsonify(
        month=month_start.strftime('%Y-%m'),
        total_balance=float(total_balance),
        month_income=float(month_income),
        month_expense=float(month_expense),
        month_net=float(month_income - month_expense),
        pending_payments=pending_count,
    )


@api_bp.route('/forecast', methods=['GET'])
def api_forecast():
    """Return N-day cashflow forecast JSON (default 30, clamped 1..90)."""
    uid, err, code = _require_login()
    if err:
        return err, code
    from routes.reports import compute_cashflow_forecast
    try:
        days = max(1, min(90, int(request.args.get('days', 30))))
    except (TypeError, ValueError):
        days = 30
    fc = compute_cashflow_forecast(uid, days=days)
    return jsonify(
        days=fc['days'],
        start_balance=float(fc['start_balance']),
        end_balance=float(fc['end_balance']),
        min_balance=float(fc['min_balance']),
        min_balance_date=fc['min_balance_date'].isoformat(),
        projected_in=float(fc['projected_in']),
        projected_out=float(fc['projected_out']),
        cash_crunch=fc['cash_crunch'],
        overdue_count=fc['overdue_count'],
        overdue_total=float(fc['overdue_total']),
        events=[
            {
                'date': ev['date'].isoformat(),
                'title': ev['title'],
                'source': ev['source'],
                'delta': float(ev['delta']),
                'balance_after': float(ev['balance_after']),
            }
            for ev in fc['events']
        ],
    )


# --- Recurring Rules & Categories API (100% REST parity) ---
@api_bp.route('/recurring', methods=['GET'])
def api_list_recurring():
    uid, err, code = _require_login()
    if err:
        return err, code
    items = RecurringTransaction.query.filter_by(user_id=uid).order_by(RecurringTransaction.next_run_date.asc()).all()
    return jsonify([
        {
            'id': r.id, 'account_id': r.account_id, 'name': r.name, 'type': r.type,
            'amount': float(r.amount), 'category': r.category, 'description': r.description,
            'day_of_month': r.day_of_month, 'next_run_date': r.next_run_date.isoformat(),
            'active': r.active,
        }
        for r in items
    ])


@api_bp.route('/recurring', methods=['POST'])
def api_create_recurring():
    uid, err, code = _require_login()
    if err:
        return err, code
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    rtype = data.get('type')
    amt = parse_money(data.get('amount'))
    nrd = _parse_date(data.get('next_run_date')) or date.today()
    acct = Account.query.filter_by(id=data.get('account_id'), user_id=uid).first()
    if acct is None:
        return jsonify(error='account not found or not yours'), 403
    if not name or rtype not in ('income', 'expense') or amt is None:
        return jsonify(error='name, valid type and positive amount are required'), 400
    rule = RecurringTransaction(
        user_id=uid, account_id=acct.id, name=name[:100], type=rtype, amount=amt,
        category=((data.get('category') or '').strip() or 'Genel')[:50],
        description=((data.get('description') or '').strip()[:200] or None),
        day_of_month=nrd.day, next_run_date=nrd, active=bool(data.get('active', True)),
    )
    db.session.add(rule)
    db.session.commit()
    return jsonify(id=rule.id), 201


@api_bp.route('/recurring/<int:rule_id>', methods=['DELETE'])
def api_delete_recurring(rule_id):
    uid, err, code = _require_login()
    if err:
        return err, code
    rule = RecurringTransaction.query.filter_by(id=rule_id, user_id=uid).first()
    if rule is None:
        return jsonify(error='recurring rule not found'), 404
    db.session.delete(rule)
    db.session.commit()
    return jsonify(deleted=rule_id), 200


@api_bp.route('/categories', methods=['GET'])
def api_list_categories():
    uid, err, code = _require_login()
    if err:
        return err, code
    rows = db.session.query(
        Transaction.category,
        func.count(Transaction.id),
        func.sum(Transaction.amount),
    ).filter_by(user_id=uid).group_by(Transaction.category).order_by(Transaction.category.asc()).all()
    return jsonify([
        {'category': c, 'count': int(cnt), 'total_amount': float(to_money(tot or 0))}
        for c, cnt, tot in rows
    ])


# --- Assets / Portfolio API ---
@api_bp.route('/assets', methods=['GET'])
def api_list_assets():
    uid, err, code = _require_login()
    if err:
        return err, code
    items = Asset.query.filter_by(user_id=uid).order_by(Asset.id.asc()).all()
    return jsonify([
        {
            'id': a.id, 'name': a.name, 'asset_type': a.asset_type, 'symbol': a.symbol,
            'quantity': float(a.quantity), 'unit_cost': float(a.unit_cost),
            'current_price': float(a.current_price),
            'total_cost': float(a.total_cost), 'current_value': float(a.current_value),
            'profit_loss': float(a.profit_loss), 'notes': a.notes,
        }
        for a in items
    ])


@api_bp.route('/assets', methods=['POST'])
def api_create_asset():
    from routes.assets import VALID_ASSET_TYPES, parse_quantity
    uid, err, code = _require_login()
    if err:
        return err, code
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    atype = (data.get('asset_type') or 'gold').strip().lower()
    if atype not in VALID_ASSET_TYPES:
        atype = 'other'
    qty = parse_quantity(data.get('quantity'))
    unit_cost = parse_money(data.get('unit_cost', 0), allow_zero=True)
    current_price = parse_money(data.get('current_price', 0), allow_zero=True)
    if not name or qty is None or unit_cost is None or current_price is None:
        return jsonify(error='name, positive quantity, unit_cost and current_price are required'), 400
    asset = Asset(
        user_id=uid,
        name=name[:120],
        asset_type=atype,
        symbol=((data.get('symbol') or '').strip().upper()[:20] or None),
        quantity=qty,
        unit_cost=unit_cost,
        current_price=current_price,
        notes=((data.get('notes') or '').strip()[:240] or None),
    )
    db.session.add(asset)
    db.session.commit()
    return jsonify(id=asset.id, current_value=float(asset.current_value)), 201


@api_bp.route('/assets/<int:asset_id>', methods=['PUT'])
def api_update_asset(asset_id):
    from routes.assets import VALID_ASSET_TYPES, parse_quantity
    uid, err, code = _require_login()
    if err:
        return err, code
    asset = Asset.query.filter_by(id=asset_id, user_id=uid).first()
    if asset is None:
        return jsonify(error='asset not found'), 404
    data = request.get_json(silent=True) or {}
    if 'name' in data:
        name = (data.get('name') or '').strip()
        if not name:
            return jsonify(error='name cannot be empty'), 400
        asset.name = name[:120]
    if 'asset_type' in data:
        atype = (data.get('asset_type') or '').strip().lower()
        asset.asset_type = atype if atype in VALID_ASSET_TYPES else 'other'
    if 'symbol' in data:
        asset.symbol = (data.get('symbol') or '').strip().upper()[:20] or None
    if 'quantity' in data:
        qty = parse_quantity(data.get('quantity'))
        if qty is None:
            return jsonify(error='quantity must be positive'), 400
        asset.quantity = qty
    if 'unit_cost' in data:
        uc = parse_money(data.get('unit_cost'), allow_zero=True)
        if uc is None:
            return jsonify(error='invalid unit_cost'), 400
        asset.unit_cost = uc
    if 'current_price' in data:
        cp = parse_money(data.get('current_price'), allow_zero=True)
        if cp is None:
            return jsonify(error='invalid current_price'), 400
        asset.current_price = cp
    if 'notes' in data:
        asset.notes = (data.get('notes') or '').strip()[:240] or None
    db.session.commit()
    return jsonify(id=asset.id, current_value=float(asset.current_value)), 200


@api_bp.route('/assets/<int:asset_id>', methods=['DELETE'])
def api_delete_asset(asset_id):
    uid, err, code = _require_login()
    if err:
        return err, code
    asset = Asset.query.filter_by(id=asset_id, user_id=uid).first()
    if asset is None:
        return jsonify(error='asset not found'), 404
    db.session.delete(asset)
    db.session.commit()
    return jsonify(deleted=asset_id), 200


@api_bp.route('/rates', methods=['GET'])
def api_market_rates():
    """Return cached live FX (TCMB) & Gold TRY rates for mobile/web clients."""
    from services.market_rates import fetch_live_rates
    uid, err, code = _require_login()
    if err:
        return err, code
    force = request.args.get('refresh') == '1'
    res = fetch_live_rates(force_refresh=force)
    status_code = 200 if res.get('ok') else 503
    return jsonify(
        ok=res['ok'],
        source=res['source'],
        fetched_at=res['fetched_at'],
        error=res['error'],
        rates={k: float(v) for k, v in (res.get('rates') or {}).items()},
    ), status_code


# --- Mobile Token Auth & Bank SMS Webhook ---
@api_bp.route('/auth/token', methods=['POST'])
def api_issue_token():
    """Stateless mobile / automation login: exchange username+password for a Bearer/API token."""
    try:
        from app import _client_ip, _rate_limit_active, _rate_limited
        if _rate_limit_active() and _rate_limited(f"tok:{_client_ip()}"):
            return jsonify(error='too many attempts; retry later'), 429
    except ImportError:
        pass

    data = request.get_json(silent=True) or {}
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    device_name = (data.get('device_name') or 'Mobil Uygulama').strip()[:80] or 'Mobil Uygulama'
    if not username or not password:
        return jsonify(error='username and password are required'), 400
    user = User.query.filter_by(username=username).first()
    if not user or not user.check_password(password):
        return jsonify(error='invalid credentials'), 401

    raw, digest, prefix = generate_api_token()
    tok = ApiToken(user_id=user.id, name=device_name, token_hash=digest, prefix=prefix)
    db.session.add(tok)
    db.session.commit()
    return jsonify(
        token=raw,
        prefix=prefix,
        user={'id': user.id, 'username': user.username, 'email': user.email},
    ), 201


def _match_account_by_sms(uid: int, parsed: dict):
    accounts = Account.query.filter_by(user_id=uid).order_by(
        Account.is_default.desc(), Account.id.asc()
    ).all()
    if not accounts:
        return None
    bank = (parsed.get('bank') or '').strip()
    bank_token = bank.split()[0].lower() if bank else ''
    last4 = (parsed.get('card_last4') or '').strip()
    for acc in accounts:
        name_l = (acc.name or '').lower()
        if last4 and last4 in name_l:
            return acc
    if bank_token:
        for acc in accounts:
            if bank_token in (acc.name or '').lower():
                return acc
    return default_account(uid)


@api_bp.route('/sms-webhook', methods=['POST'])
def api_sms_webhook():
    """Receive bank SMS forwarded from iPhone Shortcuts / Android MacroDroid / Tasker."""
    from services.sms_parser import is_noise_message, parse_bank_sms

    uid, err, code = _require_login()
    if err:
        return err, code

    body = request.get_json(silent=True) or {}
    message = (
        body.get('message')
        or body.get('text')
        or request.form.get('message')
        or request.form.get('text')
        or ''
    ).strip()
    if not message:
        return jsonify(error='message is required'), 400

    # Never store OTP / security codes in DB.
    if is_noise_message(message):
        return jsonify(ok=True, ignored=True, reason='otp_or_security_code'), 200

    source = (body.get('source') or request.form.get('source') or 'webhook').strip()[:40]
    raw_auto = body.get('auto_commit', request.form.get('auto_commit', True))
    if isinstance(raw_auto, str):
        auto_commit = raw_auto.strip().lower() not in ('0', 'false', 'no', 'off')
    else:
        auto_commit = bool(raw_auto)

    parsed = parse_bank_sms(message)
    sms_amount = parse_money(parsed.get('amount'))
    direction = parsed.get('direction') if parsed.get('direction') in ('income', 'expense') else 'expense'
    txn_date = parsed.get('date') or date.today()

    raw_acc_id = body.get('account_id') or request.form.get('account_id')
    if raw_acc_id not in (None, ''):
        try:
            account = Account.query.filter_by(id=int(raw_acc_id), user_id=uid).first()
        except (TypeError, ValueError):
            account = None
    else:
        account = _match_account_by_sms(uid, parsed)

    is_dup = False
    if sms_amount is not None:
        is_dup = Transaction.query.filter(
            Transaction.user_id == uid,
            Transaction.type == direction,
            Transaction.amount == sms_amount,
            Transaction.date >= txn_date - timedelta(days=1),
            Transaction.date <= txn_date + timedelta(days=1),
        ).first() is not None

    if auto_commit and sms_amount is not None and account is not None and not is_dup:
        category = (parsed.get('category_tr') or parsed.get('category') or 'Market')[:50]
        parts = []
        if parsed.get('bank'):
            parts.append(parsed['bank'])
        if parsed.get('merchant'):
            parts.append(parsed['merchant'])
        desc = ('SMS: ' + ' — '.join(parts)) if parts else ('SMS: ' + ('Gelen' if direction == 'income' else 'Harcama'))
        txn = Transaction(
            user_id=uid,
            account_id=account.id,
            type=direction,
            amount=sms_amount,
            category=category,
            description=desc[:200],
            date=txn_date,
        )
        db.session.add(txn)
        if direction == 'income':
            account.current_balance += sms_amount
        else:
            account.current_balance -= sms_amount
        db.session.add(account)
        db.session.add(SmsInbox(user_id=uid, raw_text=message[:2000], source=source, status='imported'))
        db.session.commit()
        return jsonify(
            ok=True,
            committed=True,
            transaction_id=txn.id,
            account=account.name,
            amount=float(sms_amount),
            type=direction,
            category=txn.category,
        ), 201

    inbox = SmsInbox(user_id=uid, raw_text=message[:2000], source=source, status='pending')
    db.session.add(inbox)
    db.session.commit()
    return jsonify(
        ok=True,
        committed=False,
        inbox_id=inbox.id,
        duplicate=is_dup,
    ), 202
