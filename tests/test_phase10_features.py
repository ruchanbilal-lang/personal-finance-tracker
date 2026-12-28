"""Tests for Phase 10 features: Recurring monthly income/expense rules,
batch run-due, Dashboard due banner, Reports comparison chart & drill-down,
save-and-new transaction flow, and Light/Dark theme toggle."""
from datetime import date, timedelta
from decimal import Decimal

from models import Account, RecurringTransaction, Transaction, User, db
from tests.conftest import make_account


def test_recurring_rules_crud_run_due_and_dashboard_banner(client, app, user):
    acc = make_account(app, user, name='Maaş Hesabı', balance=1000.0)
    today = date.today()
    past_due = today - timedelta(days=1)

    # Add monthly income (due) and monthly expense (due)
    assert client.post('/recurring/add', data={
        'name': 'Aylık Maaş', 'type': 'income', 'amount': '40000.00',
        'account_id': str(acc.id), 'category': 'Maaş', 'next_run_date': past_due.isoformat(),
    }).status_code == 302
    assert client.post('/recurring/add', data={
        'name': 'Ev Kirası', 'type': 'expense', 'amount': '15000.00',
        'account_id': str(acc.id), 'category': 'Kira', 'next_run_date': today.isoformat(),
    }).status_code == 302

    # Dashboard surfaces due recurring banner
    dash_html = client.get('/').get_data(as_text=True)
    assert 'Vadesi gelen 2 düzenli işleminiz var' in dash_html

    # Run all due rules in one click
    assert client.post('/recurring/run-due').status_code == 302
    with app.app_context():
        # 1000 + 40000 - 15000 = 26000
        assert db.session.get(Account, acc.id).current_balance == Decimal('26000.00')
        assert Transaction.query.filter_by(user_id=user.id).count() == 2
        rules = RecurringTransaction.query.filter_by(user_id=user.id).all()
        assert all(r.next_run_date > today for r in rules)
        r_id = rules[0].id

    # Toggle pause & edit & delete
    assert client.post(f'/recurring/toggle/{r_id}').status_code == 302
    with app.app_context():
        assert db.session.get(RecurringTransaction, r_id).active is False

    assert client.post(f'/recurring/edit/{r_id}', data={
        'name': 'Güncel Kural', 'type': 'income', 'amount': '42000.00',
        'account_id': str(acc.id), 'category': 'Maaş',
        'next_run_date': (today + timedelta(days=20)).isoformat(), 'active': '1',
    }).status_code == 302
    with app.app_context():
        fresh = db.session.get(RecurringTransaction, r_id)
        assert fresh.name == 'Güncel Kural' and fresh.active is True

    assert client.post(f'/recurring/delete/{r_id}').status_code == 302
    with app.app_context():
        assert RecurringTransaction.query.filter_by(user_id=user.id).count() == 1


def test_recurring_idor_protection(client, app, user):
    acc_a = make_account(app, user, name='A Bank', balance=500.0)
    with app.app_context():
        bob = User(username='bob_rec', email='bob_rec@x.com')
        bob.set_password('secret123')
        db.session.add(bob)
        db.session.commit()
    cb = app.test_client()
    cb.post('/login', data={'username': 'bob_rec', 'password': 'secret123'})
    r = cb.post('/recurring/add', data={
        'name': 'Hack', 'type': 'income', 'amount': '9999',
        'account_id': str(acc_a.id), 'category': 'Maaş', 'next_run_date': date.today().isoformat(),
    })
    assert r.status_code == 403


def test_transaction_save_and_new_preserves_account_and_date(client, app, user):
    acc = make_account(app, user, name='Cüzdan', balance=1000.0)
    r = client.post('/transactions/add', data={
        'account_id': str(acc.id), 'type': 'expense', 'amount': '50',
        'category': 'Market', 'date': '2026-12-20', 'save_and_new': '1',
    }, follow_redirects=False)
    assert r.status_code == 302
    assert '/transactions/add' in r.headers['Location']
    assert f'account_id={acc.id}' in r.headers['Location']
    assert 'date=2026-12-20' in r.headers['Location']


def test_reports_chart_drilldown_and_theme_toggle_present(client, app, user):
    acc = make_account(app, user, name='Bank', balance=5000.0)
    client.post('/transactions/add', data={
        'account_id': str(acc.id), 'type': 'expense', 'amount': '300',
        'category': 'Market', 'date': date.today().isoformat(),
    })
    html = client.get('/reports/').get_data(as_text=True)
    assert 'annualCompareChart' in html
    assert 'category=Market' in html
    assert 'theme-toggle-btn' in html
    assert 'window.toggleTheme' in html
