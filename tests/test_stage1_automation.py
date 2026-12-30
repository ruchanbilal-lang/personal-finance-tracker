"""Tests for Stage 1: Android Share Target, Bulk SMS Paste & Dedupe,
Excel (.xlsx) / CSV / PDF Statement Import, Mobile Token Auth, Webhook & KVKK pages."""
import base64
import io
import json
from datetime import date
from decimal import Decimal
import openpyxl

from models import Account, ApiToken, SmsInbox, Transaction, User, db
from services.sms_parser import parse_bank_sms, split_sms_batch


def _create_user_and_login(app, client, username, password='Password123'):
    with app.app_context():
        user = User.query.filter_by(username=username).first()
        if user is None:
            user = User(username=username, email=f'{username}@example.com')
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
        uid = user.id
    r = client.post('/login', data={'username': username, 'password': password})
    assert r.status_code in (200, 302)
    return uid


def test_manifest_share_target_and_receipts_prefill(app, client):
    _create_user_and_login(app, client, 's1_share')
    r_m = client.get('/manifest.json')
    assert r_m.status_code == 200
    data = json.loads(r_m.get_data(as_text=True))
    assert data['share_target']['action'] == '/receipts'
    assert data['share_target']['params']['text'] == 'text'

    sms = 'Ziraat Bankası 1234 nolu kartınızdan 199,90 TL harcama yapılmıştır. Mağaza: BİM'
    r_rec = client.get('/receipts', query_string={'text': sms})
    assert r_rec.status_code == 200
    assert '199,90 TL' in r_rec.get_data(as_text=True)


def test_sms_parser_direction_noise_and_batch_split():
    inc = parse_bank_sms('Enpara hesabınıza 35.000,00 TL maaş yatırılmıştır.')
    assert inc['direction'] == 'income'
    assert inc['category_tr'] == 'Maaş'
    assert inc['is_transaction'] is True

    refund = parse_bank_sms('Akbank kartınıza 250,00 TL harcama iade edildi.')
    assert refund['direction'] == 'income'
    assert refund['category_tr'] == 'İade'

    otp = parse_bank_sms('Garanti BBVA tek kullanımlık doğrulama kodunuz: 482910. Kimseyle paylaşmayın.')
    assert otp['is_noise'] is True
    assert otp['is_transaction'] is False

    batch = split_sms_batch(
        'Ziraat 100,00 TL market harcaması\n\n'
        'Ziraat 100,00 TL market harcaması\n\n'
        'Enpara 500,00 TL gelen FAST'
    )
    assert len(batch) == 2  # internal exact duplicate removed


def test_bulk_sms_batch_preview_dedupe_and_commit(app, client):
    uid = _create_user_and_login(app, client, 's1_batch')
    with app.app_context():
        acc = Account(user_id=uid, name='Ziraat Vadesiz', type='Bank', is_default=True,
                      initial_balance=Decimal('1000.00'), current_balance=Decimal('1000.00'))
        db.session.add(acc)
        db.session.flush()
        db.session.add(Transaction(
            user_id=uid, account_id=acc.id, type='expense', amount=Decimal('250.00'),
            category='Market', description='Önceki kayıt', date=date.today(),
        ))
        db.session.commit()
        acc_id = acc.id

    text = (
        'Ziraat Bankası 250,00 TL BİM market harcaması.\n\n'
        'Enpara hesabınıza 1.000,00 TL maaş yatırılmıştır.\n\n'
        'Doğrulama kodunuz 991122 kimseyle paylaşmayın.'
    )
    r_prev = client.post('/api/parse-sms/batch', json={'text': text})
    assert r_prev.status_code == 200
    items = r_prev.get_json()['items']
    assert len(items) == 3
    assert items[0]['is_duplicate'] is True
    assert items[1]['direction'] == 'income' and items[1]['is_duplicate'] is False
    assert items[2]['is_noise'] is True and items[2]['is_transaction'] is False

    # Commit the salary income item
    r_com = client.post('/api/parse-sms/batch-commit', json={
        'items': [{
            'date': items[1]['date'], 'type': 'income', 'account_id': acc_id,
            'category': 'Maaş', 'description': 'SMS Maaş', 'amount': '1000.00',
        }]
    })
    assert r_com.status_code == 201
    assert r_com.get_json()['imported'] == 1
    with app.app_context():
        assert db.session.get(Account, acc_id).current_balance == Decimal('2000.00')


def test_xlsx_statement_import_preview_and_db_dedupe(app, client):
    uid = _create_user_and_login(app, client, 's1_xlsx')
    with app.app_context():
        acc = Account(user_id=uid, name='Ekstre Hesabı', type='Bank', is_default=True,
                      initial_balance=Decimal('5000.00'), current_balance=Decimal('5000.00'))
        db.session.add(acc)
        db.session.commit()
        acc_id = acc.id

    # Build a realistic Turkish bank .xlsx with metadata rows above the header
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(['Banka Hesap Ekstresi'])
    ws.append(['Müşteri: Demo Kullanıcı'])
    ws.append([])
    ws.append(['Tarih', 'Açıklama', 'Borç', 'Alacak'])
    ws.append(['20.12.2026', 'Migros Market Alışverişi', '450,50', ''])
    ws.append(['21.12.2026', 'Aralık Maaş Ödemesi', '', '25.000,00'])
    buf = io.BytesIO()
    wb.save(buf)
    xlsx_bytes = buf.getvalue()

    # 1. Preview works on binary .xlsx base64
    r_prev = client.post('/transactions/import-preview', json={
        'filename': 'ekstre.xlsx',
        'account_id': acc_id,
        'skip_duplicates': 1,
        'card_mode': 0,
        'content_base64': base64.b64encode(xlsx_bytes).decode('ascii'),
    })
    assert r_prev.status_code == 200
    p_data = r_prev.get_json()
    assert p_data['count'] == 2
    assert p_data['items'][0]['category'] == 'Market'
    assert p_data['items'][1]['category'] == 'Maaş'

    # 2. Import commits exact Decimal balance delta (5000 - 450.50 + 25000 = 29549.50)
    r_imp = client.post(
        '/transactions/import',
        data={'account_id': str(acc_id), 'skip_duplicates': '1', 'csv_file': (io.BytesIO(xlsx_bytes), 'ekstre.xlsx')},
        content_type='multipart/form-data',
        follow_redirects=False,
    )
    assert r_imp.status_code == 302
    with app.app_context():
        assert db.session.get(Account, acc_id).current_balance == Decimal('29549.50')

    # 3. Preview again with skip_duplicates=1 detects existing DB rows!
    r_prev2 = client.post('/transactions/import-preview', json={
        'filename': 'ekstre.xlsx',
        'account_id': acc_id,
        'skip_duplicates': 1,
        'content_base64': base64.b64encode(xlsx_bytes).decode('ascii'),
    })
    assert r_prev2.status_code == 200
    assert r_prev2.get_json()['skipped_duplicate_count'] == 2


def test_mobile_token_auth_webhook_and_security_invariant(app, client):
    uid = _create_user_and_login(app, client, 's1_tok')
    with app.app_context():
        acc = Account(user_id=uid, name='Garanti Kart', type='CreditCard', is_default=True,
                      initial_balance=Decimal('0.00'), current_balance=Decimal('0.00'))
        db.session.add(acc)
        db.session.commit()
        acc_id = acc.id

    # SECURITY INVARIANT: bogus Authorization header MUST return 401 even with valid session cookie
    r_bogus = client.get('/api/accounts', headers={'Authorization': 'Bearer fpu_totally_invalid'})
    assert r_bogus.status_code == 401

    # Issue a real stateless mobile token
    anon = app.test_client()
    r_tok = anon.post('/api/auth/token', json={
        'username': 's1_tok', 'password': 'Password123', 'device_name': 'iPhone Test',
    })
    assert r_tok.status_code == 201
    token = r_tok.get_json()['token']
    headers = {'X-API-Key': token}

    # OTP SMS is ignored and never saved to SmsInbox
    r_otp = anon.post('/api/sms-webhook', headers=headers, json={
        'message': 'Garanti BBVA onay kodunuz: 123456. Kimseyle paylaşmayınız.',
    })
    assert r_otp.status_code == 200
    assert r_otp.get_json()['ignored'] is True
    with app.app_context():
        assert SmsInbox.query.filter_by(user_id=uid).count() == 0

    # Real bank SMS auto-commits & adjusts balance
    r_ok = anon.post('/api/sms-webhook', headers=headers, json={
        'message': 'Garanti BBVA 1234 nolu kartınızdan 320,00 TL Eczane harcaması.',
        'source': 'ios_shortcuts',
    })
    assert r_ok.status_code == 201
    assert r_ok.get_json()['committed'] is True
    with app.app_context():
        assert db.session.get(Account, acc_id).current_balance == Decimal('-320.00')

    # Same SMS again is treated as duplicate and queued in pending SmsInbox
    r_dup = anon.post('/api/sms-webhook', headers=headers, json={
        'message': 'Garanti BBVA 1234 nolu kartınızdan 320,00 TL Eczane harcaması.',
        'source': 'ios_shortcuts',
    })
    assert r_dup.status_code == 202
    assert r_dup.get_json()['duplicate'] is True

    # Revoking token immediately blocks further API calls
    with app.app_context():
        tok_row = ApiToken.query.filter_by(user_id=uid).first()
        tok_id = tok_row.id
    client.post(f'/automation/tokens/revoke/{tok_id}')
    assert anon.get('/api/accounts', headers={'Authorization': f'Bearer {token}'}).status_code == 401


def test_public_privacy_and_kvkk_routes(app):
    anon = app.test_client()
    for path in ('/privacy', '/kvkk'):
        r = anon.get(path)
        assert r.status_code == 200
        assert 'KVKK' in r.get_data(as_text=True)
