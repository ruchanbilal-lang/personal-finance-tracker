"""Comprehensive OWASP / AuthZ / Multi-Tenant Isolation Security Matrix tests
+ Phase 12 Financial Calculators and Account Deletion tests."""
from datetime import date
from decimal import Decimal

import pytest

from models import (
    Account, Budget, RecurringTransaction, SavingsGoal,
    Transaction, UpcomingPayment, User, db,
)
from tests.conftest import make_account, make_transaction


PROTECTED_GET_ROUTES = [
    '/',
    '/accounts/',
    '/accounts/add',
    '/accounts/transfer',
    '/transactions/',
    '/transactions/add',
    '/transactions/import',
    '/transactions/import-template',
    '/transactions/export',
    '/payments/',
    '/payments/add',
    '/debts/',
    '/debts/add',
    '/budgets/',
    '/budgets/add',
    '/categories/',
    '/calendar/',
    '/goals/',
    '/goals/add',
    '/assets/',
    '/assets/add',
    '/recurring/',
    '/recurring/add',
    '/reports/',
    '/reports/export',
    '/tools/',
    '/discounts',
    '/receipts',
    '/automation/',
    '/profile/',
    '/profile/export-json',
]


@pytest.mark.parametrize('path', PROTECTED_GET_ROUTES)
def test_unauthenticated_web_routes_redirect_to_login(app, path):
    anon = app.test_client()
    r = anon.get(path, follow_redirects=False)
    assert r.status_code == 302, f'{path} returned {r.status_code}'
    assert '/login' in r.headers['Location']


PROTECTED_API_ROUTES = [
    ('GET', '/api/accounts'),
    ('GET', '/api/transactions'),
    ('GET', '/api/payments'),
    ('GET', '/api/debts'),
    ('GET', '/api/budgets'),
    ('GET', '/api/goals'),
    ('GET', '/api/assets'),
    ('GET', '/api/rates'),
    ('GET', '/api/recurring'),
    ('GET', '/api/categories'),
    ('GET', '/api/summary'),
    ('GET', '/api/forecast'),
    ('GET', '/api/export/csv'),
    ('GET', '/api/discounts'),
    ('POST', '/api/discounts/refresh'),
    ('GET', '/api/discounts/refresh/status'),
    ('GET', '/api/parse-sms?message=test'),
    ('POST', '/api/parse-sms/batch'),
    ('POST', '/api/parse-sms/batch-commit'),
    ('POST', '/api/sms-webhook'),
]


@pytest.mark.parametrize('method,path', PROTECTED_API_ROUTES)
def test_unauthenticated_api_routes_return_401(app, method, path):
    anon = app.test_client()
    r = anon.open(path, method=method)
    assert r.status_code == 401, f'{method} {path} returned {r.status_code}'


def test_cross_tenant_isolation_across_all_entities(app, user):
    """User B cannot edit, delete, pay, contribute, or run any of User A's records."""
    acc = make_account(app, user, name='A Bank', balance=1000.0)
    txn = make_transaction(app, user, acc, type='expense', amount=50.0, category='Market')
    with app.app_context():
        pay = UpcomingPayment(user_id=user.id, title='A Bill', amount=Decimal('100.00'),
                              due_date=date.today(), category='Faturalar')
        bud = Budget(user_id=user.id, category='Market', limit_amount=Decimal('500.00'),
                     month=date.today().replace(day=1))
        goal = SavingsGoal(user_id=user.id, name='A Goal', target_amount=Decimal('2000.00'))
        rec = RecurringTransaction(user_id=user.id, account_id=acc.id, name='A Rec',
                                   type='expense', amount=Decimal('80.00'), category='Kira',
                                   day_of_month=1, next_run_date=date.today())
        bob = User(username='attacker_b', email='attacker_b@x.com')
        bob.set_password('secret123')
        db.session.add_all([pay, bud, goal, rec, bob])
        db.session.commit()
        ids = (acc.id, txn.id, pay.id, bud.id, goal.id, rec.id)

    cb = app.test_client()
    assert cb.post('/login', data={'username': 'attacker_b', 'password': 'secret123'}).status_code == 302

    # Attempt destructive POSTs against A's entities
    cb.post(f'/accounts/delete/{ids[0]}')
    cb.post(f'/accounts/set-default/{ids[0]}')
    cb.post(f'/transactions/delete/{ids[1]}')
    cb.post(f'/payments/delete/{ids[2]}')
    cb.post(f'/payments/pay/{ids[2]}')
    cb.post(f'/payments/reopen/{ids[2]}')
    cb.post(f'/debts/reopen/{ids[2]}')
    cb.post(f'/budgets/delete/{ids[3]}')
    cb.post(f'/goals/delete/{ids[4]}')
    cb.post(f'/goals/contribute/{ids[4]}', data={'amount': '50'})
    cb.post(f'/recurring/delete/{ids[5]}')
    cb.post(f'/recurring/run/{ids[5]}')
    assert cb.delete(f'/api/goals/{ids[4]}').status_code == 404

    with app.app_context():
        assert db.session.get(Account, ids[0]) is not None
        assert db.session.get(Transaction, ids[1]) is not None
        assert db.session.get(UpcomingPayment, ids[2]).status == 'pending'
        assert db.session.get(Budget, ids[3]) is not None
        assert db.session.get(SavingsGoal, ids[4]).current_amount == Decimal('0.00')
        assert db.session.get(RecurringTransaction, ids[5]) is not None


def test_tools_page_and_profile_account_deletion(client, app, user):
    r_tools = client.get('/tools/')
    assert r_tools.status_code == 200
    assert 'Kredi &amp; Taksit Hesaplayıcı' in r_tools.get_data(as_text=True)

    # Wrong password refuses deletion
    client.post('/profile/delete-account', data={'confirm_password': 'WRONG'})
    with app.app_context():
        assert db.session.get(User, user.id) is not None

    # Correct password permanently deletes user and clears session
    r_del = client.post('/profile/delete-account', data={'confirm_password': 'secret123'}, follow_redirects=False)
    assert r_del.status_code == 302
    assert '/login' in r_del.headers['Location']
    with app.app_context():
        assert db.session.get(User, user.id) is None
