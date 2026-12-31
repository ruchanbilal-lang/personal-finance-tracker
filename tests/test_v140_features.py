"""Tests for v1.4.0 anti-churn & Turkish finance features."""
from datetime import date, timedelta
from decimal import Decimal

from models import Account, Asset, Transaction, UpcomingPayment, db
from services.finance_insights import (
    build_whatsapp_debt_url,
    compute_cards_and_installment_load,
    compute_daily_safe_spend,
)
from services.market_rates import compute_gold_rates_try, resolve_asset_rate


def test_email_only_fast_registration_web_and_api(app):
    c = app.test_client()

    # 1) Mobile API email-only signup (no username supplied)
    r = c.post('/api/auth/register', json={
        'email': 'mehmet.yilmaz@example.com',
        'password': 'password123',
    })
    assert r.status_code == 201
    body = r.get_json()
    assert body['token'].startswith('fpu_')
    assert body['user']['email'] == 'mehmet.yilmaz@example.com'
    assert body['user']['username'] == 'mehmet.yilmaz'

    # 2) Explicit invalid Turkish username is STILL cleanly rejected
    r_bad = c.post('/api/auth/register', json={
        'username': 'Hakkı',
        'email': 'hakki@example.com',
        'password': 'password123',
    })
    assert r_bad.status_code == 400

    # 3) Web form email-only signup with auto_login=1 logs in and creates default wallet
    c2 = app.test_client()
    rw = c2.post('/register', data={
        'email': 'ayse.kaya@example.com',
        'password': 'password123',
        'auto_login': '1',
    }, follow_redirects=False)
    assert rw.status_code == 302
    assert rw.headers['Location'].endswith('/')
    # Dashboard loads immediately with HTTP 200
    dash = c2.get('/')
    assert dash.status_code == 200


def test_public_demo_page_and_stateless_assistant(app):
    c = app.test_client()
    r = c.get('/demo')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'Canlı Demo' in html
    assert 'Sesli &amp; Yazılı Asistan' in html

    # Public stateless demo assistant parses Turkish expense & query without DB rows
    p = c.post('/api/demo/assistant', json={'text': 'Bugün çekim işinden 10000 bin kazandım'})
    assert p.status_code == 200
    d = p.get_json()
    assert d['ok'] is True
    assert d['demo'] is True
    assert d['items'][0]['amount'] == 10000.0
    assert d['items'][0]['scope'] == 'business'

    q = c.post('/api/demo/assistant', json={'text': 'Bakiyem ne kadar?'})
    assert q.status_code == 200
    assert q.get_json()['mode'] == 'query'
    with app.app_context():
        assert Transaction.query.count() == 0


def test_daily_safe_spend_and_card_6month_installment_load(client, user, app):
    # Create liquid bank + credit card with statement/due days
    r1 = client.post('/api/accounts', json={
        'name': 'Ziraat Maaş', 'type': 'bank', 'initial_balance': 10000,
    })
    assert r1.status_code == 201
    bank_id = r1.get_json()['id']

    r2 = client.post('/api/accounts', json={
        'name': 'Garanti Bonus', 'type': 'credit_card',
        'initial_balance': -3000, 'credit_limit': 30000,
        'statement_day': 15, 'due_day': 25,
    })
    assert r2.status_code == 201
    card_id = r2.get_json()['id']

    # Create 4-month installment plan on credit card
    ri = client.post('/api/installments', json={
        'account_id': card_id, 'total_amount': 4000, 'installments': 4,
        'category': 'Alışveriş', 'description': 'Telefon',
        'start_date': date.today().isoformat(),
    })
    assert ri.status_code == 201

    # Check /api/cards/summary returns card billing days + 6-month installment load
    cs = client.get('/api/cards/summary')
    assert cs.status_code == 200
    csd = cs.get_json()
    assert len(csd['cards']) == 1
    assert csd['cards'][0]['statement_day'] == 15
    assert csd['cards'][0]['due_day'] == 25
    assert len(csd['schedule']) == 6
    assert csd['six_month_installments'] == 3000.0  # remaining 3 future installments

    # Check /api/dashboard embeds daily_safe_spend and cards_summary
    dash = client.get('/api/dashboard')
    assert dash.status_code == 200
    dd = dash.get_json()
    assert dd['daily_safe_spend']['days_left'] >= 1
    assert dd['daily_safe_spend']['daily_allowance'] > 0
    assert dd['cards_summary']['six_month_installments'] == 3000.0
    assert bank_id > 0


def test_partial_debt_payment_and_whatsapp_url(client, user, app):
    r_acc = client.post('/api/accounts', json={
        'name': 'Nakit', 'type': 'cash', 'initial_balance': 1000,
    })
    acc_id = r_acc.get_json()['id']

    # Create receivable of 5000 TL from Ahmet
    rp = client.post('/api/payments', json={
        'title': 'Düğün Çekimi', 'amount': 5000,
        'due_date': (date.today() + timedelta(days=5)).isoformat(),
        'category': 'Alacak', 'direction': 'receivable', 'counterparty': 'Ahmet',
    })
    assert rp.status_code == 201
    pid = rp.get_json()['id']

    # Partial collection: 2000 TL -> remaining 3000 TL, still pending
    r_part = client.post(f'/api/payments/{pid}/partial-pay', json={
        'amount': 2000, 'account_id': acc_id,
    })
    assert r_part.status_code == 200
    pd = r_part.get_json()
    assert pd['status'] == 'pending'
    assert pd['paid_amount'] == 2000.0
    assert pd['remaining_amount'] == 3000.0

    # Balance should now be 1000 + 2000 = 3000
    accs = {a['id']: a for a in client.get('/api/accounts').get_json()}
    assert accs[acc_id]['current_balance'] == 3000.0

    # WhatsApp summary URL mentions remaining 3.000,00
    with app.app_context():
        p_obj = db.session.get(UpcomingPayment, pid)
        wa = build_whatsapp_debt_url(p_obj)
        assert wa.startswith('https://wa.me/?text=')
        assert '3.000%2C00' in wa

    # Final full pay should charge ONLY remaining 3000 TL (NOT 5000 TL!)
    r_full = client.post(f'/api/payments/{pid}/pay', json={'account_id': acc_id})
    assert r_full.status_code == 200
    accs = {a['id']: a for a in client.get('/api/accounts').get_json()}
    assert accs[acc_id]['current_balance'] == 6000.0


def test_business_scope_and_full_gold_set_with_storage_type(client, user):
    r_acc = client.post('/api/accounts', json={
        'name': 'Ana Hesap', 'type': 'bank', 'initial_balance': 5000,
    })
    acc_id = r_acc.get_json()['id']

    # Personal vs Business transactions + scope filter
    client.post('/api/transactions', json={
        'account_id': acc_id, 'type': 'expense', 'amount': 200,
        'category': 'Market', 'scope': 'personal',
    })
    client.post('/api/transactions', json={
        'account_id': acc_id, 'type': 'income', 'amount': 8000,
        'category': 'Ek Gelir', 'scope': 'business', 'description': 'Video çekimi',
    })

    biz = client.get('/api/transactions?scope=business').get_json()
    assert len(biz) == 1
    assert biz[0]['scope'] == 'business'
    assert biz[0]['amount'] == 8000.0

    pers = client.get('/api/transactions?scope=personal').get_json()
    assert len(pers) == 1
    assert pers[0]['scope'] == 'personal'

    # Full Turkish gold rates (including 22 Ayar Bilezik, Yarım, Tam, Ata, Cumhuriyet, Reşat)
    rates = compute_gold_rates_try(Decimal('2650.00'), Decimal('51.70'))
    for sym in ('GAU', 'BILEZIK22', 'CEYREK', 'YARIM', 'TAM', 'ATA', 'CUMHURIYET', 'RESAT'):
        assert sym in rates and rates[sym] > 0
    assert rates['BILEZIK22'] < rates['GAU'] < rates['CEYREK'] < rates['YARIM'] < rates['TAM'] < rates['ATA']

    # Physical storage asset
    ra = client.post('/api/assets', json={
        'name': '22 Ayar Bilezik', 'asset_type': 'gold', 'symbol': 'BILEZIK22',
        'quantity': 15, 'unit_cost': 3800, 'current_price': float(rates['BILEZIK22']),
        'storage_type': 'physical',
    })
    assert ra.status_code == 201
    assets = client.get('/api/assets').get_json()
    assert assets[0]['storage_type'] == 'physical'
    assert resolve_asset_rate(type('A', (), {'symbol': 'BILEZIK22', 'name': '22 Ayar Bilezik'})(), rates) == rates['BILEZIK22']
