"""Tests for Phase 11 features: Transfer accounting exclusion from income/expense KPIs,
Financial Health metrics (runway & debt ratio), Bulk transaction delete/recategorize,
and Account balance reconciliation."""
from datetime import date
from decimal import Decimal

from models import Account, Transaction, User, db
from tests.conftest import make_account, make_transaction


def test_transfers_excluded_from_income_expense_stats(client, app, user):
    a1 = make_account(app, user, name='Vadesiz', balance=10000.0)
    a2 = make_account(app, user, name='Nakit', balance=1000.0)
    make_transaction(app, user, a1, type='income', amount=30000.0, category='Maaş')
    make_transaction(app, user, a1, type='expense', amount=5000.0, category='Kira')

    # Perform a 4000 TL transfer between own accounts
    assert client.post('/accounts/transfer', data={
        'from_account_id': str(a1.id), 'to_account_id': str(a2.id),
        'amount': '4000', 'date': date.today().isoformat(),
    }).status_code == 302

    # API summary must NOT inflate income/expense by 4000
    summary = client.get('/api/summary').get_json()
    assert summary['month_income'] == 30000.0
    assert summary['month_expense'] == 5000.0

    # Dashboard must show 30.000,00 ₺ income & 5.000,00 ₺ expense, never 34.000 / 9.000
    dash = client.get('/').get_data(as_text=True)
    assert '30.000,00 ₺' in dash
    assert '5.000,00 ₺' in dash
    assert '34.000,00 ₺' not in dash

    # Reports must also exclude transfer from annual income/expense
    rep = client.get('/reports/').get_data(as_text=True)
    assert '30.000,00 ₺' in rep
    assert '5.000,00 ₺' in rep
    assert 'Acil Durum Güvencesi' in rep


def test_bulk_recategorize_and_bulk_delete_with_idor_protection(client, app, user):
    acc = make_account(app, user, name='Banka', balance=1000.0)
    t1 = make_transaction(app, user, acc, type='expense', amount=100.0, category='Genel')
    t2 = make_transaction(app, user, acc, type='expense', amount=200.0, category='Genel')

    # Bulk recategorize
    assert client.post('/transactions/bulk', data={
        'action': 'recategorize',
        'new_category': 'Market',
        'txn_ids': [str(t1.id), str(t2.id)],
    }).status_code == 302
    with app.app_context():
        assert db.session.get(Transaction, t1.id).category == 'Market'
        assert db.session.get(Transaction, t2.id).category == 'Market'

    # IDOR: user B cannot bulk delete user A's transactions
    with app.app_context():
        eve = User(username='eve_bulk', email='eve_bulk@x.com')
        eve.set_password('secret123')
        db.session.add(eve)
        db.session.commit()
    ce = app.test_client()
    ce.post('/login', data={'username': 'eve_bulk', 'password': 'secret123'})
    ce.post('/transactions/bulk', data={'action': 'delete', 'txn_ids': [str(t1.id), str(t2.id)]})
    with app.app_context():
        assert Transaction.query.filter_by(user_id=user.id).count() == 2

    # Owner bulk deletes both -> balance restores from 700 to 1000
    assert client.post('/transactions/bulk', data={
        'action': 'delete',
        'txn_ids': [str(t1.id), str(t2.id)],
    }).status_code == 302
    with app.app_context():
        assert Transaction.query.filter_by(user_id=user.id).count() == 0
        assert db.session.get(Account, acc.id).current_balance == Decimal('1000.00')


def test_account_reconcile_fixes_drifted_balance(client, app, user):
    acc = make_account(app, user, name='Test', balance=1000.0)
    make_transaction(app, user, acc, type='expense', amount=250.0, category='Market')
    # Artificially corrupt balance
    with app.app_context():
        a = db.session.get(Account, acc.id)
        a.current_balance = Decimal('9999.00')
        db.session.commit()

    assert client.post(f'/accounts/reconcile/{acc.id}').status_code == 302
    with app.app_context():
        assert db.session.get(Account, acc.id).current_balance == Decimal('750.00')
