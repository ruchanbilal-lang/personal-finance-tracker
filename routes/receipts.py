"""Receipt OCR + SMS parsing + bulk SMS paste & review — smart data entry.

Endpoints:
    GET  /receipts                  -> upload & SMS page (also PWA share_target)
    POST /receipts/upload           -> upload image/PDF, OCR, create Transaction
    POST /receipts/inbox/clear      -> ignore pending forwarded SMS items
    GET  /api/parse-sms             -> preview-parsed SMS dict
    POST /api/parse-sms             -> commit the parsed SMS as a Transaction
    POST /api/parse-sms/batch       -> parse pasted bulk SMS or pending inbox
    POST /api/parse-sms/batch-commit -> atomically save reviewed batch items
"""
import logging
from datetime import date, datetime, timedelta
from typing import Optional

from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for
from models import Account, SmsInbox, Transaction, db
from routes._helpers import default_account, parse_money, resolve_request_user_id

receipt_bp = Blueprint('receipt', __name__)
logger = logging.getLogger(__name__)

try:
    from services.ocr import image_to_text, pdf_to_text, parse_receipt_text
    from services.sms_parser import parse_bank_sms, split_sms_batch
    _OCR_OK = True
except Exception:
    image_to_text = pdf_to_text = parse_receipt_text = parse_bank_sms = split_sms_batch = None
    _OCR_OK = False


def _infer_category(text: str) -> str:
    lowered = (text or '').lower()
    for category, kws in {
        'Market': ['market', 'bim', 'a101', 'sok', 'şok', 'migros', 'seyir'],
        'Faturalar': ['fatura', 'elektrik', 'su', 'gaz', 'internet'],
        'Akaryakıt': ['akaryakit', 'akaryakıt', 'benzin', 'motorin', 'petrol'],
        'Sağlık': ['eczane', 'pharmacy', 'hastane', 'doktor'],
        'Ulaşım': ['metro', 'otobus', 'otobüs', 'taksi', 'ulasim', 'ulaşım'],
        'Alışveriş': ['giyim', 'kozmetik', 'ozel'],
    }.items():
        if any(k in lowered for k in kws):
            return category
    return 'Market'


def _default_account(uid) -> Optional[Account]:
    return default_account(uid)


def _match_account_for_sms(uid: int, accounts: list, parsed: dict) -> Optional[Account]:
    if not accounts:
        return None
    last4 = (parsed.get('card_last4') or '').strip()
    if last4:
        for acc in accounts:
            if last4 in (acc.name or '').lower():
                return acc
    bank = (parsed.get('bank') or '').strip()
    bank_token = bank.split()[0].lower() if bank else ''
    if bank_token:
        for acc in accounts:
            if bank_token in (acc.name or '').lower():
                return acc
    return default_account(uid)


def _is_duplicate_txn(uid: int, txn_type: str, amount, txn_date: date) -> bool:
    if amount is None:
        return False
    return Transaction.query.filter(
        Transaction.user_id == uid,
        Transaction.type == txn_type,
        Transaction.amount == amount,
        Transaction.date >= txn_date - timedelta(days=1),
        Transaction.date <= txn_date + timedelta(days=1),
    ).first() is not None


def _build_sms_desc(parsed: dict, direction: str) -> str:
    parts = []
    if parsed.get('bank'):
        parts.append(parsed['bank'])
    if parsed.get('merchant'):
        parts.append(parsed['merchant'])
    if parsed.get('card_last4'):
        parts.append(f"Kart ••••{parsed['card_last4']}")
    if parts:
        return ('SMS: ' + ' — '.join(parts))[:200]
    return 'SMS: Gelen Transfer' if direction == 'income' else 'SMS: Harcama'


@receipt_bp.route('/receipts')
def receipts_page():
    uid = session['user_id']
    accounts = Account.query.filter_by(user_id=uid).order_by(
        Account.is_default.desc(), Account.id.asc()
    ).all()
    shared_sms = (request.args.get('text') or request.args.get('title') or '').strip()[:2000]
    pending_inbox = (
        SmsInbox.query
        .filter_by(user_id=uid, status='pending')
        .order_by(SmsInbox.received_at.desc())
        .limit(50)
        .all()
    )
    return render_template(
        'receipts.html',
        accounts=accounts,
        ocr_available=_OCR_OK,
        shared_sms=shared_sms,
        pending_inbox=pending_inbox,
    )


@receipt_bp.route('/receipts/inbox/clear', methods=['POST'])
def clear_sms_inbox():
    uid = session['user_id']
    raw_id = request.form.get('inbox_id')
    if raw_id:
        try:
            item = SmsInbox.query.filter_by(id=int(raw_id), user_id=uid).first()
            if item:
                item.status = 'ignored'
                db.session.commit()
        except (TypeError, ValueError):
            pass
    else:
        SmsInbox.query.filter_by(user_id=uid, status='pending').update({'status': 'ignored'})
        db.session.commit()
        flash('Bekleyen telefon SMS kutusu temizlendi.', 'success')
    return redirect(url_for('receipt.receipts_page'))


@receipt_bp.route('/receipts/upload', methods=['POST'])
def upload_receipt():
    uid = session.get('user_id')
    if not uid:
        return jsonify(error='authentication required'), 401
    uploaded = request.files.get('receipt_file')
    if not uploaded or not uploaded.filename:
        return jsonify(error='no file provided'), 400

    raw = uploaded.read()
    ext = uploaded.filename.rsplit('.', 1)[-1].lower() if '.' in uploaded.filename else ''
    text = (pdf_to_text(raw) if ext == 'pdf' else image_to_text(raw, uploaded.filename)) \
        if _OCR_OK else ''
    parsed = parse_receipt_text(text) if text else {}

    price = parsed.get('price')
    if price is None:
        price = parse_money(request.form.get('manual_amount'))
    else:
        price = parse_money(price)
    category = request.form.get('category') or (
        request.form.get('manual_category') or _infer_category(text or uploaded.filename))
    manual_desc = (request.form.get('description') or '').strip()
    if manual_desc:
        description = manual_desc[:150]
    else:
        ocr_lines = (text or '').strip().splitlines()
        description = ocr_lines[0][:150] if ocr_lines and ocr_lines[0] else 'Yüklenen fiş (OCR)'

    if price is None:
        return jsonify({
            'ok': False,
            'ocr_text': text,
            'parsed': parsed,
            'message': 'OCR aktif değil; alanları elle doldurun.' if not _OCR_OK
                       else 'Fişten fiyat çıkarılamadı; lütfen miktarı elle girin.',
        }), 422

    raw_account_id = request.form.get('account_id')
    if raw_account_id:
        try:
            acc_id = int(raw_account_id)
        except (TypeError, ValueError):
            return jsonify(error='invalid account_id'), 400
        account = Account.query.filter_by(id=acc_id, user_id=uid).first()
    else:
        account = _default_account(uid)
    if account is None:
        return jsonify(error='account required — önce bir hesap oluşturun'), 403

    try:
        txn = Transaction(user_id=uid, account_id=account.id, type='expense',
                          amount=price, category=category[:50],
                          description=description, date=date.today())
        db.session.add(txn)
        account.current_balance -= price
        db.session.add(account)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return jsonify(ok=True, transaction_id=txn.id, account=account.name,
                   category=category, amount=float(price), ocr_text=text), 201


@receipt_bp.route('/api/parse-sms', methods=['GET', 'POST'])
def api_parse_sms():
    uid, _ = resolve_request_user_id()
    if not uid:
        return jsonify(error='authentication required'), 401

    if request.method == 'GET':
        message = request.args.get('message', '')
        parsed = parse_bank_sms(message) if parse_bank_sms else {}
        if parsed:
            parsed = dict(parsed)
            if parsed.get('date') and hasattr(parsed['date'], 'isoformat'):
                parsed['date'] = parsed['date'].isoformat()
            accounts = Account.query.filter_by(user_id=uid).order_by(
                Account.is_default.desc(), Account.id.asc()
            ).all()
            matched = _match_account_for_sms(uid, accounts, parsed)
            parsed['matched_account_id'] = matched.id if matched else None
        return jsonify(parsed)

    # POST — optional commit (supports editable preview overrides from UI)
    json_body = request.get_json(silent=True) or {}
    message = request.form.get('message') or json_body.get('message', '')
    should_commit = request.form.get('commit') or json_body.get('commit')
    if not message and not should_commit:
        return jsonify(error='message is required'), 400

    parsed = parse_bank_sms(message) if (parse_bank_sms and message) else {}

    if should_commit:
        override_amount = request.form.get('amount') or json_body.get('amount')
        sms_amount = parse_money(override_amount) if override_amount not in (None, '') else parse_money(parsed.get('amount'))
        if sms_amount is None:
            return jsonify(error='could not parse amount from SMS'), 422
        raw_acc_id = request.form.get('account_id') or json_body.get('account_id')
        if raw_acc_id is not None and str(raw_acc_id).strip() != '':
            try:
                acc_id = int(raw_acc_id)
            except (TypeError, ValueError):
                return jsonify(error='invalid account_id'), 400
            account = Account.query.filter_by(id=acc_id, user_id=uid).first()
        else:
            account = _default_account(uid)
        if account is None:
            return jsonify(error='account required'), 403

        raw_type = (request.form.get('type') or json_body.get('type') or '').strip().lower()
        txn_type = raw_type if raw_type in ('income', 'expense') else (
            parsed.get('direction') if parsed.get('direction') in ('income', 'expense') else 'expense'
        )
        override_cat = (request.form.get('category') or json_body.get('category') or '').strip()
        override_desc = (request.form.get('description') or json_body.get('description') or '').strip()
        override_date_str = (request.form.get('date') or json_body.get('date') or '').strip()
        txn_date = parsed.get('date') or date.today()
        if override_date_str:
            try:
                txn_date = datetime.strptime(override_date_str, '%Y-%m-%d').date()
            except ValueError:
                pass

        try:
            txn = Transaction(
                user_id=uid,
                account_id=account.id,
                type=txn_type,
                amount=sms_amount,
                category=(override_cat or parsed.get('category_tr') or parsed.get('category') or 'Market')[:50],
                description=(override_desc or _build_sms_desc(parsed, txn_type))[:200],
                date=txn_date,
            )
            db.session.add(txn)
            if txn_type == 'income':
                account.current_balance += sms_amount
            else:
                account.current_balance -= sms_amount
            db.session.add(account)
            db.session.commit()
            return jsonify(
                ok=True, transaction_id=txn.id, account=account.name,
                amount=float(sms_amount), type=txn_type, category=txn.category, parsed=parsed,
            ), 201
        except Exception:
            db.session.rollback()
            return jsonify(error='commit failed'), 500

    return jsonify(parsed)


@receipt_bp.route('/api/parse-sms/batch', methods=['POST'])
def api_parse_sms_batch():
    """Parse a block of pasted bank SMS (or pending phone inbox) into preview rows."""
    uid, _ = resolve_request_user_id()
    if not uid:
        return jsonify(error='authentication required'), 401

    body = request.get_json(silent=True) or {}
    from_inbox = bool(body.get('from_inbox'))
    accounts = Account.query.filter_by(user_id=uid).order_by(
        Account.is_default.desc(), Account.id.asc()
    ).all()

    raw_entries = []
    if from_inbox:
        inbox_rows = (
            SmsInbox.query
            .filter_by(user_id=uid, status='pending')
            .order_by(SmsInbox.received_at.desc())
            .limit(100)
            .all()
        )
        raw_entries = [(row.raw_text, row.id) for row in inbox_rows]
    else:
        text = body.get('text') or ''
        messages = split_sms_batch(text, limit=200) if split_sms_batch else []
        raw_entries = [(msg, None) for msg in messages]

    items = []
    for idx, (msg, inbox_id) in enumerate(raw_entries):
        parsed = parse_bank_sms(msg) if parse_bank_sms else {}
        amt_dec = parse_money(parsed.get('amount'))
        txn_type = parsed.get('direction') if parsed.get('direction') in ('income', 'expense') else 'expense'
        txn_date = parsed.get('date') or date.today()
        is_noise = bool(parsed.get('is_noise'))
        is_txn = bool(parsed.get('is_transaction')) and amt_dec is not None
        is_dup = _is_duplicate_txn(uid, txn_type, amt_dec, txn_date) if is_txn else False
        matched_acc = _match_account_for_sms(uid, accounts, parsed)
        items.append({
            'index': idx,
            'raw': msg[:500],
            'bank': parsed.get('bank'),
            'amount': float(amt_dec) if amt_dec is not None else None,
            'date': txn_date.isoformat(),
            'direction': txn_type,
            'category': parsed.get('category_tr') or parsed.get('category') or 'Market',
            'description': _build_sms_desc(parsed, txn_type),
            'account_id': matched_acc.id if matched_acc else None,
            'is_noise': is_noise,
            'is_transaction': is_txn,
            'is_duplicate': is_dup,
            'inbox_id': inbox_id,
        })

    return jsonify(
        ok=True,
        items=items,
        accounts=[{'id': a.id, 'name': a.name} for a in accounts],
    )


@receipt_bp.route('/api/parse-sms/batch-commit', methods=['POST'])
def api_parse_sms_batch_commit():
    """Atomically save reviewed bulk SMS rows as Transactions."""
    uid, _ = resolve_request_user_id()
    if not uid:
        return jsonify(error='authentication required'), 401

    body = request.get_json(silent=True) or {}
    rows = body.get('items') or []
    if not isinstance(rows, list) or not rows:
        return jsonify(error='no items provided'), 400

    accounts_by_id = {a.id: a for a in Account.query.filter_by(user_id=uid).all()}
    fallback_acc = default_account(uid)
    if not fallback_acc:
        return jsonify(error='account required'), 403

    imported = 0
    inbox_ids = []
    try:
        for row in rows[:200]:
            if not isinstance(row, dict):
                continue
            amt = parse_money(row.get('amount'))
            if amt is None:
                continue
            txn_type = row.get('type') if row.get('type') in ('income', 'expense') else 'expense'
            try:
                acc_id = int(row.get('account_id')) if row.get('account_id') not in (None, '') else fallback_acc.id
            except (TypeError, ValueError):
                acc_id = fallback_acc.id
            account = accounts_by_id.get(acc_id)
            if account is None:
                continue
            raw_date = str(row.get('date') or '').strip()
            try:
                txn_date = datetime.strptime(raw_date[:10], '%Y-%m-%d').date() if raw_date else date.today()
            except ValueError:
                txn_date = date.today()
            category = (str(row.get('category') or '').strip() or 'Genel')[:50]
            desc = (str(row.get('description') or '').strip() or 'SMS Hareket')[:200]
            db.session.add(Transaction(
                user_id=uid,
                account_id=account.id,
                type=txn_type,
                amount=amt,
                category=category,
                description=desc,
                date=txn_date,
            ))
            if txn_type == 'income':
                account.current_balance += amt
            else:
                account.current_balance -= amt
            db.session.add(account)
            if row.get('inbox_id'):
                try:
                    inbox_ids.append(int(row['inbox_id']))
                except (TypeError, ValueError):
                    pass
            imported += 1

        if imported == 0:
            db.session.rollback()
            return jsonify(error='Kaydedilecek geçerli hareket bulunamadı.'), 400

        if inbox_ids:
            SmsInbox.query.filter(
                SmsInbox.user_id == uid,
                SmsInbox.id.in_(inbox_ids),
            ).update({'status': 'imported'}, synchronize_session=False)

        db.session.commit()
    except Exception:
        db.session.rollback()
        return jsonify(error='batch commit failed'), 500

    return jsonify(ok=True, imported=imported), 201
