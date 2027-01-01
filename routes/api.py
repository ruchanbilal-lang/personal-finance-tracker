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
import base64
import calendar
import csv
import hashlib
import io
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from flask import Blueprint, current_app, request, session, Response, jsonify
from sqlalchemy import func
from sqlalchemy.orm import joinedload
from models import (
    db, Account, ApiToken, Asset, Transaction, UpcomingPayment,
    Budget, SavingsGoal, RecurringTransaction, SmsInbox,
    SharedVault, SharedVaultMember, SharedVaultTransaction, User, to_money,
)
from routes._helpers import (
    csv_safe_cell, debt_category_filter, default_account,
    extract_bearer_or_api_key, generate_api_token, has_token_header,
    parse_money, resolve_request_user_id,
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


@api_bp.route('/app-version', methods=['GET'])
def api_app_version():
    """Public mobile app version manifest for in-app update checks."""
    import os
    latest_version = os.environ.get('FPU_MOBILE_VERSION', '1.5.0').strip() or '1.5.0'
    try:
        latest_build = int(os.environ.get('FPU_MOBILE_BUILD', '8'))
    except ValueError:
        latest_build = 8
    try:
        min_build = int(os.environ.get('FPU_MOBILE_MIN_BUILD', '1'))
    except ValueError:
        min_build = 1
    force_update = os.environ.get('FPU_MOBILE_FORCE_UPDATE', '').strip().lower() in ('1', 'true', 'yes')
    apk_url = os.environ.get(
        'FPU_MOBILE_APK_URL',
        'https://github.com/ruchanbilal-lang/personal-finance-tracker/releases/latest/download/FinansTakip-Android-arm64.apk',
    ).strip()
    apk_url_armv7 = os.environ.get(
        'FPU_MOBILE_APK_URL_ARMV7',
        'https://github.com/ruchanbilal-lang/personal-finance-tracker/releases/latest/download/FinansTakip-Android-armv7.apk',
    ).strip()
    releases_url = os.environ.get(
        'FPU_MOBILE_RELEASES_URL',
        'https://github.com/ruchanbilal-lang/personal-finance-tracker/releases/latest',
    ).strip()
    release_notes = os.environ.get(
        'FPU_MOBILE_RELEASE_NOTES',
        'ARMA Kasam v1.5.0: Yeni Altın Kasa ikonu & marka yenilemesi, Aile & Ortak Kasa paylaşımı, Parmak İzi / Yüz Tanıma kilidi, 0 ₺ Akşam Sesli Giriş & Fatura Hatırlatıcıları ve Google ile Giriş altyapısı!',
    ).strip()
    return jsonify(
        platform='android',
        app_name='ARMA Kasam',
        latest_version=latest_version,
        latest_build=latest_build,
        min_supported_build=min_build,
        force_update=force_update,
        apk_url=apk_url,
        apk_url_armv7=apk_url_armv7,
        releases_url=releases_url,
        release_notes=release_notes,
    ), 200


# --- Accounts ---
@api_bp.route('/accounts', methods=['GET'])
def list_accounts():
    from services.finance_insights import compute_card_min_payment, is_credit_card_account
    uid, err, code = _require_login()
    if err:
        return err, code
    accounts = Account.query.filter_by(user_id=uid).order_by(
        Account.is_default.desc(), Account.id.asc()
    ).all()
    out = []
    for a in accounts:
        mp = compute_card_min_payment(a) if is_credit_card_account(a) else None
        out.append({
            'id': a.id, 'name': a.name, 'type': a.type, 'is_default': bool(a.is_default),
            'initial_balance': float(a.initial_balance), 'current_balance': float(a.current_balance),
            'credit_limit': float(a.credit_limit) if a.credit_limit is not None else None,
            'statement_day': a.statement_day, 'due_day': a.due_day,
            'min_payment_rate': a.min_payment_rate,
            'min_payment_rate_effective': mp['rate'] if mp else None,
            'min_payment_amount': float(mp['min_payment']) if mp else 0.0,
        })
    return jsonify(out)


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
    statement_day = None
    if data.get('statement_day') not in (None, ''):
        try:
            sd = int(data.get('statement_day'))
            if 1 <= sd <= 31:
                statement_day = sd
        except (TypeError, ValueError):
            pass
    due_day = None
    if data.get('due_day') not in (None, ''):
        try:
            dd = int(data.get('due_day'))
            if 1 <= dd <= 31:
                due_day = dd
        except (TypeError, ValueError):
            pass
    min_payment_rate = None
    if data.get('min_payment_rate') not in (None, ''):
        try:
            mr = int(data.get('min_payment_rate'))
            if 1 <= mr <= 100:
                min_payment_rate = mr
        except (TypeError, ValueError):
            pass
    acct = Account(user_id=uid, name=name[:100], type=acc_type[:50],
                   initial_balance=initial, current_balance=initial,
                   credit_limit=credit_limit, statement_day=statement_day,
                   due_day=due_day, min_payment_rate=min_payment_rate)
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
    if 'statement_day' in data:
        if data.get('statement_day') in (None, ''):
            acct.statement_day = None
        else:
            try:
                sd = int(data.get('statement_day'))
                acct.statement_day = sd if 1 <= sd <= 31 else None
            except (TypeError, ValueError):
                acct.statement_day = None
    if 'due_day' in data:
        if data.get('due_day') in (None, ''):
            acct.due_day = None
        else:
            try:
                dd = int(data.get('due_day'))
                acct.due_day = dd if 1 <= dd <= 31 else None
            except (TypeError, ValueError):
                acct.due_day = None
    if 'min_payment_rate' in data:
        if data.get('min_payment_rate') in (None, ''):
            acct.min_payment_rate = None
        else:
            try:
                mr = int(data.get('min_payment_rate'))
                acct.min_payment_rate = mr if 1 <= mr <= 100 else None
            except (TypeError, ValueError):
                acct.min_payment_rate = None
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
        statement_day=acct.statement_day, due_day=acct.due_day,
        min_payment_rate=acct.min_payment_rate,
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


@api_bp.route('/accounts/<int:account_id>/reconcile', methods=['POST'])
def reconcile_account_api(account_id):
    """Recompute account current_balance from initial_balance + all ledger transactions."""
    uid, err, code = _require_login()
    if err:
        return err, code
    acct = Account.query.filter_by(id=account_id, user_id=uid).first()
    if acct is None:
        return jsonify(error='account not found'), 404
    old_bal = to_money(acct.current_balance)
    inc = to_money(db.session.query(func.sum(Transaction.amount)).filter_by(
        user_id=uid, account_id=acct.id, type='income'
    ).scalar() or 0)
    exp = to_money(db.session.query(func.sum(Transaction.amount)).filter_by(
        user_id=uid, account_id=acct.id, type='expense'
    ).scalar() or 0)
    new_bal = to_money(to_money(acct.initial_balance) + inc - exp)
    acct.current_balance = new_bal
    db.session.commit()
    return jsonify(
        id=acct.id,
        old_balance=float(old_bal),
        current_balance=float(new_bal),
        delta=float(new_bal - old_bal),
    ), 200


# --- Transactions ---
@api_bp.route('/transactions', methods=['GET'])
def list_transactions():
    uid, err, code = _require_login()
    if err:
        return err, code
    q = Transaction.query.options(joinedload(Transaction.account)).filter_by(user_id=uid)
    start = _parse_date(request.args.get('start_date'))
    end = _parse_date(request.args.get('end_date'))
    cat = request.args.get('category')
    acc = request.args.get('account_id')
    txn_type = (request.args.get('type') or '').strip()
    scope_filter = (request.args.get('scope') or '').strip().lower()
    search_q = (request.args.get('q') or '').strip()
    if start:
        q = q.filter(Transaction.date >= start)
    if end:
        q = q.filter(Transaction.date <= end)
    if cat:
        q = q.filter(Transaction.category == cat)
    if txn_type in ('income', 'expense'):
        q = q.filter(Transaction.type == txn_type)
    if scope_filter in ('personal', 'business'):
        q = q.filter(Transaction.scope == scope_filter)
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
    q = q.order_by(Transaction.date.desc(), Transaction.id.desc())
    raw_offset = request.args.get('offset')
    raw_limit = request.args.get('limit')
    if raw_offset:
        try:
            q = q.offset(max(0, int(raw_offset)))
        except (TypeError, ValueError):
            return jsonify(error='offset must be an integer'), 400
    if raw_limit:
        try:
            q = q.limit(max(1, min(500, int(raw_limit))))
        except (TypeError, ValueError):
            return jsonify(error='limit must be an integer'), 400
    items = q.all()
    return jsonify([
        {'id': t.id, 'account_id': t.account_id,
         'account_name': t.account.name if t.account else '',
         'type': t.type, 'amount': float(t.amount),
         'category': t.category, 'description': t.description,
         'person_name': t.person_name,
         'scope': getattr(t, 'scope', None) or 'personal',
         'date': t.date.isoformat()}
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
    scope = (data.get('scope') or 'personal').strip().lower()
    if scope not in ('personal', 'business'):
        scope = 'personal'
    txn = Transaction(
        user_id=uid,
        account_id=account_id,
        type=trans_type,
        amount=amount,
        category=((data.get('category') or '').strip() or 'General')[:50],
        description=(data.get('description') or '').strip()[:200],
        person_name=(data.get('person_name') or '').strip()[:100],
        scope=scope,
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
    if 'scope' in data:
        sc = (data.get('scope') or '').strip().lower()
        if sc in ('personal', 'business'):
            txn.scope = sc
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
    today = date.today()
    items = UpcomingPayment.query.filter_by(user_id=uid)\
        .order_by(UpcomingPayment.due_date.asc()).all()
    return jsonify([
        {'id': p.id, 'title': p.title, 'amount': float(p.amount),
         'paid_amount': float(to_money(p.paid_amount or 0)),
         'remaining_amount': float(p.remaining_amount),
         'due_date': p.due_date.isoformat(), 'status': p.status,
         'category': p.category, 'direction': p.direction,
         'counterparty': p.counterparty, 'is_recurring': bool(p.is_recurring),
         'is_overdue': p.status == 'pending' and p.due_date < today}
        for p in items
    ])


@api_bp.route('/payments', methods=['POST'])
def create_payment():
    uid, err, code = _require_login()
    if err:
        return err, code
    data = request.get_json(silent=True) or {}
    title = (data.get('title') or '').strip()
    amount = parse_money(data.get('amount'))
    due_date = _parse_date(data.get('due_date')) or date.today()
    category = ((data.get('category') or '').strip() or 'Faturalar')[:50]
    direction = (data.get('direction') or 'payable').strip().lower()
    if direction not in ('payable', 'receivable'):
        direction = 'payable'
    counterparty = (data.get('counterparty') or '').strip()[:100] or None
    is_recurring = bool(data.get('is_recurring', False))
    if not title or amount is None:
        return jsonify(error='title and positive amount are required'), 400
    p = UpcomingPayment(
        user_id=uid,
        title=title[:100],
        amount=amount,
        due_date=due_date,
        status='pending',
        category=category,
        direction=direction,
        counterparty=counterparty,
        is_recurring=is_recurring,
    )
    db.session.add(p)
    db.session.commit()
    return jsonify(
        id=p.id, title=p.title, amount=float(p.amount),
        due_date=p.due_date.isoformat(), status=p.status,
        category=p.category, direction=p.direction,
        counterparty=p.counterparty, is_recurring=bool(p.is_recurring),
    ), 201


@api_bp.route('/payments/<int:payment_id>', methods=['DELETE'])
def delete_payment_api(payment_id):
    uid, err, code = _require_login()
    if err:
        return err, code
    p = UpcomingPayment.query.filter_by(id=payment_id, user_id=uid).first()
    if p is None:
        return jsonify(error='payment not found'), 404
    db.session.delete(p)
    db.session.commit()
    return jsonify(deleted=payment_id), 200


@api_bp.route('/payments/<int:payment_id>/pay', methods=['POST'])
def pay_payment_api(payment_id):
    """Mark a payment paid, post its ledger Transaction, and clone if recurring."""
    from routes.payments import _add_one_month
    uid, err, code = _require_login()
    if err:
        return err, code
    p = UpcomingPayment.query.filter_by(id=payment_id, user_id=uid).first()
    if p is None:
        return jsonify(error='payment not found'), 404
    if p.status == 'paid':
        return jsonify(error='payment is already paid'), 409
    data = request.get_json(silent=True) or {}
    raw_acc_id = data.get('account_id')
    if raw_acc_id not in (None, ''):
        try:
            acct = Account.query.filter_by(id=int(raw_acc_id), user_id=uid).first()
        except (TypeError, ValueError):
            acct = None
        if acct is None:
            return jsonify(error='account not found or not yours'), 403
    else:
        acct = default_account(uid)

    pay_amt = p.remaining_amount if p.remaining_amount > 0 else to_money(p.amount)
    p.paid_amount = to_money(p.amount)
    p.status = 'paid'
    txn = None
    if acct is not None and pay_amt > 0:
        is_receivable = (p.direction == 'receivable')
        txn_type = 'income' if is_receivable else 'expense'
        txn = Transaction(
            user_id=uid,
            account_id=acct.id,
            type=txn_type,
            amount=pay_amt,
            category=p.category or 'Faturalar',
            description=(('Tahsilat: %s' if is_receivable else 'Ödeme: %s') % p.title)[:200],
            person_name=(p.counterparty or '')[:100],
            date=date.today(),
        )
        db.session.add(txn)
        if is_receivable:
            acct.current_balance += pay_amt
        else:
            acct.current_balance -= pay_amt

    next_created = None
    if p.is_recurring:
        next_due = _add_one_month(p.due_date)
        next_created = UpcomingPayment(
            user_id=uid,
            title=p.title,
            amount=p.amount,
            due_date=next_due,
            status='pending',
            category=p.category,
            direction=p.direction,
            counterparty=p.counterparty,
            is_recurring=True,
        )
        db.session.add(next_created)

    db.session.commit()
    return jsonify(
        ok=True,
        payment_id=p.id,
        transaction_id=txn.id if txn else None,
        next_payment_id=next_created.id if next_created else None,
    ), 200


@api_bp.route('/payments/<int:payment_id>/partial-pay', methods=['POST'])
def partial_pay_payment_api(payment_id):
    """Record a partial payment/collection on a debt or upcoming payment."""
    uid, err, code = _require_login()
    if err:
        return err, code
    p = UpcomingPayment.query.filter_by(id=payment_id, user_id=uid).first()
    if p is None:
        return jsonify(error='payment not found'), 404
    if p.status == 'paid' or p.remaining_amount <= 0:
        return jsonify(error='Bu kayıt zaten tamamen ödenmiş.'), 409

    data = request.get_json(silent=True) or {}
    part_amt = parse_money(data.get('amount'))
    if part_amt is None or part_amt <= 0:
        return jsonify(error='Geçerli pozitif bir kısmi tutar girin.'), 400
    if part_amt > p.remaining_amount:
        part_amt = p.remaining_amount

    raw_acc_id = data.get('account_id')
    if raw_acc_id not in (None, ''):
        try:
            acct = Account.query.filter_by(id=int(raw_acc_id), user_id=uid).first()
        except (TypeError, ValueError):
            acct = None
        if acct is None:
            return jsonify(error='account not found or not yours'), 403
    else:
        acct = default_account(uid)

    p.paid_amount = to_money((p.paid_amount or Decimal('0.00')) + part_amt)
    if p.remaining_amount <= Decimal('0.00'):
        p.paid_amount = to_money(p.amount)
        p.status = 'paid'

    txn = None
    if acct is not None:
        is_receivable = (p.direction == 'receivable')
        txn_type = 'income' if is_receivable else 'expense'
        prefix = 'Kısmi Tahsilat' if is_receivable else 'Kısmi Ödeme'
        txn = Transaction(
            user_id=uid,
            account_id=acct.id,
            type=txn_type,
            amount=part_amt,
            category=p.category or ('Alacak' if is_receivable else 'Borç'),
            description=f'{prefix}: {p.title}'[:200],
            person_name=(p.counterparty or '')[:100],
            date=date.today(),
        )
        db.session.add(txn)
        if is_receivable:
            acct.current_balance += part_amt
        else:
            acct.current_balance -= part_amt

    db.session.commit()
    return jsonify(
        ok=True,
        payment_id=p.id,
        status=p.status,
        paid_amount=float(p.paid_amount),
        remaining_amount=float(p.remaining_amount),
        transaction_id=txn.id if txn else None,
    ), 200


@api_bp.route('/cards/summary', methods=['GET'])
def api_cards_summary():
    """Credit card statement countdowns + 6-month installment load projection."""
    from services.finance_insights import compute_cards_and_installment_load
    uid, err, code = _require_login()
    if err:
        return err, code
    return jsonify(compute_cards_and_installment_load(uid)), 200


@api_bp.route('/demo/assistant', methods=['POST'])
def api_demo_assistant():
    """Public stateless Turkish voice/text assistant playground for Demo mode (zero DB writes)."""
    from services.assistant_parser import parse_assistant_command
    body = request.get_json(silent=True) or {}
    text = str(body.get('text') or '').strip()[:500]
    demo_accounts = [
        {'id': 1, 'name': 'Ziraat Maaş', 'type': 'bank', 'is_default': True},
        {'id': 2, 'name': 'Nakit Cüzdan', 'type': 'cash', 'is_default': False},
        {'id': 3, 'name': 'Garanti Bonus Kart', 'type': 'credit_card', 'is_default': False},
    ]
    parsed = parse_assistant_command(text=text, accounts=demo_accounts)
    if parsed['mode'] == 'delete':
        dq = parsed.get('delete_query') or {}
        amt_str = f" ({dq['amount']:.0f} TL)" if dq.get('amount') else ''
        return jsonify(
            ok=True,
            mode='delete',
            reply=f'🗑️ Demo Modu: Gerçek hesabında bu komut eşleşen kaydı{amt_str} bulup tek tık onayla siler ve bakiyeni anında düzeltir.',
            items=[],
            matches=[],
            demo=True,
        ), 200
    if parsed['mode'] == 'query':
        q = parsed.get('query') or {}
        metric = q.get('metric', 'summary')
        if metric == 'balance':
            reply = '💰 Demo Bakiyen: 26.150,00 ₺ (Ziraat: 28.500 ₺ · Nakit: 1.850 ₺ · Bonus Kart: -4.200 ₺)\n💎 Portföy: 48.200,00 ₺ (Net Servet: 74.350,00 ₺)'
        elif metric == 'expense':
            reply = '💸 Demo Bu Ay Giderin: 18.450,00 ₺. En yüksek kategori: Market (6.200,00 ₺).'
        else:
            reply = '📊 Demo Aylık Özeti:\n• Gelir: 42.000,00 ₺\n• Gider: 18.450,00 ₺\n• Net: +23.550,00 ₺\n• Günlük Güvenli Pay: 840,00 ₺'
        return jsonify(ok=True, mode='query', reply=reply, items=[], demo=True), 200
    return jsonify(
        ok=True,
        mode=parsed['mode'],
        reply=parsed['reply'],
        items=parsed['items'],
        demo=True,
    ), 200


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


def _compute_month_budgets(uid: int, month_start: date) -> list:
    if month_start.month == 12:
        next_month = month_start.replace(year=month_start.year + 1, month=1, day=1)
    else:
        next_month = month_start.replace(month=month_start.month + 1, day=1)
    items = Budget.query.filter_by(user_id=uid, month=month_start).order_by(Budget.category.asc()).all()
    spent_rows = db.session.query(
        Transaction.category,
        func.sum(Transaction.amount),
    ).filter(
        Transaction.user_id == uid,
        Transaction.type == 'expense',
        Transaction.category != 'Transfer',
        Transaction.date >= month_start,
        Transaction.date < next_month,
    ).group_by(Transaction.category).all()
    spent_map = {cat: to_money(tot or 0) for cat, tot in spent_rows}
    out = []
    for b in items:
        spent = spent_map.get(b.category, Decimal('0.00'))
        lim = to_money(b.limit_amount)
        pct = float((spent / lim) * 100) if lim > 0 else 0.0
        out.append({
            'id': b.id,
            'category': b.category,
            'limit_amount': float(lim),
            'spent': float(spent),
            'remaining': float(lim - spent),
            'percent': round(pct, 1),
            'month': b.month.isoformat(),
        })
    return out


@api_bp.route('/budgets', methods=['GET'])
def list_budgets():
    uid, err, code = _require_login()
    if err:
        return err, code
    raw_month = (request.args.get('month') or '').strip()
    month = date.today().replace(day=1)
    if raw_month:
        parsed_m = _parse_date(raw_month if len(raw_month) == 10 else f'{raw_month}-01')
        if parsed_m:
            month = parsed_m.replace(day=1)
    return jsonify(_compute_month_budgets(uid, month))


@api_bp.route('/budgets', methods=['POST'])
def create_budget_api():
    uid, err, code = _require_login()
    if err:
        return err, code
    data = request.get_json(silent=True) or {}
    category = (data.get('category') or '').strip()[:50]
    limit_amount = parse_money(data.get('limit_amount'))
    raw_month = (data.get('month') or '').strip()
    month = date.today().replace(day=1)
    if raw_month:
        parsed_m = _parse_date(raw_month if len(raw_month) == 10 else f'{raw_month}-01')
        if parsed_m:
            month = parsed_m.replace(day=1)
    if not category or limit_amount is None:
        return jsonify(error='category and positive limit_amount are required'), 400
    existing = Budget.query.filter_by(user_id=uid, category=category, month=month).first()
    if existing is not None:
        existing.limit_amount = limit_amount
        db.session.commit()
        return jsonify(
            id=existing.id, category=existing.category,
            limit_amount=float(existing.limit_amount), month=existing.month.isoformat(),
        ), 200
    b = Budget(user_id=uid, category=category, limit_amount=limit_amount, month=month)
    db.session.add(b)
    db.session.commit()
    return jsonify(
        id=b.id, category=b.category,
        limit_amount=float(b.limit_amount), month=b.month.isoformat(),
    ), 201


@api_bp.route('/budgets/<int:budget_id>', methods=['DELETE'])
def delete_budget_api(budget_id):
    uid, err, code = _require_login()
    if err:
        return err, code
    b = Budget.query.filter_by(id=budget_id, user_id=uid).first()
    if b is None:
        return jsonify(error='budget not found'), 404
    db.session.delete(b)
    db.session.commit()
    return jsonify(deleted=budget_id), 200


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
        '\ufeff' + out.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': 'attachment; filename=transactions.csv'},
    )


@api_bp.route('/export/json', methods=['GET'])
def export_json_api():
    """Authenticated portable JSON backup for mobile & API clients (excludes secrets)."""
    uid, err, code = _require_login()
    if err:
        return err, code
    user = db.session.get(User, uid)
    accounts = Account.query.filter_by(user_id=uid).order_by(Account.id.asc()).all()
    txns = Transaction.query.filter_by(user_id=uid).order_by(Transaction.date.desc(), Transaction.id.desc()).all()
    payments = UpcomingPayment.query.filter_by(user_id=uid).order_by(UpcomingPayment.due_date.asc()).all()
    budgets = Budget.query.filter_by(user_id=uid).order_by(Budget.month.desc()).all()
    goals = SavingsGoal.query.filter_by(user_id=uid).order_by(SavingsGoal.id.asc()).all()
    recurring = RecurringTransaction.query.filter_by(user_id=uid).order_by(RecurringTransaction.id.asc()).all()
    assets = Asset.query.filter_by(user_id=uid).order_by(Asset.id.asc()).all()
    return jsonify(
        exported_at=datetime.now(timezone.utc).isoformat(),
        version=2,
        user={
            'username': user.username,
            'email': user.email,
            'created_at': user.created_at.isoformat() if user.created_at else None,
        },
        accounts=[
            {
                'id': a.id, 'name': a.name, 'type': a.type, 'is_default': bool(a.is_default),
                'initial_balance': str(a.initial_balance), 'current_balance': str(a.current_balance),
                'credit_limit': str(a.credit_limit) if a.credit_limit is not None else None,
            }
            for a in accounts
        ],
        transactions=[
            {
                'id': t.id, 'account_id': t.account_id, 'type': t.type,
                'amount': str(t.amount), 'category': t.category,
                'description': t.description, 'person_name': t.person_name,
                'date': t.date.isoformat(),
            }
            for t in txns
        ],
        payments_and_debts=[
            {
                'id': p.id, 'title': p.title, 'amount': str(p.amount),
                'due_date': p.due_date.isoformat(), 'status': p.status,
                'category': p.category, 'direction': p.direction,
                'counterparty': p.counterparty, 'is_recurring': bool(p.is_recurring),
            }
            for p in payments
        ],
        budgets=[
            {'id': b.id, 'category': b.category, 'limit_amount': str(b.limit_amount), 'month': b.month.isoformat()}
            for b in budgets
        ],
        savings_goals=[
            {
                'id': g.id, 'name': g.name, 'target_amount': str(g.target_amount),
                'current_amount': str(g.current_amount), 'category': g.category,
                'target_date': g.target_date.isoformat() if g.target_date else None,
            }
            for g in goals
        ],
        recurring_transactions=[
            {
                'id': r.id, 'account_id': r.account_id, 'name': r.name, 'type': r.type,
                'amount': str(r.amount), 'category': r.category, 'description': r.description,
                'day_of_month': r.day_of_month, 'next_run_date': r.next_run_date.isoformat(),
                'active': bool(r.active),
            }
            for r in recurring
        ],
        assets=[
            {
                'id': a.id, 'name': a.name, 'asset_type': a.asset_type, 'symbol': a.symbol,
                'quantity': str(a.quantity), 'unit_cost': str(a.unit_cost),
                'current_price': str(a.current_price), 'notes': a.notes,
            }
            for a in assets
        ],
    ), 200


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
    assets = Asset.query.filter_by(user_id=uid).all()
    total_assets = sum((a.current_value for a in assets), Decimal('0.00'))
    return jsonify(
        month=month_start.strftime('%Y-%m'),
        total_balance=float(total_balance),
        total_assets=float(total_assets),
        combined_net_worth=float(total_balance + total_assets),
        month_income=float(month_income),
        month_expense=float(month_expense),
        month_net=float(month_income - month_expense),
        pending_payments=pending_count,
    )


@api_bp.route('/dashboard', methods=['GET'])
def api_dashboard():
    """Unified single-request mobile home payload."""
    from routes.assets import compute_portfolio_summary
    from routes.reports import compute_cashflow_forecast
    from services.finance_insights import (
        compute_cards_and_installment_load,
        compute_daily_safe_spend,
    )

    uid, err, code = _require_login()
    if err:
        return err, code
    today = date.today()
    month_start = today.replace(day=1)

    accounts = Account.query.filter_by(user_id=uid).order_by(
        Account.is_default.desc(), Account.id.asc()
    ).all()
    total_balance = sum((to_money(a.current_balance) for a in accounts), Decimal('0.00'))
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

    recent_txns = (
        Transaction.query.options(joinedload(Transaction.account))
        .filter_by(user_id=uid)
        .order_by(Transaction.date.desc(), Transaction.id.desc())
        .limit(10)
        .all()
    )
    upcoming = (
        UpcomingPayment.query
        .filter_by(user_id=uid, status='pending')
        .order_by(UpcomingPayment.due_date.asc())
        .limit(8)
        .all()
    )
    pending_payments_count = UpcomingPayment.query.filter_by(user_id=uid, status='pending').count()
    pending_sms_count = SmsInbox.query.filter_by(user_id=uid, status='pending').count()
    portfolio = compute_portfolio_summary(uid)
    fc = compute_cashflow_forecast(uid, days=30)
    budgets = _compute_month_budgets(uid, month_start)
    daily_safe_spend = compute_daily_safe_spend(uid, today)
    cards_summary = compute_cards_and_installment_load(uid, today)

    # Current-month expense breakdown by category (for mobile donut chart)
    cat_rows = db.session.query(
        Transaction.category,
        func.sum(Transaction.amount),
    ).filter(
        Transaction.user_id == uid,
        Transaction.type == 'expense',
        Transaction.category != 'Transfer',
        Transaction.date >= month_start,
        Transaction.date <= today,
    ).group_by(Transaction.category).all()
    cat_sorted = sorted(
        [(c or 'Genel', to_money(tot or 0)) for c, tot in cat_rows if to_money(tot or 0) > 0],
        key=lambda x: x[1],
        reverse=True,
    )
    cat_total = sum((amt for _, amt in cat_sorted), Decimal('0.00'))
    category_breakdown = [
        {
            'category': cat,
            'amount': float(amt),
            'share': round(float((amt / cat_total) * 100), 1) if cat_total > 0 else 0.0,
        }
        for cat, amt in cat_sorted
    ]

    # Last 6 calendar months income vs expense trend (for mobile bar chart)
    _TR_SHORT = ['', 'Oca', 'Şub', 'Mar', 'Nis', 'May', 'Haz', 'Tem', 'Ağu', 'Eyl', 'Eki', 'Kas', 'Ara']
    month_starts = []
    y, m = today.year, today.month
    for _ in range(6):
        month_starts.append(date(y, m, 1))
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    month_starts.reverse()
    six_start = month_starts[0]
    trend_txns = db.session.query(
        Transaction.date, Transaction.type, Transaction.amount
    ).filter(
        Transaction.user_id == uid,
        Transaction.category != 'Transfer',
        Transaction.date >= six_start,
        Transaction.date <= today,
    ).all()
    trend_map = {
        ms.strftime('%Y-%m'): {'income': Decimal('0.00'), 'expense': Decimal('0.00')}
        for ms in month_starts
    }
    for t_date, t_type, t_amt in trend_txns:
        key = t_date.strftime('%Y-%m')
        if key in trend_map and t_type in ('income', 'expense'):
            trend_map[key][t_type] += to_money(t_amt)
    monthly_trend = []
    for ms in month_starts:
        key = ms.strftime('%Y-%m')
        inc = trend_map[key]['income']
        exp = trend_map[key]['expense']
        monthly_trend.append({
            'month': key,
            'label': _TR_SHORT[ms.month],
            'income': float(inc),
            'expense': float(exp),
            'net': float(inc - exp),
        })

    from services.finance_insights import compute_card_min_payment, is_credit_card_account, summarize_liquid_and_cards
    liq_dash = summarize_liquid_and_cards(accounts)

    return jsonify(
        month=month_start.strftime('%Y-%m'),
        total_balance=float(total_balance),
        liquid_balance=float(liq_dash['liquid_balance']),
        card_debt_total=float(liq_dash['card_debt_total']),
        card_min_payment_total=float(liq_dash['card_min_payment_total']),
        cash_after_min_payment=float(liq_dash['cash_after_min_payment']),
        total_assets=float(portfolio['total_value']),
        combined_net_worth=float(total_balance + portfolio['total_value']),
        month_income=float(month_income),
        month_expense=float(month_expense),
        month_net=float(month_income - month_expense),
        pending_payments_count=pending_payments_count,
        pending_sms_count=pending_sms_count,
        daily_safe_spend=daily_safe_spend,
        cards_summary=cards_summary,
        category_breakdown=category_breakdown,
        monthly_trend=monthly_trend,
        portfolio={
            'count': portfolio['count'],
            'total_value': float(portfolio['total_value']),
            'total_cost': float(portfolio['total_cost']),
            'profit_loss': float(portfolio['profit_loss']),
            'profit_loss_pct': portfolio['profit_loss_pct'],
        },
        cashflow_alert={
            'cash_crunch': bool(fc['cash_crunch']),
            'min_balance': float(fc['min_balance']),
            'min_balance_date': fc['min_balance_date'].isoformat(),
            'overdue_count': fc['overdue_count'],
            'overdue_total': float(fc['overdue_total']),
        },
        accounts=[
            {
                'id': a.id, 'name': a.name, 'type': a.type,
                'is_default': bool(a.is_default),
                'initial_balance': float(a.initial_balance),
                'current_balance': float(a.current_balance),
                'credit_limit': float(a.credit_limit) if a.credit_limit is not None else None,
                'statement_day': a.statement_day,
                'due_day': a.due_day,
                'min_payment_rate': a.min_payment_rate,
                'min_payment_rate_effective': compute_card_min_payment(a)['rate'] if is_credit_card_account(a) else None,
                'min_payment_amount': float(compute_card_min_payment(a)['min_payment']) if is_credit_card_account(a) else 0.0,
            }
            for a in accounts
        ],
        recent_transactions=[
            {
                'id': t.id, 'account_id': t.account_id,
                'account_name': t.account.name if t.account else '',
                'type': t.type, 'amount': float(t.amount),
                'category': t.category, 'description': t.description,
                'person_name': t.person_name,
                'scope': getattr(t, 'scope', None) or 'personal',
                'date': t.date.isoformat(),
            }
            for t in recent_txns
        ],
        upcoming_payments=[
            {
                'id': p.id, 'title': p.title, 'amount': float(p.amount),
                'paid_amount': float(to_money(p.paid_amount or 0)),
                'remaining_amount': float(p.remaining_amount),
                'due_date': p.due_date.isoformat(), 'status': p.status,
                'category': p.category, 'direction': p.direction,
                'counterparty': p.counterparty, 'is_recurring': bool(p.is_recurring),
                'is_overdue': p.due_date < today,
            }
            for p in upcoming
        ],
        budgets=budgets,
    )


@api_bp.route('/transfer', methods=['POST'])
def api_transfer():
    """Atomic account-to-account transfer for mobile/API clients."""
    uid, err, code = _require_login()
    if err:
        return err, code
    data = request.get_json(silent=True) or {}
    from_id = data.get('from_account_id')
    to_id = data.get('to_account_id')
    amount = parse_money(data.get('amount'))
    if not from_id or not to_id or amount is None:
        return jsonify(error='from_account_id, to_account_id, and positive amount are required'), 400
    if int(from_id) == int(to_id):
        return jsonify(error='source and destination accounts must differ'), 400
    src = Account.query.filter_by(id=int(from_id), user_id=uid).first()
    dst = Account.query.filter_by(id=int(to_id), user_id=uid).first()
    if src is None or dst is None:
        return jsonify(error='account not found or not yours'), 403
    raw_date = data.get('date')
    txn_date = _parse_date(raw_date) if raw_date else date.today()
    if txn_date is None:
        return jsonify(error='invalid date format (expected YYYY-MM-DD)'), 400
    note = (data.get('description') or '').strip()
    out_desc = (f'Transfer -> {dst.name}' + (f': {note}' if note else ''))[:200]
    in_desc = (f'Transfer <- {src.name}' + (f': {note}' if note else ''))[:200]
    t_out = Transaction(
        user_id=uid, account_id=src.id, type='expense', amount=amount,
        category='Transfer', description=out_desc, date=txn_date,
    )
    t_in = Transaction(
        user_id=uid, account_id=dst.id, type='income', amount=amount,
        category='Transfer', description=in_desc, date=txn_date,
    )
    src.current_balance -= amount
    dst.current_balance += amount
    db.session.add_all([t_out, t_in, src, dst])
    db.session.commit()
    return jsonify(ok=True, out_id=t_out.id, in_id=t_in.id), 201


def _add_months_safe(d: date, months: int) -> date:
    """Shift a date forward by N months while clamping day to month length."""
    total_m = (d.month - 1) + months
    year = d.year + (total_m // 12)
    month = (total_m % 12) + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def split_installment_amounts(total_amount: Decimal, count: int) -> list:
    """Split a positive Decimal into N penny-exact parts whose sum == total_amount."""
    total = to_money(total_amount)
    base = (total / Decimal(count)).quantize(Decimal('0.01'), rounding=ROUND_DOWN)
    rem = to_money(total - (base * count))
    parts = [base for _ in range(count)]
    parts[0] = to_money(parts[0] + rem)
    return parts


def create_installment_plan(
    uid: int,
    account: Account,
    total_amount: Decimal,
    installments: int,
    category: str,
    description: str,
    start_date: date,
    person_name: str = '',
):
    """Create installment 1 as a live Transaction and installments 2..N as UpcomingPayments."""
    parts = split_installment_amounts(total_amount, installments)
    base_label = (description or category or 'Taksitli Harcama').strip()[:160]
    cat_clean = (category or 'Alışveriş').strip()[:50]
    person_clean = (person_name or '').strip()[:100]

    first_txn = Transaction(
        user_id=uid,
        account_id=account.id,
        type='expense',
        amount=parts[0],
        category=cat_clean,
        description=f'{base_label} (Taksit 1/{installments})'[:200],
        person_name=person_clean,
        date=start_date,
    )
    account.current_balance -= parts[0]
    db.session.add(first_txn)
    db.session.add(account)

    future_payments = []
    for idx in range(2, installments + 1):
        due = _add_months_safe(start_date, idx - 1)
        p = UpcomingPayment(
            user_id=uid,
            title=f'{base_label} (Taksit {idx}/{installments})'[:100],
            amount=parts[idx - 1],
            due_date=due,
            status='pending',
            category=cat_clean,
            direction='payable',
            counterparty=(person_clean or account.name)[:100],
            is_recurring=False,
        )
        db.session.add(p)
        future_payments.append(p)

    db.session.commit()
    return first_txn, future_payments, parts


@api_bp.route('/installments', methods=['POST'])
def api_create_installments():
    """Split a credit card / major expense across 2..36 monthly installments."""
    uid, err, code = _require_login()
    if err:
        return err, code
    data = request.get_json(silent=True) or {}
    raw_acc = data.get('account_id')
    try:
        acc_id = int(raw_acc)
    except (TypeError, ValueError):
        return jsonify(error='valid account_id is required'), 400
    account = Account.query.filter_by(id=acc_id, user_id=uid).first()
    if account is None:
        return jsonify(error='account not found or not yours'), 403

    total_amount = parse_money(data.get('total_amount') or data.get('amount'))
    if total_amount is None:
        return jsonify(error='total_amount must be a positive finite number'), 400
    try:
        count = int(data.get('installments') or 0)
    except (TypeError, ValueError):
        count = 0
    if count < 2 or count > 36:
        return jsonify(error='installments must be an integer between 2 and 36'), 400

    raw_date = data.get('start_date') or data.get('date')
    start_date = _parse_date(raw_date) if raw_date else date.today()
    if start_date is None:
        return jsonify(error='invalid start_date format (expected YYYY-MM-DD)'), 400

    first_txn, future_payments, parts = create_installment_plan(
        uid=uid,
        account=account,
        total_amount=total_amount,
        installments=count,
        category=(data.get('category') or 'Alışveriş').strip() or 'Alışveriş',
        description=(data.get('description') or '').strip(),
        start_date=start_date,
        person_name=(data.get('person_name') or '').strip(),
    )
    return jsonify(
        ok=True,
        installments=count,
        total_amount=float(total_amount),
        first_installment_amount=float(parts[0]),
        monthly_amount=float(parts[1]),
        first_transaction_id=first_txn.id,
        upcoming_payment_ids=[p.id for p in future_payments],
    ), 201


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


@api_bp.route('/recurring/<int:rule_id>', methods=['PUT', 'PATCH'])
def api_update_recurring(rule_id):
    uid, err, code = _require_login()
    if err:
        return err, code
    rule = RecurringTransaction.query.filter_by(id=rule_id, user_id=uid).first()
    if rule is None:
        return jsonify(error='recurring rule not found'), 404
    data = request.get_json(silent=True) or {}
    if 'active' in data:
        rule.active = bool(data['active'])
    if 'name' in data:
        name = (data.get('name') or '').strip()
        if name:
            rule.name = name[:100]
    if 'amount' in data:
        amt = parse_money(data.get('amount'))
        if amt is None:
            return jsonify(error='positive amount is required'), 400
        rule.amount = amt
    if 'category' in data:
        cat = (data.get('category') or '').strip()
        if cat:
            rule.category = cat[:50]
    if 'next_run_date' in data:
        nrd = _parse_date(data.get('next_run_date'))
        if nrd:
            rule.next_run_date = nrd
            rule.day_of_month = nrd.day
    db.session.commit()
    return jsonify(
        id=rule.id, account_id=rule.account_id, name=rule.name, type=rule.type,
        amount=float(rule.amount), category=rule.category, description=rule.description,
        day_of_month=rule.day_of_month, next_run_date=rule.next_run_date.isoformat(),
        active=bool(rule.active),
    ), 200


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
            'profit_loss': float(a.profit_loss),
            'storage_type': getattr(a, 'storage_type', None) or 'bank',
            'notes': a.notes,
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
    storage_type = (data.get('storage_type') or 'bank').strip().lower()
    if storage_type not in ('bank', 'physical'):
        storage_type = 'bank'
    asset = Asset(
        user_id=uid,
        name=name[:120],
        asset_type=atype,
        symbol=((data.get('symbol') or '').strip().upper()[:20] or None),
        quantity=qty,
        unit_cost=unit_cost,
        current_price=current_price,
        storage_type=storage_type,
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
    if 'storage_type' in data:
        st = (data.get('storage_type') or '').strip().lower()
        if st in ('bank', 'physical'):
            asset.storage_type = st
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
    ident = username.lower()
    user = User.query.filter(
        (db.func.lower(User.username) == ident) | (db.func.lower(User.email) == ident)
    ).first()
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

    raw_trimmed = message[:2000]
    recent_cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=10)
    existing_inbox = SmsInbox.query.filter(
        SmsInbox.user_id == uid,
        SmsInbox.status == 'pending',
        SmsInbox.raw_text == raw_trimmed,
        SmsInbox.received_at >= recent_cutoff,
    ).first()
    if existing_inbox is not None:
        return jsonify(
            ok=True,
            committed=False,
            inbox_id=existing_inbox.id,
            duplicate=True,
        ), 202

    inbox = SmsInbox(user_id=uid, raw_text=raw_trimmed, source=source, status='pending')
    db.session.add(inbox)
    db.session.commit()
    return jsonify(
        ok=True,
        committed=False,
        inbox_id=inbox.id,
        duplicate=is_dup,
    ), 202


@api_bp.route('/auth/register', methods=['POST'])
def api_register():
    """Stateless mobile registration: create account + issue Bearer API token."""
    try:
        from app import _client_ip, _rate_limit_active, _rate_limited
        if _rate_limit_active() and _rate_limited(f"reg_api:{_client_ip()}"):
            return jsonify(error='too many attempts; retry later'), 429
    except ImportError:
        pass

    data = request.get_json(silent=True) or {}
    username = (data.get('username') or '').strip()
    email = (data.get('email') or '').strip().lower()
    password = data.get('password') or ''
    device_name = (data.get('device_name') or 'Mobil Uygulama').strip()[:80] or 'Mobil Uygulama'
    create_default = bool(data.get('create_default_account', True))

    if not email or not password:
        return jsonify(error='email and password are required'), 400
    if '@' not in email or '.' not in email.split('@')[-1]:
        return jsonify(error='valid email is required'), 400
    from app import generate_username_from_email, validate_username
    if not username:
        username = generate_username_from_email(email)
    else:
        uname_err = validate_username(username)
        if uname_err:
            return jsonify(error=uname_err), 400
    if len(password) < 6:
        return jsonify(error='password must be at least 6 characters'), 400
    if User.query.filter(db.func.lower(User.username) == username.lower()).first():
        return jsonify(error='Bu kullanıcı adı zaten alınmış'), 409
    if User.query.filter(db.func.lower(User.email) == email).first():
        return jsonify(error='Bu e-posta adresi zaten kayıtlı'), 409

    user = User(username=username, email=email)
    user.set_password(password)
    db.session.add(user)
    db.session.flush()

    if create_default:
        db.session.add(Account(
            user_id=user.id,
            name='Nakit Cüzdan',
            type='cash',
            is_default=True,
            initial_balance=Decimal('0.00'),
            current_balance=Decimal('0.00'),
        ))

    raw, digest, prefix = generate_api_token()
    tok = ApiToken(user_id=user.id, name=device_name, token_hash=digest, prefix=prefix)
    db.session.add(tok)
    db.session.commit()
    return jsonify(
        token=raw,
        prefix=prefix,
        user={'id': user.id, 'username': user.username, 'email': user.email},
    ), 201


@api_bp.route('/auth/forgot-password', methods=['POST'])
def api_forgot_password():
    """Stateless mobile password-reset request endpoint."""
    import secrets
    from app import (
        _client_ip,
        _mail_transport_configured,
        _rate_limit_active,
        _rate_limited,
        _send_reset_email,
        _utcnow_naive,
    )
    if _rate_limit_active() and _rate_limited(f"fp_api:{_client_ip()}"):
        return jsonify(error='Çok fazla deneme. Lütfen 5 dakika sonra tekrar deneyin.'), 429

    data = request.get_json(silent=True) or {}
    email = (data.get('email') or '').strip()
    if not email or '@' not in email or '.' not in email.split('@')[-1]:
        return jsonify(error='Lütfen geçerli bir e-posta adresi girin.'), 400

    mail_ready = _mail_transport_configured()
    user = User.query.filter(db.func.lower(User.email) == email.lower()).first()
    if user:
        token = secrets.token_urlsafe(32)
        user.password_reset_token = token
        user.password_reset_sent_at = _utcnow_naive()
        db.session.commit()
        _send_reset_email(user.email, token)

    if mail_ready or not current_app.config.get('IS_PRODUCTION'):
        msg = (
            'Eğer bu e-posta adresi kayıtlıysa, şifre sıfırlama bağlantısı gönderildi. '
            'Gelen kutunuzu ve Spam klasörünüzü kontrol edin.'
        )
    else:
        msg = (
            'E-posta gönderim servisi şu an yapılandırılıyor. '
            'Acil destek için ruchanbilal@gmail.com adresine yazabilirsiniz.'
        )
    return jsonify(ok=True, mail_configured=mail_ready, message=msg), 200


@api_bp.route('/auth/me', methods=['GET'])
def api_auth_me():
    """Return authenticated user profile for mobile session verification."""
    uid, err, code = _require_login()
    if err:
        return err, code
    user = db.session.get(User, uid)
    if user is None:
        return jsonify(error='user not found'), 404
    return jsonify(
        user={
            'id': user.id,
            'username': user.username,
            'email': user.email,
            'created_at': user.created_at.isoformat() if user.created_at else None,
        },
        server_version='2.0',
    ), 200


@api_bp.route('/auth/logout', methods=['POST'])
def api_auth_logout():
    """Revoke the current Bearer/API token (or clear web session)."""
    uid, err, code = _require_login()
    if err:
        return err, code
    revoked = False
    if has_token_header():
        raw_token = extract_bearer_or_api_key()
        if raw_token:
            digest = hashlib.sha256(raw_token.encode('utf-8')).hexdigest()
            tok = ApiToken.query.filter_by(token_hash=digest, user_id=uid).first()
            if tok is not None:
                tok.revoked = True
                db.session.commit()
                revoked = True
    else:
        session.clear()
    return jsonify(ok=True, revoked=revoked), 200


@api_bp.route('/auth/password', methods=['POST', 'PUT'])
def api_auth_change_password():
    """Authenticated password change for mobile & API clients."""
    uid, err, code = _require_login()
    if err:
        return err, code
    user = db.session.get(User, uid)
    if user is None:
        return jsonify(error='Kullanıcı bulunamadı'), 404
    data = request.get_json(silent=True) or {}
    current_pw = data.get('current_password') or ''
    new_pw = data.get('new_password') or ''
    if not user.check_password(current_pw):
        return jsonify(error='Mevcut şifreniz hatalı.'), 400
    if len(new_pw) < 6:
        return jsonify(error='Yeni şifre en az 6 karakter olmalıdır.'), 400
    user.set_password(new_pw)
    db.session.commit()
    return jsonify(ok=True, message='Şifreniz başarıyla güncellendi.'), 200


@api_bp.route('/auth/email', methods=['PUT', 'POST'])
def api_auth_update_email():
    """Authenticated email update (case-insensitive unique) for mobile & API clients."""
    uid, err, code = _require_login()
    if err:
        return err, code
    user = db.session.get(User, uid)
    if user is None:
        return jsonify(error='Kullanıcı bulunamadı'), 404
    data = request.get_json(silent=True) or {}
    new_email = (data.get('email') or '').strip().lower()
    if (
        not new_email
        or len(new_email) > 120
        or ' ' in new_email
        or '@' not in new_email
        or '.' not in new_email.split('@')[-1]
    ):
        return jsonify(error='Lütfen geçerli bir e-posta adresi girin.'), 400
    conflict = User.query.filter(
        db.func.lower(User.email) == new_email,
        User.id != uid,
    ).first()
    if conflict is not None:
        return jsonify(error='Bu e-posta adresi başka bir hesapta kullanılıyor.'), 409
    user.email = new_email
    db.session.commit()
    return jsonify(
        ok=True,
        message='E-posta adresiniz güncellendi.',
        user={'id': user.id, 'username': user.username, 'email': user.email},
    ), 200


@api_bp.route('/auth/delete-account', methods=['POST', 'DELETE'])
def api_auth_delete_account():
    """Permanently delete the authenticated user and all cascaded data (Google Play policy)."""
    uid, err, code = _require_login()
    if err:
        return err, code
    user = db.session.get(User, uid)
    if user is None:
        return jsonify(error='Kullanıcı bulunamadı'), 404
    data = request.get_json(silent=True) or {}
    password = data.get('password') or data.get('confirm_password') or ''
    if not password or not user.check_password(password):
        return jsonify(error='Hesap silinemedi: mevcut şifreniz hatalı.'), 400
    db.session.delete(user)
    db.session.commit()
    session.clear()
    return jsonify(ok=True, deleted=True, message='Hesabınız ve tüm verileriniz kalıcı olarak silindi.'), 200


@api_bp.route('/assets/sync-rates', methods=['POST'])
def api_sync_asset_rates():
    """JSON endpoint to sync portfolio FX & Gold holdings with live TCMB/Spot rates."""
    from services.market_rates import fetch_live_rates, resolve_asset_rate

    uid, err, code = _require_login()
    if err:
        return err, code
    assets = Asset.query.filter_by(user_id=uid).all()
    if not assets:
        return jsonify(ok=True, updated_count=0, updated_names=[], message='Portföy varlığı yok.'), 200
    body = request.get_json(silent=True) or {}
    force = bool(body.get('force', False))
    res = fetch_live_rates(force_refresh=force)
    if not res.get('ok'):
        return jsonify(ok=False, error=res.get('error') or 'Kurlar alınamadı'), 503
    rates = res['rates']
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    updated_names = []
    for asset in assets:
        live_price = resolve_asset_rate(asset, rates)
        if live_price is not None and live_price > 0:
            asset.current_price = live_price
            asset.updated_at = now_naive
            updated_names.append(asset.name)
    if updated_names:
        db.session.commit()
    return jsonify(
        ok=True,
        updated_count=len(updated_names),
        updated_names=updated_names,
        source=res['source'],
        fetched_at=res['fetched_at'],
        rates={k: float(v) for k, v in rates.items()},
    ), 200


@api_bp.route('/sms-inbox', methods=['GET'])
def api_list_sms_inbox():
    """List pending bank SMS / notification inbox items with parsed previews."""
    from services.sms_parser import parse_bank_sms

    uid, err, code = _require_login()
    if err:
        return err, code
    rows = (
        SmsInbox.query
        .filter_by(user_id=uid, status='pending')
        .order_by(SmsInbox.received_at.desc())
        .limit(100)
        .all()
    )
    items = []
    for row in rows:
        parsed = parse_bank_sms(row.raw_text)
        amt = parse_money(parsed.get('amount'))
        direction = parsed.get('direction') if parsed.get('direction') in ('income', 'expense') else 'expense'
        txn_date = parsed.get('date') or date.today()
        matched_acc = _match_account_by_sms(uid, parsed)
        is_dup = False
        if amt is not None:
            is_dup = Transaction.query.filter(
                Transaction.user_id == uid,
                Transaction.type == direction,
                Transaction.amount == amt,
                Transaction.date >= txn_date - timedelta(days=1),
                Transaction.date <= txn_date + timedelta(days=1),
            ).first() is not None
        parts = [p for p in (parsed.get('bank'), parsed.get('merchant')) if p]
        desc = ('SMS: ' + ' — '.join(parts)) if parts else ('SMS: ' + ('Gelen' if direction == 'income' else 'Harcama'))
        items.append({
            'id': row.id,
            'raw_text': row.raw_text,
            'source': row.source,
            'received_at': row.received_at.isoformat() if row.received_at else None,
            'bank': parsed.get('bank'),
            'amount': float(amt) if amt is not None else None,
            'direction': direction,
            'category': parsed.get('category_tr') or parsed.get('category') or 'Market',
            'description': desc[:200],
            'date': txn_date.isoformat(),
            'account_id': matched_acc.id if matched_acc else None,
            'is_duplicate': is_dup,
        })
    return jsonify(ok=True, count=len(items), items=items), 200


@api_bp.route('/sms-inbox/<int:inbox_id>/dismiss', methods=['POST'])
def api_dismiss_sms_inbox(inbox_id):
    """Dismiss (ignore) a pending SmsInbox entry."""
    uid, err, code = _require_login()
    if err:
        return err, code
    row = SmsInbox.query.filter_by(id=inbox_id, user_id=uid).first()
    if row is None:
        return jsonify(error='inbox entry not found'), 404
    row.status = 'ignored'
    db.session.commit()
    return jsonify(ok=True, id=inbox_id, status='ignored'), 200


@api_bp.route('/statements/preview', methods=['POST'])
def api_statement_preview():
    """Bearer-compatible bank statement (.xlsx/.csv/.pdf) preview endpoint."""
    from services.statement_parser import infer_statement_category, parse_statement_file

    uid, err, code = _require_login()
    if err:
        return err, code
    payload = request.get_json(silent=True) or {}
    content_b64 = (payload.get('content_base64') or '').strip()
    filename = (payload.get('filename') or 'ekstre.csv').strip()
    card_mode = bool(payload.get('card_mode', False))
    skip_duplicates = bool(payload.get('skip_duplicates', True))

    if not content_b64:
        return jsonify(error='content_base64 is required'), 400
    try:
        raw_bytes = base64.b64decode(content_b64)
    except Exception:
        return jsonify(error='invalid base64 content'), 400

    items, perr = parse_statement_file(filename, raw_bytes, card_mode=card_mode)
    if perr:
        return jsonify(error=perr, items=[]), 400

    items = items[:500]
    seen = set()
    if skip_duplicates:
        raw_acc_id = payload.get('account_id')
        db_q = db.session.query(
            Transaction.date, Transaction.type, Transaction.amount, Transaction.description
        ).filter(Transaction.user_id == uid)
        if raw_acc_id not in (None, ''):
            try:
                owned = Account.query.filter_by(id=int(raw_acc_id), user_id=uid).first()
                if owned is not None:
                    db_q = db_q.filter(Transaction.account_id == owned.id)
            except (TypeError, ValueError):
                pass
        for r_date, r_type, r_amt, r_desc in db_q.all():
            seen.add((r_date.isoformat(), r_type, str(r_amt), (r_desc or '')[:200]))

    preview_items = []
    skipped_dup = 0
    for it in items:
        cat = (it.get('category') or infer_statement_category(it.get('description') or '', it['type']))[:50]
        row = {
            'date': it['date'].isoformat(),
            'type': it['type'],
            'amount': float(it['amount']),
            'amount_str': str(it['amount']),
            'category': cat,
            'description': (it.get('description') or '')[:200],
            'person': (it.get('person') or '')[:100],
            'skipped': False,
        }
        if skip_duplicates:
            key = (row['date'], row['type'], row['amount_str'], row['description'])
            if key in seen:
                row['skipped'] = True
                skipped_dup += 1
            seen.add(key)
        preview_items.append(row)

    return jsonify(
        ok=True,
        items=preview_items,
        count=len(preview_items),
        skipped_duplicate_count=skipped_dup,
    ), 200


@api_bp.route('/statements/commit', methods=['POST'])
def api_statement_commit():
    """Atomically commit reviewed bank statement rows into a user account."""
    uid, err, code = _require_login()
    if err:
        return err, code
    payload = request.get_json(silent=True) or {}
    raw_acc_id = payload.get('account_id')
    try:
        acc_id = int(raw_acc_id)
    except (TypeError, ValueError):
        return jsonify(error='valid account_id is required'), 400
    account = Account.query.filter_by(id=acc_id, user_id=uid).first()
    if account is None:
        return jsonify(error='account not found or not yours'), 403
    rows = payload.get('items') or []
    if not isinstance(rows, list) or not rows:
        return jsonify(error='items list is required'), 400

    imported = 0
    balance_delta = Decimal('0.00')
    for row in rows[:500]:
        if not isinstance(row, dict) or row.get('skipped'):
            continue
        amt = parse_money(row.get('amount'))
        if amt is None:
            continue
        txn_type = row.get('type') if row.get('type') in ('income', 'expense') else 'expense'
        txn_date = _parse_date(str(row.get('date') or '')[:10]) or date.today()
        cat = (str(row.get('category') or '').strip() or 'Genel')[:50]
        desc = (str(row.get('description') or '').strip())[:200]
        person = (str(row.get('person') or '').strip())[:100]
        db.session.add(Transaction(
            user_id=uid, account_id=account.id, type=txn_type, amount=amt,
            category=cat, description=desc, person_name=person, date=txn_date,
        ))
        balance_delta += amt if txn_type == 'income' else -amt
        imported += 1

    if imported == 0:
        db.session.rollback()
        return jsonify(error='no valid items to import'), 400
    account.current_balance += balance_delta
    db.session.add(account)
    db.session.commit()
    return jsonify(ok=True, imported=imported, current_balance=float(account.current_balance)), 201


# --- Google Auth Providers & Mobile Token Exchange ---
@api_bp.route('/auth/providers', methods=['GET'])
def api_auth_providers():
    """Public discovery endpoint telling mobile/web clients whether Google Sign-In is enabled."""
    import os
    from services.google_auth import get_google_client_id, is_google_auth_configured
    cid = get_google_client_id()
    mobile_browser_ready = bool(cid and os.environ.get('GOOGLE_CLIENT_SECRET', '').strip())
    return jsonify(
        google_enabled=is_google_auth_configured(),
        google_mobile_web_ready=mobile_browser_ready,
        google_client_id=cid if cid else None,
    ), 200


@api_bp.route('/auth/google', methods=['POST'])
def api_auth_google():
    """Stateless mobile Google Sign-In: verify Google ID token and issue Bearer API token."""
    from services.google_auth import find_or_create_google_user, verify_google_id_token
    try:
        from app import _client_ip, _rate_limit_active, _rate_limited
        if _rate_limit_active() and _rate_limited(f"gapi:{_client_ip()}"):
            return jsonify(error='too many attempts; retry later'), 429
    except ImportError:
        pass
    data = request.get_json(silent=True) or {}
    id_token = (data.get('id_token') or data.get('credential') or '').strip()
    device_name = (data.get('device_name') or 'Android Google Giriş').strip()[:80] or 'Android Google Giriş'
    if not id_token:
        return jsonify(error='id_token is required'), 400
    try:
        info = verify_google_id_token(id_token)
        user, created = find_or_create_google_user(info)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    raw, digest, prefix = generate_api_token()
    db.session.add(ApiToken(user_id=user.id, name=device_name, token_hash=digest, prefix=prefix))
    db.session.commit()
    return jsonify(
        token=raw,
        prefix=prefix,
        created=created,
        user={'id': user.id, 'username': user.username, 'email': user.email},
    ), 201


# --- Family / Shared Household Vaults (Aile & Ortak Kasa) ---
@api_bp.route('/shared-vaults', methods=['GET'])
def api_list_shared_vaults():
    from routes.shared_vaults import list_user_shared_vaults
    uid, err, code = _require_login()
    if err:
        return err, code
    return jsonify(vaults=list_user_shared_vaults(uid)), 200


@api_bp.route('/shared-vaults', methods=['POST'])
def api_create_shared_vault():
    from routes.shared_vaults import generate_invite_code, serialize_shared_vault
    uid, err, code = _require_login()
    if err:
        return err, code
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()[:100]
    if not name:
        return jsonify(error='Ortak kasa adı gerekli.'), 400
    vault = SharedVault(name=name, invite_code=generate_invite_code(), owner_id=uid)
    db.session.add(vault)
    db.session.flush()
    db.session.add(SharedVaultMember(vault_id=vault.id, user_id=uid, role='owner'))
    db.session.commit()
    return jsonify(vault=serialize_shared_vault(vault, uid)), 201


@api_bp.route('/shared-vaults/join', methods=['POST'])
def api_join_shared_vault():
    from routes.shared_vaults import serialize_shared_vault
    uid, err, code = _require_login()
    if err:
        return err, code
    data = request.get_json(silent=True) or {}
    inv = (data.get('invite_code') or '').strip().upper()
    if not inv:
        return jsonify(error='Davet kodu gerekli.'), 400
    vault = SharedVault.query.filter(db.func.upper(SharedVault.invite_code) == inv).first()
    if vault is None:
        return jsonify(error='Bu davet koduna ait ortak kasa bulunamadı.'), 404
    existing = SharedVaultMember.query.filter_by(vault_id=vault.id, user_id=uid).first()
    if existing is None:
        db.session.add(SharedVaultMember(vault_id=vault.id, user_id=uid, role='member'))
        db.session.commit()
    return jsonify(vault=serialize_shared_vault(vault, uid)), 200


@api_bp.route('/shared-vaults/<int:vault_id>/transactions', methods=['POST'])
def api_add_shared_vault_txn(vault_id):
    from routes.shared_vaults import serialize_shared_vault
    uid, err, code = _require_login()
    if err:
        return err, code
    vault = db.session.get(SharedVault, vault_id)
    member = SharedVaultMember.query.filter_by(vault_id=vault_id, user_id=uid).first()
    if vault is None or member is None:
        return jsonify(error='Bu ortak kasaya erişim yetkiniz yok.'), 403
    data = request.get_json(silent=True) or {}
    tx_type = (data.get('type') or 'expense').strip().lower()
    if tx_type not in ('income', 'expense'):
        return jsonify(error='type must be income or expense'), 400
    amt = parse_money(data.get('amount'))
    if amt is None or amt <= 0:
        return jsonify(error='Geçerli pozitif bir tutar girin.'), 400
    cat = (data.get('category') or 'Market').strip()[:50] or 'Market'
    desc = (data.get('description') or '').strip()[:200]
    tx_date = _parse_date(str(data.get('date') or '')[:10]) or date.today()
    tx = SharedVaultTransaction(
        vault_id=vault_id,
        user_id=uid,
        type=tx_type,
        amount=amt,
        category=cat,
        description=desc,
        date=tx_date,
    )
    db.session.add(tx)
    db.session.commit()
    return jsonify(id=tx.id, vault=serialize_shared_vault(vault, uid)), 201


@api_bp.route('/shared-vaults/<int:vault_id>/transactions/<int:tx_id>', methods=['DELETE'])
def api_delete_shared_vault_txn(vault_id, tx_id):
    from routes.shared_vaults import serialize_shared_vault
    uid, err, code = _require_login()
    if err:
        return err, code
    vault = db.session.get(SharedVault, vault_id)
    member = SharedVaultMember.query.filter_by(vault_id=vault_id, user_id=uid).first()
    if vault is None or member is None:
        return jsonify(error='Bu ortak kasaya erişim yetkiniz yok.'), 403
    tx = SharedVaultTransaction.query.filter_by(id=tx_id, vault_id=vault_id).first()
    if tx is None:
        return jsonify(error='Hareket bulunamadı.'), 404
    if tx.user_id != uid and vault.owner_id != uid:
        return jsonify(error='Yalnızca kendi hareketinizi veya kasa yöneticisi silebilir.'), 403
    db.session.delete(tx)
    db.session.commit()
    return jsonify(deleted=tx_id, vault=serialize_shared_vault(vault, uid)), 200


@api_bp.route('/shared-vaults/<int:vault_id>/leave', methods=['POST'])
def api_leave_shared_vault(vault_id):
    from routes.shared_vaults import leave_or_delete_vault
    uid, err, code = _require_login()
    if err:
        return err, code
    vault = db.session.get(SharedVault, vault_id)
    if vault is None:
        return jsonify(error='Ortak kasa bulunamadı.'), 404
    outcome = leave_or_delete_vault(vault, uid)
    if outcome == 'not_member':
        return jsonify(error='Bu ortak kasaya üye değilsiniz.'), 403
    return jsonify(ok=True, outcome=outcome), 200
