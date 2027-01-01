"""Tests for v1.5.0: ARMA Kasam brand, Shared Family Vaults (Aile Kasası), and Google Sign-In."""
import time
import pytest
from app import create_app
from models import SharedVault, User, db


@pytest.fixture
def app():
    application = create_app(database_uri='sqlite:///:memory:')
    with application.app_context():
        yield application


@pytest.fixture
def client(app):
    return app.test_client()


def _register_api(client, username, email, password='Password123!'):
    resp = client.post('/api/auth/register', json={
        'username': username,
        'email': email,
        'password': password,
    })
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()['token'], resp.get_json()['user']


def test_arma_kasam_brand_on_public_pages(client):
    for path in ('/login', '/register', '/demo', '/indir', '/privacy', '/account-deletion', '/manifest.json'):
        resp = client.get(path)
        assert resp.status_code == 200, path
        body = resp.get_data(as_text=True)
        assert 'ARMA Kasam' in body, f'Missing ARMA Kasam brand on {path}'


def test_shared_vault_full_lifecycle_and_idor_protection(client, app):
    tok_a, user_a = _register_api(client, 'bilal_a', 'bilal_a@example.com')
    tok_b, user_b = _register_api(client, 'ayse_b', 'ayse_b@example.com')
    tok_c, _ = _register_api(client, 'stranger_c', 'stranger_c@example.com')

    h_a = {'Authorization': f'Bearer {tok_a}'}
    h_b = {'Authorization': f'Bearer {tok_b}'}
    h_c = {'Authorization': f'Bearer {tok_c}'}

    # 1. Bilal creates "Ev Bütçesi"
    r = client.post('/api/shared-vaults', json={'name': 'Ev Bütçesi'}, headers=h_a)
    assert r.status_code == 201
    vault = r.get_json()['vault']
    vid = vault['id']
    code = vault['invite_code']
    assert code.startswith('ARMA-')
    assert vault['is_owner'] is True
    assert vault['member_count'] == 1

    # 2. Ayse joins using lowercase invite code
    r = client.post('/api/shared-vaults/join', json={'invite_code': code.lower()}, headers=h_b)
    assert r.status_code == 200
    assert r.get_json()['vault']['member_count'] == 2

    # 3. Bilal adds 20.000 TL contribution, Ayse adds 3.500 TL market expense
    r1 = client.post(f'/api/shared-vaults/{vid}/transactions', json={
        'type': 'income', 'amount': 20000, 'category': 'Maaş Katkısı', 'description': 'Ocak katkısı',
    }, headers=h_a)
    assert r1.status_code == 201
    tx1_id = r1.get_json()['id']

    r2 = client.post(f'/api/shared-vaults/{vid}/transactions', json={
        'type': 'expense', 'amount': 3500, 'category': 'Market', 'description': 'Migros alışveriş',
    }, headers=h_b)
    assert r2.status_code == 201
    tx2_id = r2.get_json()['id']
    v_after = r2.get_json()['vault']
    assert v_after['balance'] == pytest.approx(16500.0)
    assert v_after['total_income'] == pytest.approx(20000.0)
    assert v_after['total_expense'] == pytest.approx(3500.0)
    members_by_name = {m['username']: m for m in v_after['members']}
    assert members_by_name['bilal_a']['income'] == pytest.approx(20000.0)
    assert members_by_name['ayse_b']['expense'] == pytest.approx(3500.0)

    # 4. IDOR: outsider cannot add/delete; member Ayse cannot delete Bilal's tx; owner Bilal CAN delete Ayse's tx
    assert client.post(f'/api/shared-vaults/{vid}/transactions', json={
        'type': 'expense', 'amount': 100, 'category': 'Market',
    }, headers=h_c).status_code == 403
    assert client.delete(f'/api/shared-vaults/{vid}/transactions/{tx1_id}', headers=h_b).status_code == 403
    assert client.delete(f'/api/shared-vaults/{vid}/transactions/{tx2_id}', headers=h_a).status_code == 200

    # 5. Owner leaves -> Ayse becomes owner; then Ayse leaves -> vault deleted cleanly
    r_leave1 = client.post(f'/api/shared-vaults/{vid}/leave', headers=h_a)
    assert r_leave1.status_code == 200
    assert r_leave1.get_json()['outcome'] == 'left'

    r_list_b = client.get('/api/shared-vaults', headers=h_b)
    assert r_list_b.status_code == 200
    assert r_list_b.get_json()['vaults'][0]['is_owner'] is True

    r_leave2 = client.post(f'/api/shared-vaults/{vid}/leave', headers=h_b)
    assert r_leave2.status_code == 200
    assert r_leave2.get_json()['outcome'] == 'deleted'

    with app.app_context():
        assert db.session.get(SharedVault, vid) is None


def test_shared_vault_web_page_renders(client):
    client.post('/register', data={
        'email': 'web_aile@example.com',
        'password': 'Password123!',
        'auto_login': '1',
    })
    resp = client.get('/aile/')
    assert resp.status_code == 200
    assert 'Aile' in resp.get_data(as_text=True)


def test_google_auth_providers_and_token_verification(client, app, monkeypatch):
    # Unconfigured by default -> cleanly reports disabled and rejects token
    monkeypatch.delenv('GOOGLE_CLIENT_ID', raising=False)
    monkeypatch.delenv('GOOGLE_CLIENT_IDS', raising=False)
    r = client.get('/api/auth/providers')
    assert r.status_code == 200
    assert r.get_json()['google_enabled'] is False
    assert client.post('/api/auth/google', json={'id_token': 'x' * 30}).status_code == 400

    # Enable with test Client ID and mock Google tokeninfo response
    monkeypatch.setenv('GOOGLE_CLIENT_ID', 'test-client-id.apps.googleusercontent.com')
    r_on = client.get('/api/auth/providers')
    assert r_on.get_json()['google_enabled'] is True
    assert r_on.get_json()['google_client_id'] == 'test-client-id.apps.googleusercontent.com'

    from services import google_auth
    monkeypatch.setattr(google_auth, '_fetch_google_tokeninfo', lambda tok: {
        'aud': 'test-client-id.apps.googleusercontent.com',
        'iss': 'https://accounts.google.com',
        'sub': 'google-sub-999111',
        'email': 'veli.yilmaz@gmail.com',
        'email_verified': 'true',
        'exp': str(int(time.time()) + 3600),
        'name': 'Veli Yılmaz',
    })

    # First login creates account + default wallet + returns Bearer token
    r1 = client.post('/api/auth/google', json={'id_token': 'valid_mock_google_id_token_12345'})
    assert r1.status_code == 201
    d1 = r1.get_json()
    assert d1['created'] is True
    assert d1['user']['email'] == 'veli.yilmaz@gmail.com'
    assert d1['token']

    # Second login returns existing user without duplicate
    r2 = client.post('/api/auth/google', json={'id_token': 'valid_mock_google_id_token_12345'})
    assert r2.status_code == 201
    assert r2.get_json()['created'] is False
    assert r2.get_json()['user']['id'] == d1['user']['id']

    # Wrong aud must be rejected
    monkeypatch.setattr(google_auth, '_fetch_google_tokeninfo', lambda tok: {
        'aud': 'wrong-attacker-client.apps.googleusercontent.com',
        'iss': 'https://accounts.google.com',
        'sub': 'evil-sub',
        'email': 'evil@gmail.com',
        'email_verified': 'true',
        'exp': str(int(time.time()) + 3600),
    })
    r_bad = client.post('/api/auth/google', json={'id_token': 'forged_mock_google_id_token_12345'})
    assert r_bad.status_code == 400


def test_live_walkthrough_bugfixes_remaining_types_titles_and_emojis(client, app):
    """Regression suite for all 6 issues caught during the live browser walkthrough."""
    from datetime import date
    from decimal import Decimal
    from models import Account, UpcomingPayment

    # 1. Register & login via web
    client.post('/register', data={
        'email': 'livefix@example.com',
        'password': 'Password123!',
    }, follow_redirects=True)
    client.post('/login', data={
        'username': 'livefix@example.com',
        'password': 'Password123!',
    }, follow_redirects=True)

    # 2. Legacy + canonical CreditCard types must merge into a single Kredi Kartı (2) group
    with app.app_context():
        u = User.query.filter_by(email='livefix@example.com').first()
        db.session.add(Account(user_id=u.id, name='Eski Kart', type='credit_card', initial_balance=Decimal('0'), current_balance=Decimal('0')))
        db.session.add(Account(user_id=u.id, name='Yeni Kart', type='CreditCard', initial_balance=Decimal('0'), current_balance=Decimal('0')))
        db.session.commit()

    acc_html = client.get('/accounts/').get_data(as_text=True)
    assert 'ARMA Kasam' in acc_html
    assert 'Kişisel Finans Takip' not in acc_html
    assert acc_html.count('<strong class="text-white">Kredi Kartı</strong>') == 1
    assert '(2)' in acc_html

    # 3. Partial collection of a receivable must propagate remaining_amount to /, /reports/, /calendar/, /debts/
    with app.app_context():
        u = User.query.filter_by(email='livefix@example.com').first()
        rec = UpcomingPayment(
            user_id=u.id,
            title='Elden Alacak Test',
            amount=Decimal('1500.00'),
            paid_amount=Decimal('0.00'),
            due_date=date.today(),
            category='Alacak',
            direction='receivable',
            counterparty='Ahmet',
        )
        db.session.add(rec)
        db.session.commit()
        rec_id = rec.id

    r_part = client.post(f'/debts/partial-pay/{rec_id}', data={'partial_amount': '500'}, follow_redirects=True)
    assert r_part.status_code == 200
    part_html = r_part.get_data(as_text=True)
    assert '1.000,00 ₺' in part_html
    assert '1,000.00 ₺' not in part_html

    # Dashboard shows remaining 1.000,00 ₺ and smart link to /debts/ (not empty /payments/)
    dash_html = client.get('/').get_data(as_text=True)
    assert 'Ana Sayfa — ARMA Kasam' in dash_html
    assert 'Kişisel Finans Takip' not in dash_html
    assert '+1.000,00 ₺' in dash_html
    assert 'Bekleyen Alacaklar' in dash_html
    assert 'Borç &amp; Alacaklara git' in dash_html

    # Reports 30-day cashflow uses remaining +1.000,00 ₺, not full 1.500,00 ₺
    rep_html = client.get('/reports/').get_data(as_text=True)
    assert 'ARMA Kasam' in rep_html
    assert '1.000,00 ₺' in rep_html
    assert '+1.500,00 ₺' not in rep_html

    # Payments mark_paid on partially paid payable deducts ONLY remaining balance (no double-charge)
    with app.app_context():
        u = User.query.filter_by(email='livefix@example.com').first()
        wallet = Account.query.filter_by(user_id=u.id).first()
        start_bal = Decimal(str(wallet.current_balance))
        bill = UpcomingPayment(
            user_id=u.id,
            title='Elektrik Faturası',
            amount=Decimal('600.00'),
            paid_amount=Decimal('200.00'),
            due_date=date.today(),
            category='Faturalar',
            direction='payable',
        )
        db.session.add(bill)
        db.session.commit()
        bill_id = bill.id
        wallet_id = wallet.id

    client.post(f'/payments/pay/{bill_id}', data={'account_id': str(wallet_id)}, follow_redirects=True)
    with app.app_context():
        wallet = db.session.get(Account, wallet_id)
        assert Decimal(str(wallet.current_balance)) == start_bal - Decimal('400.00')

    # 4. Zero Windows tofu coin emoji (U+1FA99) on public/asset pages
    for p in ('/demo', '/indir', '/assets/', '/assets/add'):
        body = client.get(p).get_data(as_text=True)
        assert '\U0001fa99' not in body, f'Broken coin emoji left on {p}'
        assert 'Kişisel Finans Takip' not in body, f'Old brand left on {p}'


def test_round2_ux_simplification_and_deep_qa_bugfixes(client, app):
    """Regression suite for UX navbar simplification + all 8 Round 2 QA fixes."""
    from datetime import date, timedelta
    from decimal import Decimal
    from models import Account, Transaction, UpcomingPayment
    from services.sms_parser import parse_bank_sms

    # 1. SMS parser: extracts merchant from "MIGROS işyerinde" AND returns amount=None on OTP noise
    sms_ok = parse_bank_sms(
        'Garanti BBVA: 4512 ile biten kartınızdan 01.01.2027 tarihinde MIGROS işyerinde 315,50 TL harcama yapılmıştır.'
    )
    assert sms_ok['amount'] == pytest.approx(315.50)
    assert sms_ok['merchant'] == 'MIGROS'
    assert sms_ok['is_noise'] is False

    sms_otp = parse_bank_sms(
        'Ziraat Bankası: İşleminiz için tek kullanımlık doğrulama şifreniz 482910. Kimseyle paylaşmayınız.'
    )
    assert sms_otp['is_noise'] is True
    assert sms_otp['amount'] is None
    assert sms_otp['is_transaction'] is False

    # 2. Register & login via web
    client.post('/register', data={'email': 'qa2@example.com', 'password': 'Password123!'}, follow_redirects=True)
    client.post('/login', data={'username': 'qa2@example.com', 'password': 'Password123!'}, follow_redirects=True)

    with app.app_context():
        u = User.query.filter_by(email='qa2@example.com').first()
        a1 = Account.query.filter_by(user_id=u.id).first()
        if a1 is None:
            a1 = Account(user_id=u.id, name='Nakit', type='Cash', is_default=True, initial_balance=Decimal('5000'), current_balance=Decimal('5000'))
            db.session.add(a1)
        a2 = Account(user_id=u.id, name='Banka 2', type='Bank', initial_balance=Decimal('0'), current_balance=Decimal('0'))
        db.session.add(a2)
        db.session.flush()
        today = date.today()
        # Real expense 200 TL + internal transfer 1000 TL (out + in)
        db.session.add_all([
            Transaction(user_id=u.id, account_id=a1.id, type='expense', amount=Decimal('200.00'), category='Market', description='Migros', date=today),
            Transaction(user_id=u.id, account_id=a1.id, type='expense', amount=Decimal('1000.00'), category='Transfer', description='Transfer -> Banka 2', date=today),
            Transaction(user_id=u.id, account_id=a2.id, type='income', amount=Decimal('1000.00'), category='Transfer', description='Transfer <- Nakit', date=today),
            UpcomingPayment(user_id=u.id, title='Elektrik Faturası', amount=Decimal('650.00'), due_date=today + timedelta(days=2), category='Faturalar', direction='payable'),
            UpcomingPayment(user_id=u.id, title='Ahmet Alacak', amount=Decimal('1500.00'), paid_amount=Decimal('500.00'), due_date=today + timedelta(days=1), category='Alacak', direction='receivable'),
        ])
        db.session.commit()
        a1_id = a1.id

    # 3. Assistant monthly query MUST exclude Transfer (200 TL, not 1200 TL)
    r_exp = client.post('/api/assistant/parse', json={'text': 'Bu ay ne kadar harcadım?'})
    assert r_exp.status_code == 200
    d_exp = r_exp.get_json()
    assert d_exp['summary']['expense'] == pytest.approx(200.0)
    assert '200,00 ₺' in d_exp['reply']

    # 4. Assistant upcoming query MUST separate payables (650 TL) from receivables (+1.000 TL)
    r_up = client.post('/api/assistant/parse', json={'text': 'Yaklaşan ödemelerim neler?'})
    assert r_up.status_code == 200
    d_up = r_up.get_json()
    assert d_up['summary']['upcoming_total'] == pytest.approx(650.0)
    assert d_up['summary']['upcoming_receivable_total'] == pytest.approx(1000.0)
    assert '650,00 ₺' in d_up['reply']
    assert '+1.000,00 ₺' in d_up['reply']

    # 5. Calendar day summary MUST exclude Transfer rows from day_in / day_out
    cal_html = client.get('/calendar/').get_data(as_text=True)
    assert 'ARMA Kasam' in cal_html
    assert '-1.200,00 ₺' not in cal_html

    # 6. Installment creation flash toast uses Turkish 1.000,00 ₺ format
    r_inst = client.post('/transactions/add', data={
        'account_id': str(a1_id),
        'type': 'expense',
        'amount': '3000',
        'installments': '3',
        'category': 'Alışveriş',
        'description': 'Kulaklık',
        'date': date.today().isoformat(),
    }, follow_redirects=True)
    inst_html = r_inst.get_data(as_text=True)
    assert '1.000,00 ₺' in inst_html
    assert '1000.00 ₺' not in inst_html

    # 7. Single-row simplified nav, no duplicate Asistan/Akıllı Giriş clutter, Plan & Borçlar tabs, & sub-page titles
    dash_html = client.get('/').get_data(as_text=True)
    assert 'Plan &amp; Borçlar' in dash_html
    assert 'Diğer ▾' in dash_html
    assert 'Sesli Asistan' not in dash_html
    assert 'Sesle Ekle' not in dash_html
    assert 'Akıllı Giriş' not in dash_html

    for url in (f'/accounts/{a1_id}', '/transactions/add', '/automation/', '/payments/', '/debts/', '/recurring/'):
        page_html = client.get(url).get_data(as_text=True)
        assert '— ARMA Kasam</title>' in page_html, f'Missing ARMA Kasam title suffix on {url}'
    assert 'Finans PWA' not in client.get('/automation/').get_data(as_text=True)


def test_deep_audit_safe_spend_card_math_json_backup_and_edit_asset(client, app):
    """Regression tests for credit card safe-to-spend math, v3 JSON backup/restore, edit_asset storage_type, and sw.js."""
    import io
    import json
    from datetime import date
    from decimal import Decimal
    from models import Account, Asset, Transaction, UpcomingPayment
    from services.finance_insights import compute_daily_safe_spend

    client.post('/register', data={'email': 'audit3@example.com', 'password': 'Password123!'}, follow_redirects=True)
    client.post('/login', data={'username': 'audit3@example.com', 'password': 'Password123!'}, follow_redirects=True)

    with app.app_context():
        u = User.query.filter_by(email='audit3@example.com').first()
        cash = Account(user_id=u.id, name='Nakit', type='Cash', is_default=True, initial_balance=Decimal('10000'), current_balance=Decimal('9500'))
        card = Account(user_id=u.id, name='Bonus', type='Kredi Kartı', initial_balance=Decimal('0'), current_balance=Decimal('-1000'), credit_limit=Decimal('25000'), statement_day=15, due_day=25)
        db.session.add_all([cash, card])
        db.session.flush()
        today = date.today()
        # 500 TL liquid spend today + 1000 TL credit card spend today
        db.session.add_all([
            Transaction(user_id=u.id, account_id=cash.id, type='expense', amount=Decimal('500'), category='Market', scope='business', date=today),
            Transaction(user_id=u.id, account_id=card.id, type='expense', amount=Decimal('1000'), category='Alışveriş', scope='personal', date=today),
            UpcomingPayment(user_id=u.id, title='Kısmi Borç', amount=Decimal('1500'), paid_amount=Decimal('500'), due_date=today, category='Borç', direction='payable'),
            Asset(user_id=u.id, name='Çeyrek Altın', asset_type='gold', symbol='CEYREK', quantity=Decimal('2'), unit_cost=Decimal('9000'), current_price=Decimal('9500'), storage_type='physical'),
        ])
        db.session.commit()
        uid = u.id
        asset_id = Asset.query.filter_by(user_id=uid).first().id

        # 1. Credit card spend MUST NOT inflate remaining_pool, and ONLY BDDK min payment (20% of 1000 = 200) is reserved!
        # start_of_day liquid = 9500 + 500 = 10000; minus pending remaining 1000 - card min payment 200 = 8800
        dss = compute_daily_safe_spend(uid, today=today)
        assert dss['remaining_pool'] == pytest.approx(8800.0)
        assert dss['card_min_payment'] == pytest.approx(200.0)
        assert dss['today_spent'] == pytest.approx(1500.0)

    # 2. edit_asset.html renders storage_type selector with 'physical' selected
    edit_html = client.get(f'/assets/edit/{asset_id}').get_data(as_text=True)
    assert 'name="storage_type"' in edit_html
    assert 'value="physical" selected' in edit_html

    # 3. Export v3 JSON backup preserves statement_day, due_day, scope, paid_amount, storage_type
    exp_resp = client.get('/profile/export-json')
    assert exp_resp.status_code == 200
    assert 'arma_kasam_yedek_' in exp_resp.headers.get('Content-Disposition', '')
    backup_bytes = exp_resp.data
    backup = json.loads(backup_bytes.decode('utf-8'))
    assert backup['version'] == 3
    card_row = [a for a in backup['accounts'] if a['name'] == 'Bonus'][0]
    assert card_row['statement_day'] == 15 and card_row['due_day'] == 25
    assert any(t['scope'] == 'business' for t in backup['transactions'])
    assert backup['payments_and_debts'][0]['paid_amount'] == '500.00'
    assert backup['assets'][0]['storage_type'] == 'physical'

    # 4. Restore v3 JSON into a fresh user preserves ALL 5 new fields intact
    client.get('/logout')
    client.post('/register', data={'email': 'restore3@example.com', 'password': 'Password123!'}, follow_redirects=True)
    client.post('/login', data={'username': 'restore3@example.com', 'password': 'Password123!'}, follow_redirects=True)
    r_imp = client.post('/profile/import-json', data={
        'backup_file': (io.BytesIO(backup_bytes), 'arma_kasam_yedek.json'),
    }, content_type='multipart/form-data', follow_redirects=True)
    assert r_imp.status_code == 200
    with app.app_context():
        u2 = User.query.filter_by(email='restore3@example.com').first()
        r_card = Account.query.filter_by(user_id=u2.id, name='Bonus').first()
        assert r_card is not None and r_card.statement_day == 15 and r_card.due_day == 25 and r_card.type == 'CreditCard'
        r_bus = Transaction.query.filter_by(user_id=u2.id, scope='business').first()
        assert r_bus is not None
        r_pay = UpcomingPayment.query.filter_by(user_id=u2.id, title='Kısmi Borç').first()
        assert r_pay is not None and r_pay.paid_amount == Decimal('500.00') and r_pay.remaining_amount == Decimal('1000.00')
        r_asset = Asset.query.filter_by(user_id=u2.id, name='Çeyrek Altın').first()
        assert r_asset is not None and r_asset.storage_type == 'physical'

    # 5. sw.js cache version matches base.html CSS query version
    sw_text = client.get('/sw.js').get_data(as_text=True)
    assert 'arma-kasam-static-v9' in sw_text
    assert 'tailwind.css?v=20270101k' in sw_text

    # 6. Logged-in user visiting /indir or /demo sees "Ana Sayfama Git" (NOT signup/login buttons!)
    # AND smart "Ana Ekrana Ekle" modal is always available
    indir_in = client.get('/indir').get_data(as_text=True)
    assert 'Ana Sayfama Git' in indir_in
    assert 'Ücretsiz Hesap Oluştur' not in indir_in
    assert 'openInstallHelper' in indir_in
    assert 'install-helper-modal' in indir_in

    demo_in = client.get('/demo').get_data(as_text=True)
    assert 'Kendi Hesabıma Dön' in demo_in
    assert 'Ücretsiz Hesap Aç' not in demo_in
    assert 'Zaten Hesabım Var' not in demo_in

    # Logged-out visitor still sees signup/login on /indir
    fresh_c = app.test_client()
    indir_out = fresh_c.get('/indir').get_data(as_text=True)
    assert 'Ücretsiz Hesap Oluştur' in indir_out
    assert 'Giriş Yap' in indir_out

    # 6. Real-user UX polish: /transactions/add defaults to expense (Gider) with 1-tap category chips,
    # Turkish OCR categories, and /budgets/ + /accounts/<id> mobile cards
    add_tx_html = client.get('/transactions/add').get_data(as_text=True)
    assert 'name="type" value="expense"' in add_tx_html
    assert '📉 Gider' in add_tx_html
    assert 'txn-cat-chips-expense' in add_tx_html

    from routes.transactions import _infer_category as tx_infer_cat
    from routes.receipts import _infer_category as rc_infer_cat
    assert tx_infer_cat('Elektrik faturası 450 TL') == 'Faturalar'
    assert tx_infer_cat('Shell akaryakıt benzin') == 'Akaryakıt'
    assert rc_infer_cat('Eczane ilaç 120 TL') == 'Sağlık'

    assert 'md:hidden' in client.get('/budgets/').get_data(as_text=True) or 'İlk Bütçeyi Ekle' in client.get('/budgets/').get_data(as_text=True)
    assert 'ARMA Kasam Asistanı' in client.get('/assistant').get_data(as_text=True)


def test_credit_card_min_payment_bddk_cashflow_and_navbar_search_pill(client, app):
    """Real-world Turkish credit card test: 20.600 TL salary vs 33.000 TL debt on 100.000 TL limit card.
    Must apply BDDK 40% min payment (13.200 TL), show +7.400 TL cash after min payment (NO false cash crunch),
    support custom min_payment_rate override, and render sleek 'Ara' search pill instead of '⌘K'."""
    from datetime import date
    from decimal import Decimal
    from models import Account, Transaction
    from routes.reports import compute_cashflow_forecast
    from services.finance_insights import compute_card_min_payment, summarize_liquid_and_cards

    client.post('/register', data={'email': 'bddk_card@example.com', 'password': 'Password123!'}, follow_redirects=True)
    client.post('/login', data={'username': 'bddk_card@example.com', 'password': 'Password123!'}, follow_redirects=True)

    with app.app_context():
        u = User.query.filter_by(email='bddk_card@example.com').first()
        cash = Account(
            user_id=u.id, name='Nakit Cüzdan', type='Cash', is_default=True,
            initial_balance=Decimal('0.00'), current_balance=Decimal('20600.00'),
        )
        card = Account(
            user_id=u.id, name='Kredi Kartım', type='CreditCard',
            initial_balance=Decimal('0.00'), current_balance=Decimal('-33000.00'),
            credit_limit=Decimal('100000.00'),
        )
        db.session.add_all([cash, card])
        db.session.flush()
        today = date.today()
        db.session.add_all([
            Transaction(user_id=u.id, account_id=cash.id, type='income', amount=Decimal('20600.00'), category='Maaş', date=today),
            Transaction(user_id=u.id, account_id=card.id, type='expense', amount=Decimal('33000.00'), category='Borç', date=today),
        ])
        db.session.commit()
        uid = u.id
        card_id = card.id

        # 1. BDDK rule: >50.000 TL limit -> 40% min payment = 13.200 TL; cash after min payment = +7.400 TL
        mp = compute_card_min_payment(card)
        assert mp['rate'] == 40
        assert mp['is_custom_rate'] is False
        assert mp['min_payment'] == Decimal('13200.00')

        liq = summarize_liquid_and_cards([cash, card])
        assert liq['liquid_balance'] == Decimal('20600.00')
        assert liq['card_debt_total'] == Decimal('33000.00')
        assert liq['card_min_payment_total'] == Decimal('13200.00')
        assert liq['cash_after_min_payment'] == Decimal('7400.00')

        # 2. 30-day cashflow forecast uses liquid start balance + min payment (NOT full 33.000 TL debt!)
        fc = compute_cashflow_forecast(uid, days=30, today=today)
        assert fc['start_balance'] == Decimal('20600.00')
        assert fc['min_balance'] == Decimal('7400.00')
        assert fc['cash_crunch'] is False
        assert any('Asgari Ödeme (%40)' in e['title'] for e in fc['events'])

    # 3. /accounts/ shows liquid cash, min payment, and cash after min payment
    acc_html = client.get('/accounts/').get_data(as_text=True)
    assert 'Nakit &amp; Banka Varlığı' in acc_html
    assert 'Asgari Sonrası Kalan Nakit' in acc_html
    assert '13.200,00 ₺' in acc_html
    assert '7.400,00 ₺' in acc_html
    # Sleek search pill replaced cryptic '⌘K'
    assert 'id="quick-search-btn"' in acc_html
    assert '⌘K' not in acc_html

    # 4. Dashboard shows Nakit & Banka Bakiyesi, NO false cash crunch alert, smart insight
    dash_html = client.get('/').get_data(as_text=True)
    assert 'Nakit &amp; Banka Bakiyesi' in dash_html
    assert '20.600,00 ₺' in dash_html
    assert '13.200,00 ₺' in dash_html
    assert '7.400,00 ₺' in dash_html
    assert '30 Günlük Nakit Sıkışıklığı Uyarısı' not in dash_html

    # 5. Account detail page offers 1-tap "Asgari Öde" button
    detail_html = client.get(f'/accounts/{card_id}').get_data(as_text=True)
    assert 'Asgari Öde (13.200,00 ₺)' in detail_html

    # 6. Assistant "Bakiyem ne kadar?" explains liquid cash vs card min payment clearly
    ast_resp = client.post('/api/assistant/parse', json={'text': 'Bakiyem ne kadar?'})
    assert ast_resp.status_code == 200
    ast_data = ast_resp.get_json()
    assert 'Nakit & Banka bakiyen: 20.600,00 ₺' in ast_data['reply']
    assert '13.200,00 ₺' in ast_data['reply']
    assert '7.400,00 ₺' in ast_data['reply']

    # 7. User can customize min_payment_rate (e.g. 25%) via /accounts/edit/<id>
    r_edit = client.post(
        f'/accounts/edit/{card_id}',
        data={
            'name': 'Kredi Kartım',
            'type': 'CreditCard',
            'credit_limit': '100000',
            'min_payment_rate': '25',
        },
        follow_redirects=True,
    )
    assert r_edit.status_code == 200
    acc_html2 = r_edit.get_data(as_text=True)
    assert '8.250,00 ₺' in acc_html2   # 33.000 * 25% = 8.250 TL
    assert '12.350,00 ₺' in acc_html2  # 20.600 - 8.250 = 12.350 TL

