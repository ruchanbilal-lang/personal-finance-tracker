"""Phase 34: Comprehensive tests for Mobile REST API v2 endpoints & Bearer auth."""
import base64
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from models import Account, Asset, Budget, SmsInbox, Transaction, UpcomingPayment, User, db


def _auth_header(token: str) -> dict:
    return {'Authorization': f'Bearer {token}'}


def test_mobile_register_me_logout_flow_with_csrf_enabled(app):
    """Stateless mobile /api/auth/register works even when WTF_CSRF_ENABLED=True,
    issues a working Bearer token, creates default Nakit account, and /logout revokes it."""
    app.config['WTF_CSRF_ENABLED'] = True
    c = app.test_client()

    # Register
    res = c.post('/api/auth/register', json={
        'username': 'mobil_ali',
        'email': 'ali@example.com',
        'password': 'password123',
        'device_name': 'Samsung S24',
    })
    assert res.status_code == 201, res.get_json()
    body = res.get_json()
    token = body['token']
    assert token.startswith('fpu_')
    assert body['user']['username'] == 'mobil_ali'

    # Duplicate username blocked
    dup = c.post('/api/auth/register', json={
        'username': 'mobil_ali',
        'email': 'ali2@example.com',
        'password': 'password123',
    })
    assert dup.status_code == 409

    # /api/auth/me works with Bearer token
    me = c.get('/api/auth/me', headers=_auth_header(token))
    assert me.status_code == 200
    assert me.get_json()['user']['email'] == 'ali@example.com'

    # Default account was created automatically
    accs = c.get('/api/accounts', headers=_auth_header(token))
    assert accs.status_code == 200
    acc_list = accs.get_json()
    assert len(acc_list) == 1
    assert acc_list[0]['is_default'] is True

    # Logout revokes the token immediately
    lo = c.post('/api/auth/logout', headers=_auth_header(token))
    assert lo.status_code == 200
    assert lo.get_json()['revoked'] is True

    # Revoked token is rejected
    after = c.get('/api/auth/me', headers=_auth_header(token))
    assert after.status_code == 401


def test_mobile_dashboard_transfer_reconcile_payments_budgets(app):
    """Verify /api/dashboard, /api/transfer, /api/accounts/<id>/reconcile,
    /api/payments CRUD+pay+recurring clone, and /api/budgets CRUD+spent."""
    app.config['WTF_CSRF_ENABLED'] = True
    c = app.test_client()

    reg = c.post('/api/auth/register', json={
        'username': 'bilal_m',
        'email': 'bilal_m@example.com',
        'password': 'secret123',
    })
    token = reg.get_json()['token']
    h = _auth_header(token)

    # Create second account (Banka)
    r_bank = c.post('/api/accounts', headers=h, json={
        'name': 'Garanti Vadesiz',
        'type': 'bank',
        'initial_balance': 10000,
    })
    assert r_bank.status_code == 201
    bank_id = r_bank.get_json()['id']

    accs = c.get('/api/accounts', headers=h).get_json()
    cash_id = [a['id'] for a in accs if a['is_default']][0]

    # Transfer 2500 TL from Banka -> Nakit
    tr = c.post('/api/transfer', headers=h, json={
        'from_account_id': bank_id,
        'to_account_id': cash_id,
        'amount': 2500,
        'description': 'ATM çekim',
    })
    assert tr.status_code == 201

    # Add expense 450 TL on Banka
    tx = c.post('/api/transactions', headers=h, json={
        'account_id': bank_id,
        'type': 'expense',
        'amount': 450,
        'category': 'Market',
        'description': 'Migros',
    })
    assert tx.status_code == 201

    # Verify paginated transactions with account_name
    tx_list = c.get('/api/transactions?limit=2&offset=0', headers=h).get_json()
    assert len(tx_list) == 2
    assert tx_list[0]['account_name'] != ''

    # Reconcile account balance
    with app.app_context():
        bank_acc = db.session.get(Account, bank_id)
        bank_acc.current_balance = Decimal('999.00')  # simulate drift
        db.session.commit()
    rec = c.post(f'/api/accounts/{bank_id}/reconcile', headers=h)
    assert rec.status_code == 200
    assert rec.get_json()['current_balance'] == 7050.0  # 10000 - 2500 - 450

    # Create budget & check spent calculation
    b_res = c.post('/api/budgets', headers=h, json={
        'category': 'Market',
        'limit_amount': 2000,
    })
    assert b_res.status_code == 201
    b_id = b_res.get_json()['id']

    budgets = c.get('/api/budgets', headers=h).get_json()
    assert len(budgets) == 1
    assert budgets[0]['spent'] == 450.0
    assert budgets[0]['remaining'] == 1550.0
    assert budgets[0]['percent'] == 22.5

    # Create recurring upcoming payment & mark paid
    p_res = c.post('/api/payments', headers=h, json={
        'title': 'İnternet Faturası',
        'amount': 500,
        'due_date': (date.today() + timedelta(days=3)).isoformat(),
        'category': 'Faturalar',
        'is_recurring': True,
    })
    assert p_res.status_code == 201
    p_id = p_res.get_json()['id']

    pay_res = c.post(f'/api/payments/{p_id}/pay', headers=h, json={'account_id': bank_id})
    assert pay_res.status_code == 200
    pay_data = pay_res.get_json()
    assert pay_data['transaction_id'] is not None
    assert pay_data['next_payment_id'] is not None

    # Create asset & check unified /api/dashboard
    c.post('/api/assets', headers=h, json={
        'name': 'Gram Altın',
        'asset_type': 'gold',
        'symbol': 'GAU',
        'quantity': 5,
        'unit_cost': 3000,
        'current_price': 3500,
    })

    dash = c.get('/api/dashboard', headers=h)
    assert dash.status_code == 200
    d = dash.get_json()
    # Bank: 7050 - 500 = 6550; Cash: 2500 -> total_balance = 9050; assets = 17500 -> net = 26550
    assert d['total_balance'] == 9050.0
    assert d['total_assets'] == 17500.0
    assert d['combined_net_worth'] == 26550.0
    assert d['month_expense'] == 950.0  # 450 Market + 500 Internet (Transfer excluded!)
    assert d['pending_payments_count'] == 1  # the auto-cloned recurring payment
    assert len(d['accounts']) == 2
    assert len(d['budgets']) == 1

    # Delete budget & next payment cleanly
    assert c.delete(f'/api/budgets/{b_id}', headers=h).status_code == 200
    assert c.delete(f"/api/payments/{pay_data['next_payment_id']}", headers=h).status_code == 200


def test_mobile_sms_inbox_and_statement_preview_commit_and_sync_rates(app):
    """Verify /api/sms-inbox list+dismiss, /api/statements/preview+commit,
    /api/assets/sync-rates, and cross-user IDOR protection."""
    app.config['WTF_CSRF_ENABLED'] = True
    c = app.test_client()

    u1 = c.post('/api/auth/register', json={
        'username': 'user_one',
        'email': 'u1@example.com',
        'password': 'password123',
    }).get_json()
    u2 = c.post('/api/auth/register', json={
        'username': 'user_two',
        'email': 'u2@example.com',
        'password': 'password123',
    }).get_json()
    h1 = _auth_header(u1['token'])
    h2 = _auth_header(u2['token'])

    acc1_id = c.get('/api/accounts', headers=h1).get_json()[0]['id']

    # Push a notification with auto_commit=False into SmsInbox
    wh = c.post('/api/sms-webhook', headers=h1, json={
        'message': 'Garanti BBVA: 325,50 TL MIGROS harcamanız onaylandı.',
        'source': 'android_notif',
        'auto_commit': False,
    })
    assert wh.status_code == 202
    inbox_id = wh.get_json()['inbox_id']

    # List SMS inbox
    inbox_res = c.get('/api/sms-inbox', headers=h1)
    assert inbox_res.status_code == 200
    inbox_data = inbox_res.get_json()
    assert inbox_data['count'] == 1
    assert inbox_data['items'][0]['amount'] == 325.5
    assert inbox_data['items'][0]['bank'] is not None

    # User 2 cannot dismiss User 1's inbox item (IDOR)
    assert c.post(f'/api/sms-inbox/{inbox_id}/dismiss', headers=h2).status_code == 404

    # User 1 dismisses cleanly
    assert c.post(f'/api/sms-inbox/{inbox_id}/dismiss', headers=h1).status_code == 200
    assert c.get('/api/sms-inbox', headers=h1).get_json()['count'] == 0

    # Statement preview & commit via Bearer token
    csv_text = "Tarih;Açıklama;Tutar\n2026-12-10;BİM MARKET;-240,50\n2026-12-11;MAAŞ HAVALE;45000,00\n"
    b64 = base64.b64encode(csv_text.encode('utf-8')).decode('ascii')
    prev = c.post('/api/statements/preview', headers=h1, json={
        'filename': 'ekstre.csv',
        'content_base64': b64,
        'account_id': acc1_id,
    })
    assert prev.status_code == 200, prev.get_json()
    items = prev.get_json()['items']
    assert len(items) == 2

    # User 2 cannot commit to User 1's account
    assert c.post('/api/statements/commit', headers=h2, json={
        'account_id': acc1_id,
        'items': items,
    }).status_code == 403

    # User 1 commits cleanly
    cm = c.post('/api/statements/commit', headers=h1, json={
        'account_id': acc1_id,
        'items': items,
    })
    assert cm.status_code == 201
    assert cm.get_json()['imported'] == 2
    assert cm.get_json()['current_balance'] == 44759.5

    # Portfolio sync-rates endpoint (mocked live rates)
    c.post('/api/assets', headers=h1, json={
        'name': 'Dolar',
        'asset_type': 'fx',
        'symbol': 'USD',
        'quantity': 100,
        'unit_cost': 35,
        'current_price': 36,
    })
    fake_rates = {
        'ok': True,
        'source': 'TCMB Test',
        'fetched_at': '2026-12-31T02:00:00Z',
        'error': None,
        'rates': {'USD': Decimal('42.50'), 'GAU': Decimal('4100.00')},
    }
    with patch('services.market_rates.fetch_live_rates', return_value=fake_rates):
        sr = c.post('/api/assets/sync-rates', headers=h1, json={'force': True})
    assert sr.status_code == 200
    sr_data = sr.get_json()
    assert sr_data['updated_count'] == 1
    assert sr_data['updated_names'] == ['Dolar']
    assets_after = c.get('/api/assets', headers=h1).get_json()
    assert assets_after[0]['current_price'] == 42.5


def test_mobile_installments_penny_exact_and_dashboard_charts(app):
    """Phase 35: Credit card installment split (penny-exact Decimal) + dashboard
    category_breakdown & 6-month monthly_trend analytics."""
    app.config['WTF_CSRF_ENABLED'] = True
    c = app.test_client()

    u1 = c.post('/api/auth/register', json={
        'username': 'taksit_user',
        'email': 'taksit@example.com',
        'password': 'password123',
    }).get_json()
    h = _auth_header(u1['token'])

    card = c.post('/api/accounts', headers=h, json={
        'name': 'Bonus Kart',
        'type': 'credit_card',
        'initial_balance': 0,
        'credit_limit': 50000,
    }).get_json()
    card_id = card['id']

    # Split 1000.00 TL into 3 installments: 333.34 + 333.33 + 333.33 = 1000.00 exact!
    inst = c.post('/api/installments', headers=h, json={
        'account_id': card_id,
        'total_amount': 1000,
        'installments': 3,
        'category': 'Alışveriş',
        'description': 'Kulaklık',
        'start_date': date.today().isoformat(),
    })
    assert inst.status_code == 201, inst.get_json()
    body = inst.get_json()
    assert body['first_installment_amount'] == 333.34
    assert body['monthly_amount'] == 333.33
    assert len(body['upcoming_payment_ids']) == 2

    # Check account balance reflects 1st installment & upcoming payments have 2 future rows
    accs = c.get('/api/accounts', headers=h).get_json()
    card_row = [a for a in accs if a['id'] == card_id][0]
    assert card_row['current_balance'] == -333.34

    pays = c.get('/api/payments', headers=h).get_json()
    assert len(pays) == 2
    assert 'Taksit 2/3' in pays[0]['title']
    assert 'Taksit 3/3' in pays[1]['title']
    assert pays[0]['amount'] == 333.33

    # Add a Market expense and check dashboard chart analytics
    c.post('/api/transactions', headers=h, json={
        'account_id': card_id,
        'type': 'expense',
        'amount': 666.66,
        'category': 'Market',
        'description': 'Migros',
    })
    dash = c.get('/api/dashboard', headers=h).get_json()
    cats = dash['category_breakdown']
    assert len(cats) == 2
    assert cats[0]['category'] == 'Market'
    assert cats[0]['share'] == 66.7
    assert cats[1]['category'] == 'Alışveriş'
    assert cats[1]['share'] == 33.3

    trend = dash['monthly_trend']
    assert len(trend) == 6
    assert trend[-1]['expense'] == 1000.0


def test_app_version_manifest_public_and_env_override(app, monkeypatch):
    """Phase 36: Public /api/app-version endpoint for mobile self-update checks."""
    c = app.test_client()
    r = c.get('/api/app-version')
    assert r.status_code == 200
    body = r.get_json()
    assert body['platform'] == 'android'
    assert body['latest_version'] == '1.2.0'
    assert body['latest_build'] == 5
    assert body['apk_url'].startswith('https://')
    assert body['apk_url_armv7'].startswith('https://')
    assert body['releases_url'].startswith('https://')

    monkeypatch.setenv('FPU_MOBILE_VERSION', '1.2.5')
    monkeypatch.setenv('FPU_MOBILE_BUILD', '7')
    monkeypatch.setenv('FPU_MOBILE_FORCE_UPDATE', '1')
    r2 = c.get('/api/app-version')
    assert r2.status_code == 200
    b2 = r2.get_json()
    assert b2['latest_version'] == '1.2.5'
    assert b2['latest_build'] == 7
    assert b2['force_update'] is True


def test_public_play_store_privacy_and_account_deletion_pages(app):
    """Play Store mandatory public unauthenticated /privacy and /account-deletion pages."""
    c = app.test_client()

    r_priv = c.get('/privacy')
    assert r_priv.status_code == 200
    html_priv = r_priv.get_data(as_text=True)
    assert 'com.bilal.finanstakip.finans_mobile' in html_priv
    assert 'READ_SMS' in html_priv
    assert 'ruchanbilal@gmail.com' in html_priv
    assert '/account-deletion' in html_priv

    r_del = c.get('/account-deletion')
    assert r_del.status_code == 200
    html_del = r_del.get_data(as_text=True)
    assert 'com.bilal.finanstakip.finans_mobile' in html_del
    assert '/profile' in html_del
    assert 'ruchanbilal@gmail.com' in html_del

    r_del_tr = c.get('/hesap-silme')
    assert r_del_tr.status_code == 200


def test_self_hosted_tailwind_and_ios_assets_zero_external_cdn(app):
    """Web UI must serve self-hosted Tailwind CSS & Chart.js (reliable on iPhone Safari/WhatsApp)."""
    c = app.test_client()

    for path in ('/login', '/register'):
        r = c.get(path)
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert '/static/tailwind.css' in html
        assert '/static/chart.umd.min.js' in html
        assert '/static/apple-touch-icon.png' in html
        assert 'cdn.tailwindcss.com' not in html
        assert 'cdn.jsdelivr.net' not in html

    r_css = c.get('/static/tailwind.css')
    assert r_css.status_code == 200
    css = r_css.get_data(as_text=True)
    assert '.hidden{display:none}' in css
    assert '.bg-gray-900' in css

    assert c.get('/static/chart.umd.min.js').status_code == 200
    assert c.get('/static/apple-touch-icon.png').status_code == 200


def test_forgot_password_https_webhook_and_case_insensitive_email(app, user, monkeypatch):
    """Forgot-password sends HTML reset link via HTTPS mail webhook & matches case-insensitively."""
    sent = {}

    class _FakeResp:
        status_code = 200

        def json(self):
            return {'ok': True}

    def _fake_post(url, json=None, timeout=None, allow_redirects=None, headers=None):
        sent['url'] = url
        sent['json'] = json
        sent['timeout'] = timeout
        return _FakeResp()

    import requests
    monkeypatch.setattr(requests, 'post', _fake_post)
    monkeypatch.setenv('FPU_MAIL_WEBHOOK_URL', 'https://script.google.com/macros/s/test/exec')
    monkeypatch.setenv('FPU_MAIL_WEBHOOK_SECRET', 'test-secret-123')
    monkeypatch.setenv('FPU_PUBLIC_URL', 'https://personal-finance-tracker-gro3.onrender.com')

    c = app.test_client()
    # Submit uppercase variant (mimics iPhone auto-capitalization)
    r = c.post('/forgot-password', data={'email': user.email.upper()})
    assert r.status_code == 200
    assert sent.get('url') == 'https://script.google.com/macros/s/test/exec'
    payload = sent['json']
    assert payload['secret'] == 'test-secret-123'
    assert payload['to'] == user.email
    assert 'https://personal-finance-tracker-gro3.onrender.com/reset-password/' in payload['text']
    assert 'Şifremi Sıfırla' in payload['html']


def test_username_validation_rejects_turkish_and_spaces_and_allows_flexible_login(app):
    """Reject non-ASCII usernames like 'Hakkı' on web & mobile; allow case-insensitive username/email login."""
    c = app.test_client()

    for bad_name in ('Hakkı', 'ali veli', 'şükrü', 'ab', 'user@name'):
        r_web = c.post('/register', data={
            'username': bad_name,
            'email': 'bad@example.com',
            'password': 'password123',
            'confirm': 'password123',
        })
        assert r_web.status_code == 200
        assert 'Türkçe karakter' in r_web.get_data(as_text=True) or '3 ile 30 karakter' in r_web.get_data(as_text=True)

        r_api = c.post('/api/auth/register', json={
            'username': bad_name,
            'email': 'bad@example.com',
            'password': 'password123',
        })
        assert r_api.status_code == 400

    # Valid ASCII registration succeeds
    ok_reg = c.post('/api/auth/register', json={
        'username': 'hakki_34',
        'email': 'Hakki@Example.com',
        'password': 'password123',
    })
    assert ok_reg.status_code == 201

    # Case-variant duplicate username rejected
    dup_case = c.post('/api/auth/register', json={
        'username': 'HAKKI_34',
        'email': 'other_hakki@example.com',
        'password': 'password123',
    })
    assert dup_case.status_code == 409

    # Login works with uppercase username OR email (web & mobile API)
    tok_upper = c.post('/api/auth/token', json={'username': 'HAKKI_34', 'password': 'password123'})
    assert tok_upper.status_code == 201
    tok_email = c.post('/api/auth/token', json={'username': 'hakki@example.com', 'password': 'password123'})
    assert tok_email.status_code == 201

    web_email = c.post('/login', data={'username': 'hakki@example.com', 'password': 'password123'})
    assert web_email.status_code == 302


def test_api_auth_forgot_password_stateless_mobile(app, user, monkeypatch):
    """Mobile /api/auth/forgot-password works statelessly without CSRF and triggers mail webhook."""
    app.config['WTF_CSRF_ENABLED'] = True
    sent = {}

    class _FakeResp:
        status_code = 200

        def json(self):
            return {'ok': True}

    import requests
    monkeypatch.setattr(requests, 'post', lambda url, json=None, **kw: (sent.update({'url': url, 'json': json}) or _FakeResp()))
    monkeypatch.setenv('FPU_MAIL_WEBHOOK_URL', 'https://script.google.com/macros/s/mobile-test/exec')
    monkeypatch.setenv('FPU_MAIL_WEBHOOK_SECRET', 'mobile-sec')

    c = app.test_client()
    bad = c.post('/api/auth/forgot-password', json={'email': 'not-an-email'})
    assert bad.status_code == 400

    ok = c.post('/api/auth/forgot-password', json={'email': user.email.upper()})
    assert ok.status_code == 200
    body = ok.get_json()
    assert body['ok'] is True
    assert body['mail_configured'] is True
    assert sent['json']['to'] == user.email
    assert '/reset-password/' in sent['json']['text']


def test_sms_parser_ignores_credit_limit_and_bonus_amounts():
    """Real Turkish bank SMS with kalan limit and bonus must extract transaction amount, not limit."""
    from services.sms_parser import parse_bank_sms

    msg = (
        "Garanti BBVA: 4215 nolu kartınızdan 185,50 TL MIGROS harcaması yapılmıştır. "
        "4,50 TL bonus kazandınız. Kalan limitiniz: 48.200,00 TL."
    )
    parsed = parse_bank_sms(msg)
    assert parsed['amount'] == 185.50
    assert parsed['direction'] == 'expense'
    assert parsed['is_transaction'] is True

    msg2 = "İş Bankası: Hesabınızdan 1.250,00 TL FAST transferi yapılmıştır. Güncel bakiye: 92.400,00 TL"
    p2 = parse_bank_sms(msg2)
    assert p2['amount'] == 1250.0

    msg3 = "Akbank: 249,90 TL İade hesabınıza geçmiştir. Kullanılabilir limitiniz: 35.000,00 TL"
    p3 = parse_bank_sms(msg3)
    assert p3['amount'] == 249.90
    assert p3['direction'] == 'income'


def test_mobile_account_management_delete_password_email_export_and_root_assets(app):
    """Paket 1 & 2: mobile delete-account, password/email update, JSON export, recurring toggle, root icons."""
    c = app.test_client()

    # Root icons & robots return 200 (zero 404 noise)
    assert c.get('/favicon.ico').status_code == 200
    assert c.get('/apple-touch-icon.png').status_code == 200
    assert c.get('/robots.txt').status_code == 200

    # Register fresh user
    reg = c.post('/api/auth/register', json={
        'username': 'paket1_user',
        'email': 'paket1@example.com',
        'password': 'oldpassword',
    })
    assert reg.status_code == 201
    tok = reg.get_json()['token']
    headers = {'Authorization': f'Bearer {tok}'}

    # Email update normalizes lowercase
    r_em = c.put('/api/auth/email', headers=headers, json={'email': 'Paket1New@Example.com'})
    assert r_em.status_code == 200
    assert r_em.get_json()['user']['email'] == 'paket1new@example.com'

    # Password change rejects wrong current password, accepts valid
    assert c.post('/api/auth/password', headers=headers, json={
        'current_password': 'wrong', 'new_password': 'newpassword1',
    }).status_code == 400
    assert c.post('/api/auth/password', headers=headers, json={
        'current_password': 'oldpassword', 'new_password': 'newpassword1',
    }).status_code == 200

    # JSON backup export works and excludes secrets
    r_exp = c.get('/api/export/json', headers=headers)
    assert r_exp.status_code == 200
    exp_body = r_exp.get_json()
    assert exp_body['user']['username'] == 'paket1_user'
    assert 'password_hash' not in str(exp_body)

    # SmsInbox duplicate webhook within 10 min returns same inbox_id
    sms_payload = {'message': 'Garanti BBVA: 99,50 TL kahve harcaması. Kalan limitiniz: 15.000 TL', 'auto_commit': False}
    w1 = c.post('/api/sms-webhook', headers=headers, json=sms_payload)
    w2 = c.post('/api/sms-webhook', headers=headers, json=sms_payload)
    assert w1.status_code == 202 and w2.status_code == 202
    assert w1.get_json()['inbox_id'] == w2.get_json()['inbox_id']

    # Delete account rejects wrong password, permanently deletes with correct password
    assert c.post('/api/auth/delete-account', headers=headers, json={'password': 'wrong'}).status_code == 400
    r_del = c.post('/api/auth/delete-account', headers=headers, json={'password': 'newpassword1'})
    assert r_del.status_code == 200
    assert r_del.get_json()['deleted'] is True
    # Token is now permanently invalid
    assert c.get('/api/auth/me', headers=headers).status_code == 401


def test_public_unified_download_landing_page(app):
    """Unified /indir and /download page works publicly for Android, iPhone, and Desktop."""
    c = app.test_client()
    for path in ('/indir', '/download'):
        r = c.get(path)
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert 'v1.2.0' in html
        assert 'FinansTakip-Android-arm64.apk' in html
        assert 'FinansTakip-Android-armv7.apk' in html
        assert 'Ana Ekrana Ekle' in html
        assert '/static/tailwind.css' in html








