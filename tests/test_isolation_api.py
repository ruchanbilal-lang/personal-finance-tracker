"""Data isolation, CRUD, and API-layer tests."""
import json
from datetime import date
from models import db, Account, User
from tests.conftest import make_account, make_transaction


def test_two_users_cannot_see_each_others_data(client, app, user):
    """Strict multi-tenant isolation: user B must not read user A's accounts."""
    # User A (the `user` fixture) has an account.
    acc = make_account(app, user, name='My Bank', type='Bank')

    # Create user B directly in the DB (the shared client is already logged in
    # as A, so /register would 403). Then use a *fresh* client for B's session.
    with app.app_context():
        bob = User(username='bob', email='bob@x.com')
        bob.set_password('secret123')
        db.session.add(bob)
        db.session.commit()
        db.session.refresh(bob)

    # B's own session via a fresh test client (no A-session contamination).
    client_b = client.application.test_client()
    r2 = client_b.post('/login', data={'username': 'bob', 'password': 'secret123'})
    assert r2.status_code == 302, 'Bob login should redirect on success'

    # B lists accounts → must NOT see "My Bank".
    r3 = client_b.get('/accounts/')
    assert 'My Bank' not in r3.get_data(as_text=True)

    # B's API call to /api/accounts returns only B's own (zero) accounts.
    r4 = client_b.get('/api/accounts')
    assert r4.status_code == 200
    assert json.loads(r4.get_data()) == []


def test_transaction_crud_updates_balance(client, app, user):
    acc = make_account(app, user, name='Cash', balance=100.0)
    # Add expense
    r = client.post('/transactions/add', data={
        'account_id': acc.id, 'type': 'expense', 'amount': '40',
        'category': 'Market', 'description': 'groceries',
        'date': '2025-06-01',
    })
    assert r.status_code == 302
    with app.app_context():
        fresh_acc = db.session.get(Account, acc.id)
        assert fresh_acc.current_balance == 60.0

    # Delete it (POST only) → balance rolls back to 100
    with app.app_context():
        from models import Transaction
        txn = Transaction.query.filter_by(user_id=user.id).first()
        r_del = client.post(f'/transactions/delete/{txn.id}', follow_redirects=True)
        assert r_del.status_code == 200
        fresh_acc2 = db.session.get(Account, acc.id)
        assert fresh_acc2.current_balance == 100.0


def test_api_export_csv(client, app, user):
    acc = make_account(app, user, name='Bank', balance=500.0)
    make_transaction(app, user, acc, type='expense', amount=25.0,
                     category='Bills', date=date(2025, 6, 1))
    r = client.get('/api/export/csv')
    assert r.status_code == 200
    assert r.mimetype == 'text/csv'
    assert b'Bills' in r.data


def test_api_create_transaction(client, app, user):
    """Create a transaction via the JSON API.

    Use a *fresh* client and log in explicitly so the session is definitely
    populated for the API call (independent of any earlier test state).
    """
    acc = make_account(app, user, name='X', balance=0.0)
    fresh = client.application.test_client()
    r_login = fresh.post('/login', data={
        'username': user.username, 'password': 'secret123',
    })
    assert r_login.status_code == 302, 'login must succeed before API call'
    r = fresh.post('/api/transactions', json={
        'account_id': acc.id, 'type': 'income', 'amount': 100,
        'category': 'Salary',
    })
    assert r.status_code == 201, r.get_data(as_text=True)
    assert json.loads(r.get_data())['id'] > 0


def test_api_requires_login(client, app, user):
    # A brand-new client has no session cookie at all.
    c2 = client.application.test_client()
    r = c2.get('/api/accounts')
    assert r.status_code == 401


def _api_client(client, user):
    """A fresh client logged in as `user` (for API tests)."""
    c = client.application.test_client()
    r = c.post('/login', data={'username': user.username, 'password': 'secret123'})
    assert r.status_code == 302
    return c


def test_api_update_account(client, app, user):
    c = _api_client(client, user)
    acc = make_account(app, user, name='Cash', balance=100.0)
    r = c.put(f'/api/accounts/{acc.id}', json={'name': 'Cash2', 'is_default': True})
    assert r.status_code == 200, r.get_data(as_text=True)
    body = json.loads(r.get_data())
    assert body['name'] == 'Cash2'
    assert body['is_default'] is True
    # Validation: empty name rejected
    r2 = c.put(f'/api/accounts/{acc.id}', json={'name': '   '})
    assert r2.status_code == 400
    # Cross-user access rejected
    with app.app_context():
        bob = User(username='eve', email='eve@x.com')
        bob.set_password('secret123')
        db.session.add(bob)
        db.session.commit()
        db.session.refresh(bob)
    c2 = client.application.test_client()
    assert c2.post('/login', data={'username': 'eve', 'password': 'secret123'}).status_code == 302
    r3 = c2.put(f'/api/accounts/{acc.id}', json={'name': 'Hacked'})
    assert r3.status_code == 404


def test_api_update_transaction_adjusts_balance(client, app, user):
    c = _api_client(client, user)
    acc = make_account(app, user, name='Bank', balance=0.0)
    r = c.post('/api/transactions', json={
        'account_id': acc.id, 'type': 'expense', 'amount': 50,
        'category': 'Market',
    })
    txn_id = json.loads(r.get_data())['id']
    with app.app_context():
        fresh = db.session.get(Account, acc.id)
        assert fresh.current_balance == -50.0
    # Change the amount on the same account → balance follows
    r2 = c.put(f'/api/transactions/{txn_id}', json={'amount': 30})
    assert r2.status_code == 200, r2.get_data(as_text=True)
    with app.app_context():
        fresh = db.session.get(Account, acc.id)
        assert fresh.current_balance == -30.0
    # Flip type expense→income on the same account → +30
    r3 = c.put(f'/api/transactions/{txn_id}', json={'type': 'income'})
    assert r3.status_code == 200
    with app.app_context():
        fresh = db.session.get(Account, acc.id)
        assert fresh.current_balance == 30.0


def test_api_update_transaction_move_account(client, app, user):
    c = _api_client(client, user)
    acc1 = make_account(app, user, name='One', balance=100.0)
    acc2 = make_account(app, user, name='Two', balance=0.0)
    r = c.post('/api/transactions', json={
        'account_id': acc1.id, 'type': 'expense', 'amount': 20,
        'category': 'Market',
    })
    txn_id = json.loads(r.get_data())['id']
    with app.app_context():
        assert db.session.get(Account, acc1.id).current_balance == 80.0
    r2 = c.put(f'/api/transactions/{txn_id}', json={'account_id': acc2.id})
    assert r2.status_code == 200, r2.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Account, acc1.id).current_balance == 100.0
        assert db.session.get(Account, acc2.id).current_balance == -20.0
    # Invalid target account
    r3 = c.put(f'/api/transactions/{txn_id}', json={'account_id': 999999})
    assert r3.status_code == 403


def test_api_update_budget_and_payment(client, app, user):
    c = _api_client(client, user)
    r = c.get('/api/budgets')
    assert r.status_code == 200
    # Create a payment via the form route, then update it via API
    from models import UpcomingPayment
    with app.app_context():
        p = UpcomingPayment(user_id=user.id, title='Rent', amount=100.0,
                            due_date=date.today(), category='Housing')
        db.session.add(p)
        db.session.commit()
        p_id = p.id
    r2 = c.put(f'/api/payments/{p_id}', json={'amount': 120.0, 'status': 'paid'})
    assert r2.status_code == 200, r2.get_data(as_text=True)
    body = json.loads(r2.get_data())
    assert body['amount'] == 120.0
    assert body['status'] == 'paid'
    # Invalid status rejected
    r3 = c.put(f'/api/payments/{p_id}', json={'status': 'bogus'})
    assert r3.status_code == 400


def test_api_update_budget_fields(client, app, user):
    c = _api_client(client, user)
    from models import Budget
    with app.app_context():
        b = Budget(user_id=user.id, category='Market', limit_amount=500.0,
                   month=date.today().replace(day=1))
        db.session.add(b)
        db.session.commit()
        b_id = b.id
    r = c.put(f'/api/budgets/{b_id}', json={'limit_amount': 750.0})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert json.loads(r.get_data())['limit_amount'] == 750.0
    r2 = c.put(f'/api/budgets/{b_id}', json={'limit_amount': -5})
    assert r2.status_code == 400
