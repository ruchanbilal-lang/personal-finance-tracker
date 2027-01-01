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
