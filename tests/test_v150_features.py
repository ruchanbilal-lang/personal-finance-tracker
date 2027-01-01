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
