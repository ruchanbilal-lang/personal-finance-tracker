"""Receipt OCR + SMS parsing — smart data entry.

All endpoints require a logged-in session.

    GET  /receipts                  → upload page
    POST /receipts/upload           → upload image/PDF, OCR, create Transaction
    GET  /api/parse-sms             → preview-parsed SMS dict
    POST /api/parse-sms/commit     → commit the parsed SMS as a Transaction
"""
import logging
from datetime import date, datetime
from typing import Optional

from flask import Blueprint, jsonify, render_template, request, session
from models import db, Account, Transaction
from routes._helpers import default_account, parse_money

receipt_bp = Blueprint('receipt', __name__)
logger = logging.getLogger(__name__)

try:
    from services.ocr import image_to_text, pdf_to_text, parse_receipt_text
    from services.sms_parser import parse_bank_sms
    _OCR_OK = True
except Exception:
    image_to_text = pdf_to_text = parse_receipt_text = parse_bank_sms = None
    _OCR_OK = False


def _infer_category(text: str) -> str:
    lowered = (text or '').lower()
    for category, kws in {
        'Market': ['market', 'bim', 'a101', 'sok', 'migros', 'seyir'],
        'Bills': ['fatura', 'elektrik', 'su', 'gaz', 'internet'],
        'Fuel': ['akaryakit', 'benzin', 'motorin', 'petrol'],
        'Health': ['eczane', 'pharmacy', 'hastane', 'doktor'],
        'Transport': ['metro', 'otobus', 'taksi', 'ulasim'],
        'Personal': ['giyim', 'kozmetik', 'ozel'],
    }.items():
        if any(k in lowered for k in kws):
            return category
    return 'Market'


def _default_account(uid) -> Optional[Account]:
    return default_account(uid)


@receipt_bp.route('/receipts')
def receipts_page():
    accounts = Account.query.filter_by(user_id=session['user_id']).all()
    return render_template('receipts.html', accounts=accounts, ocr_available=_OCR_OK)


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
    # Manual fallback: when OCR could not find a price, the user may supply
    # amount / category / description manually from the receipts.html form.
    if price is None:
        price = parse_money(request.form.get('manual_amount'))
    else:
        price = parse_money(price)
    category = request.form.get('category') or (
        request.form.get('manual_category') or _infer_category(text or uploaded.filename))
    # A user-typed description (form field) is a plain string; fall back to the
    # first line of the OCR text when absent.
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
    uid = session.get('user_id')
    if not uid:
        return jsonify(error='authentication required'), 401

    if request.method == 'GET':
        message = request.args.get('message', '')
        parsed = parse_bank_sms(message) if parse_bank_sms else {}
        if parsed.get('date') and hasattr(parsed['date'], 'isoformat'):
            parsed = dict(parsed)
            parsed['date'] = parsed['date'].isoformat()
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
                type='expense',
                amount=sms_amount,
                category=(override_cat or parsed.get('category') or 'Market')[:50],
                description=(override_desc or (
                    f"SMS: {parsed.get('bank') or 'banka'} — "
                    f"{parsed.get('merchant') or 'harcama'}"
                ))[:200],
                date=txn_date,
            )
            db.session.add(txn)
            account.current_balance -= sms_amount
            db.session.add(account)
            db.session.commit()
            return jsonify(ok=True, transaction_id=txn.id, account=account.name,
                           amount=float(sms_amount), category=txn.category, parsed=parsed), 201
        except Exception:
            db.session.rollback()
            return jsonify(error='commit failed'), 500

    return jsonify(parsed)