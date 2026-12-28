"""Tests for Phase 25: Account statement running balance column + /api/recurring & /api/categories REST parity."""
from datetime import date, timedelta
from decimal import Decimal
from models import Account, Transaction, User, db


def _login(client, username='p25user', password='Password123'):
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, email=f'{username}@example.com')
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return user


def test_account_statement_running_balance_and_api_parity(app, client):
    with app.app_context():
        u = _login(client, 'p25_owner')
        acc = Account(user_id=u.id, name='Vadesiz', type='Bank', is_default=True,
                      initial_balance=Decimal('1000.00'), current_balance=Decimal('1300.00'))
        db.session.add(acc)
        db.session.flush()
        today = date.today()
        # Day 1: +500 -> balance 1500; Day 2: -200 -> balance 1300
        db.session.add_all([
            Transaction(user_id=u.id, account_id=acc.id, type='income', amount=Decimal('500.00'),
                        category='Maaş', description='Giriş', date=today - timedelta(days=1)),
            Transaction(user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('200.00'),
                        category='Market', description='Çıkış', date=today),
        ])
        db.session.commit()
        acc_id = acc.id

    r_det = client.get(f'/accounts/{acc_id}')
    assert r_det.status_code == 200
    html = r_det.get_data(as_text=True)
    assert '1.300,00 ₺' in html
    assert '1.500,00 ₺' in html

    # /api/categories returns grouped summary
    r_cat = client.get('/api/categories')
    assert r_cat.status_code == 200
    cats = {row['category']: row for row in r_cat.get_json()}
    assert cats['Maaş']['total_amount'] == 500.0
    assert cats['Market']['total_amount'] == 200.0

    # /api/recurring POST -> GET -> DELETE
    r_post = client.post('/api/recurring', json={
        'account_id': acc_id, 'name': 'Bulut', 'type': 'expense',
        'amount': 120.5, 'category': 'Abonelik', 'next_run_date': today.isoformat(),
    })
    assert r_post.status_code == 201
    rid = r_post.get_json()['id']

    r_get = client.get('/api/recurring')
    assert r_get.status_code == 200
    assert any(item['id'] == rid and item['name'] == 'Bulut' for item in r_get.get_json())

    r_del = client.delete(f'/api/recurring/{rid}')
    assert r_del.status_code == 200
