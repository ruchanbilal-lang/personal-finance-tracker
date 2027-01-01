"""User profile, security settings & full JSON backup blueprint (/profile)."""
import json
from datetime import date, datetime, timezone
from decimal import Decimal
from flask import Blueprint, Response, flash, redirect, render_template, request, session, url_for
from sqlalchemy import case, func
from models import Account, Asset, Budget, RecurringTransaction, SavingsGoal, Transaction, UpcomingPayment, User, db, to_money

profile_bp = Blueprint('profile', __name__)


def _profile_stats(uid: int) -> dict:
    return {
        'accounts': Account.query.filter_by(user_id=uid).count(),
        'transactions': Transaction.query.filter_by(user_id=uid).count(),
        'payments': UpcomingPayment.query.filter(
            UpcomingPayment.user_id == uid,
            UpcomingPayment.status == 'pending',
            UpcomingPayment.direction != 'receivable',
        ).count(),
        'budgets': Budget.query.filter_by(user_id=uid).count(),
        'goals': SavingsGoal.query.filter_by(user_id=uid).count(),
        'recurring': RecurringTransaction.query.filter_by(user_id=uid, active=True).count(),
        'assets': Asset.query.filter_by(user_id=uid).count(),
    }


_ENGLISH_CATEGORIES = ('Bills', 'Fuel', 'Health', 'Transport', 'Personal', 'Entertainment', 'Debt', 'Salary', 'Rent')


def _audit_data_health(uid: int) -> dict:
    """Verify every account's live balance against initial_balance + net transactions (zero N+1)."""
    accounts = Account.query.filter_by(user_id=uid).order_by(Account.id.asc()).all()
    net_rows = db.session.query(
        Transaction.account_id,
        func.coalesce(
            func.sum(case((Transaction.type == 'income', Transaction.amount), else_=-Transaction.amount)),
            0,
        ),
    ).filter(Transaction.user_id == uid).group_by(Transaction.account_id).all()
    net_by_acc = {acc_id: to_money(net or 0) for acc_id, net in net_rows}

    drifted = []
    for a in accounts:
        computed = to_money(a.initial_balance) + net_by_acc.get(a.id, Decimal('0.00'))
        recorded = to_money(a.current_balance)
        if computed != recorded:
            drifted.append({
                'id': a.id,
                'name': a.name,
                'recorded': recorded,
                'computed': computed,
                'diff': computed - recorded,
            })

    english_cat_count = Transaction.query.filter(
        Transaction.user_id == uid,
        Transaction.category.in_(_ENGLISH_CATEGORIES),
    ).count()

    return {
        'checked_accounts': len(accounts),
        'drifted': drifted,
        'is_healthy': len(drifted) == 0,
        'english_cat_count': english_cat_count,
    }


@profile_bp.route('/')
def index():
    uid = session['user_id']
    user = db.session.get(User, uid)
    return render_template('profile.html', user=user, stats=_profile_stats(uid), health=_audit_data_health(uid))


@profile_bp.route('/reconcile-all', methods=['POST'])
def reconcile_all():
    """Atomically reconcile every account balance for the authenticated user."""
    uid = session['user_id']
    health = _audit_data_health(uid)
    if not health['drifted']:
        flash('Tüm hesap bakiyeleriniz zaten hareketlerle birebir uyumlu.', 'success')
        return redirect(url_for('profile.index'))

    computed_map = {d['id']: d['computed'] for d in health['drifted']}
    accounts = Account.query.filter(Account.user_id == uid, Account.id.in_(computed_map.keys())).all()
    for a in accounts:
        a.current_balance = computed_map[a.id]
    db.session.commit()
    flash(f'{len(accounts)} hesabın bakiyesi hareketlerden yeniden hesaplanarak eşitlendi.', 'success')
    return redirect(url_for('profile.index'))


@profile_bp.route('/email', methods=['POST'])
def update_email():
    uid = session['user_id']
    user = db.session.get(User, uid)
    new_email = (request.form.get('email') or '').strip().lower()
    if (
        not new_email
        or len(new_email) > 120
        or ' ' in new_email
        or '@' not in new_email
        or '.' not in new_email.split('@')[-1]
    ):
        flash('Geçerli bir e-posta adresi girin.', 'error')
        return redirect(url_for('profile.index'))
    conflict = User.query.filter(
        db.func.lower(User.email) == new_email,
        User.id != uid,
    ).first()
    if conflict is not None:
        flash('Bu e-posta adresi başka bir hesapta kullanılıyor.', 'error')
        return redirect(url_for('profile.index'))
    user.email = new_email
    db.session.commit()
    session['email'] = user.email
    flash('E-posta adresiniz güncellendi.', 'success')
    return redirect(url_for('profile.index'))


@profile_bp.route('/password', methods=['POST'])
def change_password():
    uid = session['user_id']
    user = db.session.get(User, uid)
    current_pw = request.form.get('current_password', '')
    new_pw = request.form.get('new_password', '')
    confirm_pw = request.form.get('confirm_password', '')

    if not user.check_password(current_pw):
        flash('Mevcut şifreniz hatalı.', 'error')
        return redirect(url_for('profile.index'))
    if len(new_pw) < 6:
        flash('Yeni şifre en az 6 karakter olmalıdır.', 'error')
        return redirect(url_for('profile.index'))
    if new_pw != confirm_pw:
        flash('Yeni şifreler eşleşmiyor.', 'error')
        return redirect(url_for('profile.index'))

    user.set_password(new_pw)
    db.session.commit()
    flash('Şifreniz başarıyla güncellendi.', 'success')
    return redirect(url_for('profile.index'))


@profile_bp.route('/export-json')
def export_json():
    """Download a complete portable JSON backup of the authenticated user's data
    (strictly excluding password hashes and reset tokens)."""
    uid = session['user_id']
    user = db.session.get(User, uid)
    accounts = Account.query.filter_by(user_id=uid).order_by(Account.id.asc()).all()
    txns = Transaction.query.filter_by(user_id=uid).order_by(Transaction.date.desc(), Transaction.id.desc()).all()
    payments = UpcomingPayment.query.filter_by(user_id=uid).order_by(UpcomingPayment.due_date.asc()).all()
    budgets = Budget.query.filter_by(user_id=uid).order_by(Budget.month.desc()).all()
    goals = SavingsGoal.query.filter_by(user_id=uid).order_by(SavingsGoal.id.asc()).all()
    recurring = RecurringTransaction.query.filter_by(user_id=uid).order_by(RecurringTransaction.id.asc()).all()
    assets = Asset.query.filter_by(user_id=uid).order_by(Asset.id.asc()).all()

    payload = {
        'exported_at': datetime.now(timezone.utc).isoformat(),
        'version': 3,
        'user': {
            'username': user.username,
            'email': user.email,
            'created_at': user.created_at.isoformat() if user.created_at else None,
        },
        'accounts': [
            {
                'id': a.id, 'name': a.name, 'type': a.type, 'is_default': a.is_default,
                'initial_balance': str(a.initial_balance), 'current_balance': str(a.current_balance),
                'credit_limit': str(a.credit_limit) if a.credit_limit is not None else None,
                'statement_day': a.statement_day,
                'due_day': a.due_day,
                'min_payment_rate': a.min_payment_rate,
            }
            for a in accounts
        ],
        'transactions': [
            {
                'id': t.id, 'account_id': t.account_id, 'type': t.type,
                'amount': str(t.amount), 'category': t.category,
                'description': t.description, 'person_name': t.person_name,
                'scope': t.scope or 'personal',
                'date': t.date.isoformat(),
            }
            for t in txns
        ],
        'payments_and_debts': [
            {
                'id': p.id, 'title': p.title, 'amount': str(p.amount),
                'paid_amount': str(p.paid_amount or Decimal('0.00')),
                'due_date': p.due_date.isoformat(), 'status': p.status,
                'category': p.category, 'direction': p.direction,
                'counterparty': p.counterparty, 'is_recurring': p.is_recurring,
            }
            for p in payments
        ],
        'budgets': [
            {
                'id': b.id, 'category': b.category,
                'limit_amount': str(b.limit_amount), 'month': b.month.isoformat(),
            }
            for b in budgets
        ],
        'savings_goals': [
            {
                'id': g.id, 'name': g.name, 'target_amount': str(g.target_amount),
                'current_amount': str(g.current_amount), 'category': g.category,
                'target_date': g.target_date.isoformat() if g.target_date else None,
            }
            for g in goals
        ],
        'recurring_transactions': [
            {
                'id': r.id, 'account_id': r.account_id, 'name': r.name, 'type': r.type,
                'amount': str(r.amount), 'category': r.category,
                'description': r.description, 'day_of_month': r.day_of_month,
                'next_run_date': r.next_run_date.isoformat(), 'active': r.active,
            }
            for r in recurring
        ],
        'assets': [
            {
                'id': a.id, 'name': a.name, 'asset_type': a.asset_type,
                'symbol': a.symbol, 'quantity': str(a.quantity),
                'unit_cost': str(a.unit_cost), 'current_price': str(a.current_price),
                'storage_type': a.storage_type or 'bank',
                'notes': a.notes,
            }
            for a in assets
        ],
    }
    filename = f'arma_kasam_yedek_{date.today().isoformat()}.json'
    return Response(
        json.dumps(payload, ensure_ascii=False, indent=2),
        mimetype='application/json; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename={filename}'},
    )


@profile_bp.route('/import-json', methods=['POST'])
def import_json():
    """Restore/merge accounts, transactions, payments, budgets, and goals from a JSON backup."""
    from routes._helpers import canonical_account_type, parse_money
    uid = session['user_id']
    uploaded = request.files.get('backup_file')
    if not uploaded or not uploaded.filename:
        flash('Lütfen bir JSON yedek dosyası seçin.', 'error')
        return redirect(url_for('profile.index'))

    try:
        payload = json.loads(uploaded.read().decode('utf-8-sig'))
    except Exception:
        flash('Geçersiz JSON dosyası.', 'error')
        return redirect(url_for('profile.index'))

    if not isinstance(payload, dict):
        flash('Yedek dosya formatı tanınamadı.', 'error')
        return redirect(url_for('profile.index'))

    def _iso_date(val):
        if not val:
            return None
        try:
            return datetime.strptime(str(val)[:10], '%Y-%m-%d').date()
        except ValueError:
            return None

    acc_id_map = {}
    counts = {'accounts': 0, 'transactions': 0, 'payments': 0, 'budgets': 0, 'goals': 0, 'recurring': 0, 'assets': 0}

    try:
        for item in (payload.get('accounts') or [])[:200]:
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or '').strip()
            acc_type = str(item.get('type') or 'Other').strip()
            init_b = parse_money(item.get('initial_balance', 0), allow_zero=True, allow_negative=True)
            cur_b = parse_money(item.get('current_balance', 0), allow_zero=True, allow_negative=True)
            cl = parse_money(item.get('credit_limit')) if item.get('credit_limit') not in (None, '') else None
            if not name or init_b is None or cur_b is None:
                continue
            raw_stmt = item.get('statement_day')
            raw_due = item.get('due_day')
            try:
                stmt_day = int(raw_stmt) if raw_stmt not in (None, '') and 1 <= int(raw_stmt) <= 31 else None
            except (TypeError, ValueError):
                stmt_day = None
            try:
                due_day = int(raw_due) if raw_due not in (None, '') and 1 <= int(raw_due) <= 31 else None
            except (TypeError, ValueError):
                due_day = None
            raw_min_rate = item.get('min_payment_rate')
            try:
                min_rate = int(raw_min_rate) if raw_min_rate not in (None, '') and 1 <= int(raw_min_rate) <= 100 else None
            except (TypeError, ValueError):
                min_rate = None
            acct = Account(
                user_id=uid, name=name[:100], type=canonical_account_type(acc_type)[:50],
                is_default=False, initial_balance=init_b, current_balance=cur_b,
                credit_limit=cl, statement_day=stmt_day, due_day=due_day,
                min_payment_rate=min_rate,
            )
            db.session.add(acct)
            db.session.flush()
            if item.get('id') is not None:
                acc_id_map[item['id']] = acct.id
            counts['accounts'] += 1

        for item in (payload.get('transactions') or [])[:5000]:
            if not isinstance(item, dict):
                continue
            mapped_acc_id = acc_id_map.get(item.get('account_id'))
            txn_type = item.get('type')
            amt = parse_money(item.get('amount'))
            d = _iso_date(item.get('date')) or date.today()
            if not mapped_acc_id or txn_type not in ('income', 'expense') or amt is None:
                continue
            raw_scope = str(item.get('scope') or 'personal').strip().lower()
            scope = raw_scope if raw_scope in ('personal', 'business') else 'personal'
            db.session.add(Transaction(
                user_id=uid,
                account_id=mapped_acc_id,
                type=txn_type,
                amount=amt,
                category=str(item.get('category') or 'Genel')[:50],
                description=str(item.get('description') or '')[:200],
                person_name=str(item.get('person_name') or '')[:100],
                scope=scope,
                date=d,
            ))
            counts['transactions'] += 1

        for item in (payload.get('payments_and_debts') or [])[:1000]:
            if not isinstance(item, dict):
                continue
            title = str(item.get('title') or '').strip()
            amt = parse_money(item.get('amount'))
            due = _iso_date(item.get('due_date'))
            if not title or amt is None or due is None:
                continue
            status = item.get('status') if item.get('status') in ('pending', 'paid') else 'pending'
            direction = item.get('direction') if item.get('direction') in ('payable', 'receivable') else 'payable'
            raw_paid = parse_money(item.get('paid_amount', 0), allow_zero=True)
            paid_amt = min(amt, raw_paid) if raw_paid is not None else Decimal('0.00')
            if status == 'paid':
                paid_amt = amt
            db.session.add(UpcomingPayment(
                user_id=uid,
                title=title[:100],
                amount=amt,
                paid_amount=paid_amt,
                due_date=due,
                status=status,
                category=str(item.get('category') or 'Genel')[:50],
                direction=direction,
                counterparty=(str(item.get('counterparty') or '').strip()[:100] or None),
                is_recurring=bool(item.get('is_recurring')),
            ))
            counts['payments'] += 1

        for item in (payload.get('budgets') or [])[:500]:
            if not isinstance(item, dict):
                continue
            cat = str(item.get('category') or '').strip()[:50]
            lim = parse_money(item.get('limit_amount'), allow_zero=True)
            m = _iso_date(item.get('month'))
            if not cat or lim is None or m is None:
                continue
            m_first = m.replace(day=1)
            existing_b = Budget.query.filter(
                Budget.user_id == uid,
                Budget.month == m_first,
                db.func.lower(Budget.category) == cat.lower(),
            ).first()
            if existing_b is not None:
                existing_b.limit_amount = lim
            else:
                db.session.add(Budget(
                    user_id=uid, category=cat, limit_amount=lim, month=m_first,
                ))
            counts['budgets'] += 1

        for item in (payload.get('savings_goals') or [])[:200]:
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or '').strip()
            tgt = parse_money(item.get('target_amount'))
            cur = parse_money(item.get('current_amount', 0), allow_zero=True)
            if not name or tgt is None or cur is None:
                continue
            db.session.add(SavingsGoal(
                user_id=uid,
                name=name[:100],
                target_amount=tgt,
                current_amount=cur,
                category=str(item.get('category') or 'Birikim')[:50],
                target_date=_iso_date(item.get('target_date')),
            ))
            counts['goals'] += 1

        for item in (payload.get('recurring_transactions') or [])[:200]:
            if not isinstance(item, dict):
                continue
            mapped_acc_id = acc_id_map.get(item.get('account_id'))
            name = str(item.get('name') or '').strip()
            rtype = item.get('type')
            amt = parse_money(item.get('amount'))
            nrd = _iso_date(item.get('next_run_date')) or date.today()
            if not mapped_acc_id or not name or rtype not in ('income', 'expense') or amt is None:
                continue
            try:
                dom = int(item.get('day_of_month') or nrd.day)
            except (TypeError, ValueError):
                dom = nrd.day
            dom = max(1, min(31, dom))
            db.session.add(RecurringTransaction(
                user_id=uid,
                account_id=mapped_acc_id,
                name=name[:100],
                type=rtype,
                amount=amt,
                category=str(item.get('category') or 'Genel')[:50],
                description=(str(item.get('description') or '').strip()[:200] or None),
                day_of_month=dom,
                next_run_date=nrd,
                active=bool(item.get('active', True)),
            ))
            counts['recurring'] += 1

        from routes.assets import VALID_ASSET_TYPES, parse_quantity
        for item in (payload.get('assets') or [])[:300]:
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or '').strip()
            atype = str(item.get('asset_type') or 'other').strip().lower()
            if atype not in VALID_ASSET_TYPES:
                atype = 'other'
            qty = parse_quantity(item.get('quantity'))
            uc = parse_money(item.get('unit_cost', 0), allow_zero=True)
            cp = parse_money(item.get('current_price', 0), allow_zero=True)
            if not name or qty is None or uc is None or cp is None:
                continue
            raw_storage = str(item.get('storage_type') or 'bank').strip().lower()
            storage_type = raw_storage if raw_storage in ('bank', 'physical') else 'bank'
            db.session.add(Asset(
                user_id=uid,
                name=name[:120],
                asset_type=atype,
                symbol=(str(item.get('symbol') or '').strip().upper()[:20] or None),
                quantity=qty,
                unit_cost=uc,
                current_price=cp,
                storage_type=storage_type,
                notes=(str(item.get('notes') or '').strip()[:240] or None),
            ))
            counts['assets'] += 1

        db.session.commit()
    except Exception:
        db.session.rollback()
        flash('Yedek geri yüklenirken hata oluştu.', 'error')
        return redirect(url_for('profile.index'))

    flash(
        f"Yedek yüklendi: {counts['accounts']} hesap, {counts['transactions']} hareket, "
        f"{counts['payments']} ödeme/borç, {counts['budgets']} bütçe, {counts['goals']} hedef, "
        f"{counts['recurring']} düzenli işlem, {counts['assets']} varlık.",
        'success',
    )
    return redirect(url_for('profile.index'))


@profile_bp.route('/delete-account', methods=['POST'])
def delete_account():
    """Permanently delete the authenticated user and all cascaded data after password confirmation."""
    uid = session['user_id']
    user = db.session.get(User, uid)
    password = request.form.get('confirm_password', '')
    if user is None or not user.check_password(password):
        flash('Hesap silinemedi: mevcut şifreniz hatalı.', 'error')
        return redirect(url_for('profile.index'))
    db.session.delete(user)
    db.session.commit()
    session.clear()
    flash('Hesabınız ve tüm verileriniz kalıcı olarak silindi.', 'success')
    return redirect(url_for('auth.login'))
