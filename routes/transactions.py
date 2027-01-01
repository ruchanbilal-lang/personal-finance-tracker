import base64
import calendar
import csv
import io
import math
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from flask import Blueprint, render_template, request, redirect, url_for, flash, Response, session, jsonify
from sqlalchemy import case, func, or_
from sqlalchemy.orm import joinedload
from werkzeug.utils import secure_filename
from models import db, Account, Transaction
from routes._helpers import csv_safe_cell, format_tl, parse_money, safe_referrer
from services.ocr import image_to_text, pdf_to_text, parse_receipt_text
from services.statement_parser import parse_statement_file, infer_statement_category

_PAGE_SIZE = 25


transactions_bp = Blueprint('transactions', __name__)


def _parse_query_date(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except ValueError:
        return None


def _filtered_base_query():
    """Return filtered Transaction query without eager loading or ordering (safe for SQL aggregates)."""
    uid = session['user_id']
    start_date = _parse_query_date(request.args.get('start_date'))
    end_date = _parse_query_date(request.args.get('end_date'))
    filter_category = request.args.get('category')
    filter_account = request.args.get('account_id')
    filter_type = (request.args.get('type') or '').strip()
    filter_scope = (request.args.get('scope') or '').strip().lower()
    search_q = (request.args.get('q') or '').strip()

    query = Transaction.query.filter(Transaction.user_id == uid)
    if start_date:
        query = query.filter(Transaction.date >= start_date)
    if end_date:
        query = query.filter(Transaction.date <= end_date)
    if filter_category:
        query = query.filter(Transaction.category == filter_category)
    if filter_type in ('income', 'expense'):
        query = query.filter(Transaction.type == filter_type)
    if filter_scope in ('personal', 'business'):
        query = query.filter(Transaction.scope == filter_scope)
    if filter_account:
        try:
            query = query.filter(Transaction.account_id == int(filter_account))
        except (TypeError, ValueError):
            pass
    if search_q:
        like = f'%{search_q}%'
        query = query.join(Account, Transaction.account_id == Account.id).filter(
            or_(
                Transaction.description.ilike(like),
                Transaction.category.ilike(like),
                Transaction.person_name.ilike(like),
                Account.name.ilike(like),
            )
        )
    return query


def _filtered_transactions():
    return (
        _filtered_base_query()
        .options(joinedload(Transaction.account))
        .order_by(Transaction.date.desc(), Transaction.id.desc())
    )


@transactions_bp.route('/')
def list_transactions():
    from models import to_money
    uid = session['user_id']
    today = date.today()
    this_month_start = today.replace(day=1)
    this_month_end = date(today.year, today.month, calendar.monthrange(today.year, today.month)[1])
    prev_end = this_month_start - timedelta(days=1)
    prev_start = prev_end.replace(day=1)
    last_30_start = today - timedelta(days=29)

    base_q = _filtered_base_query()
    explicit_transfer_filter = (request.args.get('category') == 'Transfer')

    # Compute KPI totals & count directly in SQL (scales cleanly to 10k+ rows without hydrating all objects)
    inc_cond = (Transaction.type == 'income') if explicit_transfer_filter else (
        (Transaction.type == 'income') & (Transaction.category != 'Transfer')
    )
    exp_cond = (Transaction.type == 'expense') if explicit_transfer_filter else (
        (Transaction.type == 'expense') & (Transaction.category != 'Transfer')
    )
    agg_row = base_q.with_entities(
        func.count(Transaction.id),
        func.coalesce(func.sum(case((inc_cond, Transaction.amount), else_=0)), 0),
        func.coalesce(func.sum(case((exp_cond, Transaction.amount), else_=0)), 0),
    ).one()
    total_count = int(agg_row[0] or 0)
    total_income = to_money(agg_row[1] or 0)
    total_expense = to_money(agg_row[2] or 0)
    net_total = total_income - total_expense

    try:
        page = max(1, int(request.args.get('page', 1)))
    except (TypeError, ValueError):
        page = 1
    total_pages = max(1, math.ceil(total_count / _PAGE_SIZE))
    page = min(page, total_pages)
    start_idx = (page - 1) * _PAGE_SIZE
    transactions = (
        base_q.options(joinedload(Transaction.account))
        .order_by(Transaction.date.desc(), Transaction.id.desc())
        .limit(_PAGE_SIZE)
        .offset(start_idx)
        .all()
    )

    accounts = Account.query.filter_by(user_id=uid).all()
    categories = db.session.query(Transaction.category).filter(
        Transaction.user_id == uid
    ).distinct().all()
    return render_template('transactions.html',
                           transactions=transactions,
                           accounts=accounts,
                           categories=categories,
                           total_count=total_count,
                           total_income=total_income,
                           total_expense=total_expense,
                           net_total=net_total,
                           page=page,
                           total_pages=total_pages,
                           quick_dates={
                               'this_month_start': this_month_start.isoformat(),
                               'this_month_end': this_month_end.isoformat(),
                               'prev_month_start': prev_start.isoformat(),
                               'prev_month_end': prev_end.isoformat(),
                               'last_30_start': last_30_start.isoformat(),
                               'today': today.isoformat(),
                           })


@transactions_bp.route('/export')
def export_csv():
    transactions = _filtered_transactions().all()
    fmt = (request.args.get('format') or 'csv').lower()
    is_excel = fmt == 'excel'

    output = io.StringIO()
    if is_excel:
        # UTF-8 BOM + semicolon delimiter so Windows Turkish Excel opens columns and Turkish chars cleanly.
        output.write('\ufeff')
    writer = csv.writer(output, delimiter=';' if is_excel else ',')
    writer.writerow([
        'ID', 'Hesap', 'Tür', 'Tutar (₺)', 'Kategori',
        'Açıklama', 'Kişi', 'Tarih'
    ] if is_excel else [
        'ID', 'Account', 'Type', 'Amount', 'Category',
        'Description', 'Person', 'Date'
    ])

    for t in transactions:
        txn_type = ('Gelir' if t.type == 'income' else 'Gider') if is_excel else t.type
        amount_val = f"{float(t.amount):.2f}".replace('.', ',') if is_excel else t.amount
        writer.writerow([
            t.id,
            csv_safe_cell(t.account.name),
            csv_safe_cell(txn_type),
            amount_val,
            csv_safe_cell(t.category),
            csv_safe_cell(t.description or ''),
            csv_safe_cell(t.person_name or ''),
            t.date.strftime('%d.%m.%Y') if is_excel else t.date.isoformat(),
        ])

    filename = 'hareketler_excel.csv' if is_excel else 'transactions.csv'
    return Response(
        output.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={
            'Content-Disposition': f'attachment; filename={filename}'
        }
    )


@transactions_bp.route('/edit/<int:id>', methods=['GET', 'POST'])
def edit_transaction(id):
    uid = session['user_id']
    txn = Transaction.query.filter_by(id=id, user_id=uid).first()
    if txn is None:
        flash('Hareket bulunamadı.', 'error')
        return redirect(url_for('transactions.list_transactions'))
    accounts = Account.query.filter_by(user_id=uid).all()

    if request.method == 'POST':
        try:
            new_acc_id = int(request.form.get('account_id') or '')
        except (TypeError, ValueError):
            flash('Geçerli bir hesap seçin.', 'error')
            return render_template('edit_transaction.html', txn=txn, accounts=accounts), 400

        new_acc = Account.query.filter_by(id=new_acc_id, user_id=uid).first()
        if new_acc is None:
            flash('Seçilen hesap bulunamadı veya size ait değil.', 'error')
            return render_template('edit_transaction.html', txn=txn, accounts=accounts), 403

        new_type = request.form.get('type')
        if new_type not in ('income', 'expense'):
            flash('Geçersiz işlem türü.', 'error')
            return render_template('edit_transaction.html', txn=txn, accounts=accounts), 400

        new_amount = parse_money(request.form.get('amount'))
        if new_amount is None:
            flash('Miktar sıfırdan büyük geçerli bir sayı olmalıdır.', 'error')
            return render_template('edit_transaction.html', txn=txn, accounts=accounts), 400

        date_str = (request.form.get('date') or '').strip()
        new_date = _parse_query_date(date_str)
        if new_date is None:
            flash('Geçersiz tarih formatı.', 'error')
            return render_template('edit_transaction.html', txn=txn, accounts=accounts), 400

        # Reverse old balance impact
        old_acc = Account.query.filter_by(id=txn.account_id, user_id=uid).first()
        if old_acc is not None:
            if txn.type == 'income':
                old_acc.current_balance -= txn.amount
            else:
                old_acc.current_balance += txn.amount

        txn.account_id = new_acc.id
        txn.type = new_type
        txn.amount = new_amount
        txn.category = ((request.form.get('category') or '').strip() or 'Genel')[:50]
        txn.description = (request.form.get('description') or '').strip()[:200]
        txn.person_name = (request.form.get('person_name') or '').strip()[:100]
        sc = (request.form.get('scope') or txn.scope or 'personal').strip().lower()
        if sc in ('personal', 'business'):
            txn.scope = sc
        txn.date = new_date

        # Apply new balance impact
        if new_type == 'income':
            new_acc.current_balance += new_amount
        else:
            new_acc.current_balance -= new_amount

        db.session.commit()
        flash('Hareket güncellendi.', 'success')
        return redirect(url_for('transactions.list_transactions'))

    return render_template('edit_transaction.html', txn=txn, accounts=accounts)


@transactions_bp.route('/bulk', methods=['POST'])
def bulk_action():
    """Bulk delete or bulk recategorize selected transactions (strictly user-scoped)."""
    uid = session['user_id']
    action = (request.form.get('action') or '').strip()
    raw_ids = request.form.getlist('txn_ids')
    ids = []
    for raw in raw_ids:
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    if not ids:
        flash('Toplu işlem için en az bir hareket seçin.', 'warning')
        return redirect(safe_referrer(url_for('transactions.list_transactions')))

    txns = Transaction.query.filter(Transaction.user_id == uid, Transaction.id.in_(ids)).all()
    if not txns:
        flash('Seçilen hareketler bulunamadı.', 'error')
        return redirect(safe_referrer(url_for('transactions.list_transactions')))

    if action == 'delete':
        acct_cache = {}
        for t in txns:
            acct = acct_cache.get(t.account_id)
            if acct is None:
                acct = Account.query.filter_by(id=t.account_id, user_id=uid).first()
                if acct is not None:
                    acct_cache[t.account_id] = acct
            if acct is not None:
                if t.type == 'income':
                    acct.current_balance -= t.amount
                else:
                    acct.current_balance += t.amount
            db.session.delete(t)
        db.session.commit()
        flash(f'{len(txns)} hareket silindi ve hesap bakiyeleri güncellendi.', 'success')
    elif action == 'recategorize':
        new_cat = (request.form.get('new_category') or '').strip()[:50]
        if not new_cat:
            flash('Yeni kategori adı boş olamaz.', 'error')
            return redirect(safe_referrer(url_for('transactions.list_transactions')))
        for t in txns:
            t.category = new_cat
        db.session.commit()
        flash(f'{len(txns)} hareketin kategorisi "{new_cat}" olarak güncellendi.', 'success')
    else:
        flash('Geçersiz toplu işlem.', 'error')
    return redirect(safe_referrer(url_for('transactions.list_transactions')))


@transactions_bp.route('/delete/<int:id>', methods=['POST'])
def delete_transaction(id):
    uid = session['user_id']
    transaction = Transaction.query.filter_by(id=id, user_id=uid).first()
    if transaction is None:
        flash('Hareket bulunamadı.', 'error')
        return redirect(url_for('transactions.list_transactions'))
    account = Account.query.filter_by(id=transaction.account_id, user_id=uid).first()
    if account is not None:
        if transaction.type == 'income':
            account.current_balance -= transaction.amount
        else:
            account.current_balance += transaction.amount
        db.session.add(account)
    db.session.delete(transaction)
    db.session.commit()
    flash('Hareket silindi.', 'success')
    return redirect(safe_referrer(url_for('transactions.list_transactions')))


@transactions_bp.route('/add', methods=['GET', 'POST'])
def add_transaction():
    uid = session['user_id']
    accounts = Account.query.filter_by(user_id=uid).all()
    if request.method == 'POST':
        try:
            account_id = int(request.form.get('account_id') or '')
        except (TypeError, ValueError):
            flash('Geçerli bir hesap seçin.', 'error')
            return render_template('add_transaction.html', accounts=accounts,
                                   receipt_data=None, last_receipt=None), 400

        # Strict ownership check before creating the transaction (prevents IDOR).
        account = Account.query.filter_by(id=account_id, user_id=uid).first()
        if account is None:
            flash('Seçilen hesap bulunamadı veya size ait değil.', 'error')
            return render_template('add_transaction.html', accounts=accounts,
                                   receipt_data=None, last_receipt=None), 403

        trans_type = request.form.get('type')
        if trans_type not in ('income', 'expense'):
            flash('Geçersiz işlem türü.', 'error')
            return render_template('add_transaction.html', accounts=accounts,
                                   receipt_data=None, last_receipt=None), 400

        amount = parse_money(request.form.get('amount'))
        if amount is None:
            flash('Miktar sıfırdan büyük geçerli bir sayı olmalıdır.', 'error')
            return render_template('add_transaction.html', accounts=accounts,
                                   receipt_data=None, last_receipt=None), 400

        category = (request.form.get('category') or '').strip() or 'Genel'
        description = (request.form.get('description') or '').strip()[:200]
        person_name = (request.form.get('person_name') or '').strip()[:100]
        date_str = (request.form.get('date') or '').strip()
        if date_str:
            date_obj = _parse_query_date(date_str)
            if date_obj is None:
                flash('Geçersiz tarih formatı (YYYY-AA-GG).', 'error')
                return render_template('add_transaction.html', accounts=accounts,
                                       receipt_data=None, last_receipt=None), 400
        else:
            date_obj = date.today()

        try:
            installments = int(request.form.get('installments') or 1)
        except (TypeError, ValueError):
            installments = 1

        if trans_type == 'expense' and 2 <= installments <= 36:
            from routes.api import create_installment_plan
            _, _, parts = create_installment_plan(
                uid=uid,
                account=account,
                total_amount=amount,
                installments=installments,
                category=category[:50],
                description=description,
                start_date=date_obj,
                person_name=person_name,
            )
            flash(
                f'{installments} taksitli harcama oluşturuldu: ilk taksit ({format_tl(parts[0])}) işlendi, kalan {installments - 1} taksit Yaklaşan Ödemelere eklendi.',
                'success',
            )
            if request.form.get('save_and_new') == '1':
                return redirect(url_for('transactions.add_transaction', account_id=account.id, date=date_obj.isoformat()))
            return redirect(url_for('transactions.list_transactions'))

        scope = (request.form.get('scope') or 'personal').strip().lower()
        if scope not in ('personal', 'business'):
            scope = 'personal'
        transaction = Transaction(
            user_id=uid,
            account_id=account.id,
            type=trans_type,
            amount=amount,
            category=category[:50],
            description=description,
            person_name=person_name,
            scope=scope,
            date=date_obj
        )
        db.session.add(transaction)

        if trans_type == 'income':
            account.current_balance += amount
        else:
            account.current_balance -= amount
        db.session.add(account)

        db.session.commit()
        flash('Hareket başarıyla eklendi.', 'success')
        if request.form.get('save_and_new') == '1':
            return redirect(url_for('transactions.add_transaction', account_id=account.id, date=date_obj.isoformat()))
        return redirect(url_for('transactions.list_transactions'))

    receipt_data = None
    prefill = session.pop('prefill_transaction', None)
    if prefill:
        receipt_data = prefill
        session.modified = True
    return render_template('add_transaction.html', accounts=accounts,
                           receipt_data=receipt_data, last_receipt=None)


# ---------------------------------------------------------------------------
# Receipt / OCR Scanning (delegates extraction to services.ocr)
# ---------------------------------------------------------------------------
CATEGORY_KEYWORDS = [
    ("Market", ["market", "bim", "a101", "sok", "şok", "migros", "seyir", "buyuk", "suk", "grocery", "mutfak"]),
    ("Faturalar", ["fatura", "elektrik", "su", "dogal", "doğal", "internet", "mobil", "telefon", "epay", "gaz", "abon"]),
    ("Akaryakıt", ["akaryakit", "akaryakıt", "benzin", "motorin", "oil", "fuel", "istasyon", "petrol", "otomotiv"]),
    ("Borç", ["kredi", "borrow", "deb", "alacak", "ödünç", "taksit", "kart", "borc", "borç"]),
    ("Alışveriş", ["giyim", "kuş", "kus", "ozel", "personal", "giys", "kose", "kozmetik", "cosmetic"]),
    ("Ulaşım", ["ulasim", "ulaşım", "toplu", "otobus", "otobüs", "metro", "taksi", "taxi", "public", "feri"]),
    ("Eğlence", ["sinema", "muzik", "müzik", "game", "oyun", "ticket", "film", "konser"]),
    ("Sağlık", ["eczane", "pharmacy", "doctor", "doktor", "hospital", "hastane", "medical"]),
]

DEFAULT_CATEGORY = "Market"


def _infer_category(text):
    lowered = (text or '').lower()
    for category, keywords in CATEGORY_KEYWORDS:
        if any(k.lower() in lowered for k in keywords):
            return category
    return DEFAULT_CATEGORY


def _extract_receipt_text(file_stream):
    """Delegate image/PDF text extraction to services.ocr."""
    filename = secure_filename(file_stream.filename or "")
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    raw = file_stream.read()
    if not raw:
        return ""
    text = pdf_to_text(raw) if ext == "pdf" else image_to_text(raw, filename)
    if text:
        return text
    try:
        return raw.decode("utf-8")
    except Exception:
        return ""


def _parse_receipt(text):
    """Produce a pre-filled transaction dict from extracted receipt text."""
    result = {
        "amount": None,
        "category": DEFAULT_CATEGORY,
        "description": "Yüklenen fiş (OCR)",
        "raw_text": text[:1000] if text else "",
    }
    if not text:
        return result

    result["category"] = _infer_category(text)
    result["amount"] = parse_receipt_text(text).get("price")

    for line in text.splitlines():
        line = line.strip()
        if line and not re.fullmatch(r"[\d\s.,:;:%\-/]+", line) and len(line) > 3:
            result["description"] = line[:150]
            break

    return result


@transactions_bp.route('/upload-receipt', methods=['GET', 'POST'])
def upload_receipt():
    """Standalone page where the user uploads a receipt image/PDF, the app
    attempts to parse it, and the parsed fields are used to pre-fill the
    transaction form."""
    parsed = None
    if request.method == 'POST':
        uploaded = request.files.get('receipt_file')
        text = ""
        if uploaded and uploaded.filename:
            text = _extract_receipt_text(uploaded)
        parsed = _parse_receipt(text)

        if parsed.get("amount"):
            session['prefill_transaction'] = parsed
            flash('Fiş tarandı ve form dolduruldu.', 'success')
            return redirect(url_for('transactions.add_transaction'))

    accounts = Account.query.filter_by(user_id=session['user_id']).all()
    return render_template('upload_receipt.html', accounts=accounts,
                           receipt_data=parsed, last_receipt=None,
                           standalone=True)


# ---------------------------------------------------------------------------
# Bulk CSV Import (supports Turkish Excel ';' and standard ',' CSVs)
# ---------------------------------------------------------------------------
_MAX_IMPORT_ROWS = 2000


@transactions_bp.route('/import-template')
def download_import_template():
    """Download a ready-to-fill Turkish Excel CSV sample template (UTF-8 BOM + ';')."""
    today_str = date.today().strftime('%d.%m.%Y')
    out = io.StringIO()
    out.write('\ufeff')
    writer = csv.writer(out, delimiter=';')
    writer.writerow(['Tarih', 'Tür', 'Tutar', 'Kategori', 'Açıklama', 'Kişi'])
    writer.writerow([today_str, 'Gider', '450,50', 'Market', 'Haftalık alışveriş', ''])
    writer.writerow([today_str, 'Gelir', '35000,00', 'Maaş', 'Aylık maaş', ''])
    return Response(
        out.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': 'attachment; filename=ornek_hareket_sablonu.csv'},
    )


@transactions_bp.route('/import', methods=['GET', 'POST'])
def import_csv():
    uid = session['user_id']
    accounts = Account.query.filter_by(user_id=uid).order_by(
        Account.is_default.desc(), Account.id.asc()
    ).all()
    if request.method == 'POST':
        try:
            account_id = int(request.form.get('account_id') or '')
        except (TypeError, ValueError):
            flash('Geçerli bir hedef hesap seçin.', 'error')
            return render_template('import_transactions.html', accounts=accounts), 400

        account = Account.query.filter_by(id=account_id, user_id=uid).first()
        if account is None:
            flash('Seçilen hesap bulunamadı veya size ait değil.', 'error')
            return render_template('import_transactions.html', accounts=accounts), 403

        uploaded = request.files.get('csv_file')
        if not uploaded or not uploaded.filename:
            flash('Lütfen bir dosya (.xlsx, .csv veya .pdf) seçin.', 'error')
            return render_template('import_transactions.html', accounts=accounts), 400

        raw_bytes = uploaded.read()
        skip_duplicates = request.form.get('skip_duplicates') == '1'
        card_mode = request.form.get('card_mode') == '1'
        items, err = parse_statement_file(uploaded.filename, raw_bytes, card_mode=card_mode)
        if err:
            flash(err, 'error')
            return render_template('import_transactions.html', accounts=accounts), 400

        items = items[:_MAX_IMPORT_ROWS]

        # Optional duplicate guard: skip rows that already exist with the same
        # (date, type, amount, description) on this account.
        skipped_duplicates = 0
        if skip_duplicates:
            existing = {
                (r[0], r[1], r[2], r[3])
                for r in db.session.query(
                    Transaction.date, Transaction.type, Transaction.amount, Transaction.description
                ).filter(
                    Transaction.user_id == uid,
                    Transaction.account_id == account.id,
                ).all()
            }

        imported = 0
        skipped = 0
        balance_delta = Decimal('0.00')
        for it in items:
            txn_date = it['date']
            txn_type = it['type']
            amount = it['amount']
            category = (it.get('category') or infer_statement_category(it.get('description') or '', txn_type))[:50]
            description = (it.get('description') or '')[:200]
            person = (it.get('person') or '')[:100]

            if skip_duplicates:
                key = (txn_date, txn_type, amount, description)
                if key in existing:
                    skipped_duplicates += 1
                    continue
                existing.add(key)

            txn = Transaction(
                user_id=uid,
                account_id=account.id,
                type=txn_type,
                amount=amount,
                category=category,
                description=description,
                person_name=person,
                date=txn_date,
            )
            db.session.add(txn)
            balance_delta += amount if txn_type == 'income' else -amount
            imported += 1

        if imported == 0:
            db.session.rollback()
            flash('İçe aktarılabilecek geçerli satır bulunamadı.', 'warning')
            return render_template('import_transactions.html', accounts=accounts), 400

        account.current_balance += balance_delta
        db.session.add(account)
        db.session.commit()
        msg = f'{imported} hareket "{account.name}" hesabına aktarıldı.'
        if skipped or skipped_duplicates:
            msg += f' ({skipped + skipped_duplicates} satır atlandı.)'
        flash(msg, 'success')
        return redirect(url_for('transactions.list_transactions'))

    return render_template('import_transactions.html', accounts=accounts)


@transactions_bp.route('/import-preview', methods=['POST'])
def import_preview():
    """Preview parsed statement rows as JSON without committing them."""
    uid = session['user_id']
    try:
        payload = request.get_json(silent=True) or {}
    except Exception:
        payload = {}
    content_b64 = (payload.get('content_base64') or '').strip()
    filename = (payload.get('filename') or '').strip()
    card_mode = str(payload.get('card_mode') or '') in ('1', 'true')
    skip_duplicates = str(payload.get('skip_duplicates') or '') in ('1', 'true')

    if not content_b64:
        return jsonify(error='İçerik gönderilmedi.'), 400
    try:
        raw_bytes = base64.b64decode(content_b64)
    except Exception:
        return jsonify(error='Dosya içeriği okunamadı.'), 400
    if not filename:
        filename = 'ornek.csv'

    items, err = parse_statement_file(filename, raw_bytes, card_mode=card_mode)
    if err:
        return jsonify(error=err, items=[]), 400

    items = items[:_MAX_IMPORT_ROWS]
    preview_items = []
    seen = set()
    if skip_duplicates:
        raw_acc_id = payload.get('account_id')
        acc_id = None
        if raw_acc_id not in (None, ''):
            try:
                acc_id = int(raw_acc_id)
            except (TypeError, ValueError):
                acc_id = None
        db_q = db.session.query(
            Transaction.date, Transaction.type, Transaction.amount, Transaction.description
        ).filter(Transaction.user_id == uid)
        if acc_id is not None:
            owned = Account.query.filter_by(id=acc_id, user_id=uid).first()
            if owned is not None:
                db_q = db_q.filter(Transaction.account_id == owned.id)
        for r_date, r_type, r_amt, r_desc in db_q.all():
            seen.add((r_date.isoformat(), r_type, str(r_amt), (r_desc or '')[:200]))

    skipped_duplicate_count = 0
    for it in items:
        category = (it.get('category') or infer_statement_category(it.get('description') or '', it['type']))[:50]
        row = {
            'date': it['date'].isoformat(),
            'type': it['type'],
            'amount': str(it['amount']),
            'category': category,
            'description': (it.get('description') or '')[:200],
            'person': (it.get('person') or '')[:100],
            'skipped': False,
        }
        if skip_duplicates:
            key = (row['date'], row['type'], row['amount'], row['description'])
            if key in seen:
                row['skipped'] = True
                skipped_duplicate_count += 1
            seen.add(key)
        preview_items.append(row)

    return jsonify({
        'items': preview_items,
        'count': len(preview_items),
        'skipped_duplicate_count': skipped_duplicate_count,
    })