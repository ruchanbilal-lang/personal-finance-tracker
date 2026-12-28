"""Tests for Phase 2 core finance features: Edit UIs, Set-Default, Transfers,
Budget progress & deduplication, and Transaction pagination/summary."""
from datetime import date, timedelta
from decimal import Decimal

from models import Account, Budget, Transaction, User, db
from tests.conftest import make_account, make_transaction


def test_account_edit_and_set_default(client, app, user):
    a1 = make_account(app, user, name='Banka 1', type='Bank', balance=1000.0)
    a2 = make_account(app, user, name='Nakit 1', type='Cash', balance=200.0)

    # Set a2 as default via quick POST
    r_def = client.post(f'/accounts/set-default/{a2.id}', follow_redirects=False)
    assert r_def.status_code == 302
    with app.app_context():
        assert db.session.get(Account, a2.id).is_default is True
        assert db.session.get(Account, a1.id).is_default is False

    # Edit a1 name, type and promote to default (unsets a2)
    r_edit = client.post(f'/accounts/edit/{a1.id}', data={
        'name': 'Ziraat Ana', 'type': 'Bank', 'is_default': '1',
    }, follow_redirects=False)
    assert r_edit.status_code == 302
    with app.app_context():
        fresh1 = db.session.get(Account, a1.id)
        fresh2 = db.session.get(Account, a2.id)
        assert fresh1.name == 'Ziraat Ana'
        assert fresh1.is_default is True
        assert fresh2.is_default is False


def test_account_transfer_atomic_and_idor_protected(client, app, user):
    a1 = make_account(app, user, name='Vadesiz', type='Bank', balance=1000.0)
    a2 = make_account(app, user, name='Nakit', type='Cash', balance=150.0)

    # Same account rejected
    r_same = client.post('/accounts/transfer', data={
        'from_account_id': str(a1.id), 'to_account_id': str(a1.id),
        'amount': '100', 'date': date.today().isoformat(),
    })
    assert r_same.status_code == 400

    # Valid transfer
    r_ok = client.post('/accounts/transfer', data={
        'from_account_id': str(a1.id), 'to_account_id': str(a2.id),
        'amount': '250.50', 'date': date.today().isoformat(), 'description': 'ATM çekim',
    }, follow_redirects=False)
    assert r_ok.status_code == 302
    with app.app_context():
        assert db.session.get(Account, a1.id).current_balance == Decimal('749.50')
        assert db.session.get(Account, a2.id).current_balance == Decimal('400.50')
        assert Transaction.query.filter_by(user_id=user.id, category='Transfer').count() == 2

    # IDOR check: user B cannot transfer from user A's account
    with app.app_context():
        bob = User(username='bob_tr', email='bob_tr@x.com')
        bob.set_password('secret123')
        db.session.add(bob)
        db.session.commit()
        b_acc = Account(user_id=bob.id, name='Bob Bank', type='Bank',
                        initial_balance=Decimal('100.00'), current_balance=Decimal('100.00'))
        db.session.add(b_acc)
        db.session.commit()
        b_acc_id = b_acc.id

    cb = app.test_client()
    cb.post('/login', data={'username': 'bob_tr', 'password': 'secret123'})
    r_idor = cb.post('/accounts/transfer', data={
        'from_account_id': str(a1.id), 'to_account_id': str(b_acc_id),
        'amount': '50', 'date': date.today().isoformat(),
    })
    assert r_idor.status_code == 403


def test_transaction_edit_adjusts_balances_across_accounts(client, app, user):
    a1 = make_account(app, user, name='Hesap 1', balance=500.0)
    a2 = make_account(app, user, name='Hesap 2', balance=100.0)
    txn = make_transaction(app, user, a1, type='expense', amount=100.0, category='Market')

    # Move expense from a1 to a2, change to income 75.25
    r = client.post(f'/transactions/edit/{txn.id}', data={
        'account_id': str(a2.id),
        'type': 'income',
        'amount': '75.25',
        'category': 'İade',
        'description': 'Düzeltildi',
        'person_name': 'Ali',
        'date': date.today().isoformat(),
    }, follow_redirects=False)
    assert r.status_code == 302
    with app.app_context():
        assert db.session.get(Account, a1.id).current_balance == Decimal('500.00')
        assert db.session.get(Account, a2.id).current_balance == Decimal('175.25')
        t = db.session.get(Transaction, txn.id)
        assert t.type == 'income' and t.amount == Decimal('75.25') and t.category == 'İade'


def test_transactions_pagination_and_summary(client, app, user):
    acc = make_account(app, user, name='Ana', balance=10000.0)
    today = date.today()
    for i in range(30):
        make_transaction(app, user, acc, type='expense', amount=10.0,
                         category='Test', description=f'Item {i}',
                         date=today - timedelta(days=i))
    r1 = client.get('/transactions/')
    assert r1.status_code == 200
    html1 = r1.get_data(as_text=True)
    assert 'Sayfa 1 / 2' in html1
    assert '300,00 ₺' in html1

    r2 = client.get('/transactions/?page=2')
    assert r2.status_code == 200
    assert 'Sayfa 2 / 2' in r2.get_data(as_text=True)


def test_budgets_progress_dedup_and_edit(client, app, user):
    acc = make_account(app, user, name='Nakit', balance=5000.0)
    make_transaction(app, user, acc, type='expense', amount=600.0, category='Market')

    # Add budget
    assert client.post('/budgets/add', data={'category': 'Market', 'limit_amount': '500'}).status_code == 302
    # Adding same category (different case) updates instead of duplicating
    assert client.post('/budgets/add', data={'category': 'market', 'limit_amount': '550'}).status_code == 302
    with app.app_context():
        rows = Budget.query.filter_by(user_id=user.id).all()
        assert len(rows) == 1
        b_id = rows[0].id
        assert rows[0].limit_amount == Decimal('550.00')

    # Budgets page renders spent, overrun, and progress percentage
    html = client.get('/budgets/').get_data(as_text=True)
    assert '600,00 ₺' in html
    assert 'AŞILDI' in html
    assert '%109' in html

    # Edit budget limit to 1000 -> no longer overrun
    assert client.post(f'/budgets/edit/{b_id}', data={
        'category': 'Market', 'limit_amount': '1000',
    }).status_code == 302
    html2 = client.get('/budgets/').get_data(as_text=True)
    assert 'AŞILDI' not in html2
    assert '400,00 ₺' in html2
