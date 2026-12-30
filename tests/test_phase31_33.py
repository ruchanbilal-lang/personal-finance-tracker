"""Tests for Phases 31-33: Live TCMB FX & Gold rate sync, Turkish Loan Amortization/KKDF+BSMV UI,
and Profile Data Health & Reconcile-All."""
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from models import Account, Asset, Transaction, User, db
from services.market_rates import (
    clear_rates_cache,
    compute_gold_rates_try,
    parse_tcmb_xml,
    resolve_asset_rate,
)

SAMPLE_TCMB_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Tarih_Date Tarih="30.12.2026">
  <Currency CurrencyCode="USD">
    <Unit>1</Unit>
    <ForexBuying>35.4000</ForexBuying>
    <ForexSelling>35.6000</ForexSelling>
  </Currency>
  <Currency CurrencyCode="EUR">
    <Unit>1</Unit>
    <ForexBuying>38.1000</ForexBuying>
    <ForexSelling>38.4500</ForexSelling>
  </Currency>
  <Currency CurrencyCode="JPY">
    <Unit>100</Unit>
    <ForexSelling>24.0000</ForexSelling>
  </Currency>
</Tarih_Date>
"""


def _login(app, client, username, password='Password123'):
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


def test_tcmb_xml_gold_conversion_and_asset_matching():
    rates = parse_tcmb_xml(SAMPLE_TCMB_XML)
    assert rates['USD'] == Decimal('35.60')
    assert rates['EUR'] == Decimal('38.45')
    assert rates['JPY'] == Decimal('0.24')  # 24 / 100 unit normalized

    gold = compute_gold_rates_try(Decimal('2650.00'), Decimal('35.60'))
    # (2650 * 35.60) / 31.1034768 = 3033.10
    assert gold['GAU'] == Decimal('3033.10')
    assert gold['CEYREK'] > gold['GAU']

    all_rates = {**rates, **gold}
    a_gold = Asset(name='Gram Altın', asset_type='gold', symbol='GAU', quantity=Decimal('1'))
    a_ceyrek = Asset(name='Çeyrek Altın', asset_type='gold', symbol=None, quantity=Decimal('1'))
    a_usd = Asset(name='Dolar Hesabı', asset_type='fx', symbol=None, quantity=Decimal('1'))
    a_fund = Asset(name='Teknoloji Fonu', asset_type='fund', symbol='TTE', quantity=Decimal('1'))

    assert resolve_asset_rate(a_gold, all_rates) == Decimal('3033.10')
    assert resolve_asset_rate(a_ceyrek, all_rates) == gold['CEYREK']
    assert resolve_asset_rate(a_usd, all_rates) == Decimal('35.60')
    assert resolve_asset_rate(a_fund, all_rates) is None


def test_assets_sync_rates_endpoint_and_api_rates(app, client):
    uid = _login(app, client, 'p31_rates')
    with app.app_context():
        db.session.add_all([
            Asset(user_id=uid, name='Gram Altın', asset_type='gold', symbol='GAU',
                  quantity=Decimal('10'), unit_cost=Decimal('2500.00'), current_price=Decimal('2800.00')),
            Asset(user_id=uid, name='Amerikan Doları', asset_type='fx', symbol='USD',
                  quantity=Decimal('100'), unit_cost=Decimal('32.00'), current_price=Decimal('34.00')),
            Asset(user_id=uid, name='Özel Fon', asset_type='fund', symbol='TTE',
                  quantity=Decimal('50'), unit_cost=Decimal('40.00'), current_price=Decimal('45.00')),
        ])
        db.session.commit()

    mock_payload = {
        'ok': True,
        'rates': {'USD': Decimal('36.25'), 'GAU': Decimal('3150.00')},
        'source': 'TCMB + Spot Altın',
        'fetched_at': '2026-12-30 20:00 UTC',
        'error': None,
    }
    clear_rates_cache()
    with patch('services.market_rates.fetch_live_rates', return_value=mock_payload):
        r_sync = client.post('/assets/sync-rates', follow_redirects=True)
        assert r_sync.status_code == 200
        assert '2 varlık güncellendi' in r_sync.get_data(as_text=True)

        r_api = client.get('/api/rates')
        assert r_api.status_code == 200
        j = r_api.get_json()
        assert j['ok'] is True
        assert j['rates']['USD'] == 36.25

    with app.app_context():
        by_sym = {a.symbol: a.current_price for a in Asset.query.filter_by(user_id=uid).all()}
        assert by_sym['GAU'] == Decimal('3150.00')
        assert by_sym['USD'] == Decimal('36.25')
        assert by_sym['TTE'] == Decimal('45.00')  # untouched custom fund

    # Graceful offline error handling
    with patch('services.market_rates.fetch_live_rates', return_value={
        'ok': False, 'rates': {}, 'source': '', 'fetched_at': '', 'error': 'Bağlantı yok',
    }):
        r_off = client.post('/assets/sync-rates', follow_redirects=True)
        assert r_off.status_code == 200
        assert 'Bağlantı yok' in r_off.get_data(as_text=True)
        assert client.get('/api/rates').status_code == 503


def test_tools_turkish_loan_amortization_and_kkdf_bsmv_ui(app, client):
    _login(app, client, 'p32_tools')
    r = client.get('/tools/')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'KKDF+BSMV' in html
    assert 'ln-extra' in html
    assert 'ln-schedule-tbody' in html


def test_profile_data_health_and_reconcile_all_with_tenant_isolation(app, client):
    uid_a = _login(app, client, 'p33_owner')
    with app.app_context():
        # Initial 1000 + income 500 - expense 200 = 1300, but recorded drifted to 999.00
        acc_a = Account(user_id=uid_a, name='Sapmış Banka', type='Bank', is_default=True,
                        initial_balance=Decimal('1000.00'), current_balance=Decimal('999.00'))
        db.session.add(acc_a)
        db.session.flush()
        db.session.add_all([
            Transaction(user_id=uid_a, account_id=acc_a.id, type='income', amount=Decimal('500.00'),
                        category='Maaş', description='Giriş', date=date.today()),
            Transaction(user_id=uid_a, account_id=acc_a.id, type='expense', amount=Decimal('200.00'),
                        category='Bills', description='Eski İngilizce kategori', date=date.today()),
        ])
        db.session.commit()
        acc_a_id = acc_a.id

    # Profile detects drift + English category
    r_prof = client.get('/profile/')
    assert r_prof.status_code == 200
    html = r_prof.get_data(as_text=True)
    assert 'Sapmış Banka' in html
    assert '1.300,00 ₺' in html
    assert 'Kategorileri Türkçeleştir' in html

    # Another user calling reconcile-all MUST NOT touch User A's account
    other_client = app.test_client()
    _login(app, other_client, 'p33_other')
    other_client.post('/profile/reconcile-all')
    with app.app_context():
        assert db.session.get(Account, acc_a_id).current_balance == Decimal('999.00')

    # Owner reconciles all -> exact balance restored
    r_fix = client.post('/profile/reconcile-all', follow_redirects=True)
    assert r_fix.status_code == 200
    assert 'kuruşu kuruşuna uyumlu' in r_fix.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Account, acc_a_id).current_balance == Decimal('1300.00')
