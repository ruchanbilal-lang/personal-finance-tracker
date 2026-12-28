"""Tests for Phase 28: Portfolio & Non-Cash Assets (/assets, /api/assets, JSON backup, Dashboard net wealth)."""
import io
import json
from decimal import Decimal
from models import Account, Asset, User, db


def _login(client, username, password='Password123'):
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, email=f'{username}@example.com')
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return user


def test_assets_full_lifecycle_dashboard_and_json_backup(app, client):
    with app.app_context():
        u = _login(client, 'p28_owner')
        uid = u.id
        acc = Account(user_id=uid, name='Vadesiz', type='Bank', is_default=True,
                      initial_balance=Decimal('10000.00'), current_balance=Decimal('10000.00'))
        db.session.add(acc)
        db.session.commit()

    # 1. Add Gold asset via web form: 10.5g @ cost 2800 -> current 3200 (+4200 P/L, value 33600)
    r_add = client.post('/assets/add', data={
        'name': 'Gram Altın', 'asset_type': 'gold', 'symbol': 'GAU',
        'quantity': '10.5', 'unit_cost': '2800.00', 'current_price': '3200.00',
        'notes': 'Ziraat Altın',
    }, follow_redirects=True)
    assert r_add.status_code == 200
    html = r_add.get_data(as_text=True)
    assert 'Gram Altın' in html
    assert '33.600,00 ₺' in html
    assert '43.600,00 ₺' in html  # Combined net worth: 10,000 + 33,600

    with app.app_context():
        asset = Asset.query.filter_by(user_id=uid, name='Gram Altın').first()
        assert asset is not None
        assert asset.total_cost == Decimal('29400.00')
        assert asset.current_value == Decimal('33600.00')
        assert asset.profit_loss == Decimal('4200.00')
        aid = asset.id

    # 2. Inline 1-click price update to 3400.00 -> value 35,700.00
    r_price = client.post(f'/assets/price/{aid}', data={'current_price': '3400.00'}, follow_redirects=True)
    assert r_price.status_code == 200
    assert '35.700,00 ₺' in r_price.get_data(as_text=True)

    # 3. Dashboard shows combined net wealth badge (10,000 + 35,700 = 45,700)
    r_dash = client.get('/')
    assert r_dash.status_code == 200
    assert '45.700,00 ₺' in r_dash.get_data(as_text=True)

    # 4. JSON backup includes assets and round-trips cleanly
    r_exp = client.get('/profile/export-json')
    assert r_exp.status_code == 200
    backup = json.loads(r_exp.get_data(as_text=True))
    assert len(backup['assets']) == 1
    assert backup['assets'][0]['symbol'] == 'GAU'

    # 5. REST API POST -> GET -> PUT -> DELETE
    r_api_post = client.post('/api/assets', json={
        'name': 'Amerikan Doları', 'asset_type': 'fx', 'symbol': 'USD',
        'quantity': 500, 'unit_cost': 34.0, 'current_price': 36.0,
    })
    assert r_api_post.status_code == 201
    usd_id = r_api_post.get_json()['id']

    r_api_put = client.put(f'/api/assets/{usd_id}', json={'current_price': 37.0})
    assert r_api_put.status_code == 200
    assert r_api_put.get_json()['current_value'] == 18500.0

    r_api_get = client.get('/api/assets')
    assert r_api_get.status_code == 200
    assert len(r_api_get.get_json()) == 2

    # 6. Restore backup into a second user (fresh session) and verify cross-tenant isolation
    other_client = app.test_client()
    with app.app_context():
        _login(other_client, 'p28_other')
    # Cross-tenant attempts against owner's asset must fail
    other_client.post(f'/assets/price/{aid}', data={'current_price': '1.00'})
    other_client.post(f'/assets/delete/{aid}')
    assert other_client.put(f'/api/assets/{aid}', json={'current_price': 1}).status_code == 404
    assert other_client.delete(f'/api/assets/{aid}').status_code == 404
    with app.app_context():
        still = db.session.get(Asset, aid)
        assert still is not None and still.current_price == Decimal('3400.00')

    # Import JSON backup into p28_other
    r_imp = other_client.post('/profile/import-json', data={
        'backup_file': (io.BytesIO(json.dumps(backup).encode('utf-8')), 'backup.json')
    }, content_type='multipart/form-data', follow_redirects=True)
    assert r_imp.status_code == 200
    assert '1 varlık' in r_imp.get_data(as_text=True)
