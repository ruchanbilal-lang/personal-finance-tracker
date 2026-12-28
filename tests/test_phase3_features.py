"""Tests for Phase 3 features: Payment edit/filter/account selection,
Debt vs Receivable direction & counterparty, and SMS editable overrides."""
from datetime import date, timedelta
from decimal import Decimal

from models import Account, Transaction, UpcomingPayment, db
from tests.conftest import make_account


def test_payment_edit_filter_and_custom_account_pay(client, app, user):
    a1 = make_account(app, user, name='Varsayılan', balance=1000.0)
    a2 = make_account(app, user, name='Özel Kart', balance=500.0)
    with app.app_context():
        db.session.get(Account, a1.id).is_default = True
        p = UpcomingPayment(
            user_id=user.id, title='Su Faturası', amount=Decimal('150.00'),
            due_date=date.today() - timedelta(days=2), status='pending',
            category='Faturalar', counterparty='İSKİ',
        )
        db.session.add(p)
        db.session.commit()
        p_id = p.id

    # Overdue filter includes it, paid filter does not
    assert 'Su Faturası' in client.get('/payments/?status=overdue').get_data(as_text=True)
    assert 'Su Faturası' not in client.get('/payments/?status=paid').get_data(as_text=True)

    # Edit payment
    assert client.post(f'/payments/edit/{p_id}', data={
        'title': 'Su Faturası (Güncel)',
        'counterparty': 'Bolu Belediyesi',
        'amount': '180.50',
        'due_date': (date.today() - timedelta(days=1)).isoformat(),
        'category': 'Faturalar',
    }).status_code == 302

    # Pay explicitly using a2 (not default a1)
    assert client.post(f'/payments/pay/{p_id}', data={'account_id': str(a2.id)}).status_code == 302
    with app.app_context():
        assert db.session.get(Account, a1.id).current_balance == Decimal('1000.00')
        assert db.session.get(Account, a2.id).current_balance == Decimal('319.50')
        txn = Transaction.query.filter_by(user_id=user.id).first()
        assert txn.type == 'expense' and txn.person_name == 'Bolu Belediyesi'


def test_receivable_debt_adds_income_when_collected(client, app, user):
    acc = make_account(app, user, name='Banka', balance=1000.0)

    r_add = client.post('/debts/add', data={
        'direction': 'receivable',
        'title': 'Arkadaşa Verilen Borç',
        'counterparty': 'Mehmet',
        'amount': '750.00',
        'due_date': (date.today() + timedelta(days=3)).isoformat(),
        'category': 'Alacak',
    }, follow_redirects=False)
    assert r_add.status_code == 302

    html = client.get('/debts/').get_data(as_text=True)
    assert 'Alacak' in html
    assert 'Mehmet' in html
    assert '750,00 ₺' in html

    with app.app_context():
        rec = UpcomingPayment.query.filter_by(user_id=user.id, direction='receivable').first()
        assert rec is not None
        rec_id = rec.id

    # Edit receivable
    assert client.post(f'/debts/edit/{rec_id}', data={
        'direction': 'receivable',
        'title': 'Arkadaşa Verilen Borç',
        'counterparty': 'Mehmet K.',
        'amount': '800.00',
        'due_date': date.today().isoformat(),
        'category': 'Alacak',
    }).status_code == 302

    # Collect receivable -> must INCREASE account balance as income
    assert client.post(f'/debts/pay/{rec_id}', data={'account_id': str(acc.id)}).status_code == 302
    with app.app_context():
        assert db.session.get(Account, acc.id).current_balance == Decimal('1800.00')
        txn = Transaction.query.filter_by(user_id=user.id).first()
        assert txn.type == 'income' and txn.amount == Decimal('800.00')
        assert txn.person_name == 'Mehmet K.'


def test_sms_commit_honors_editable_preview_overrides(client, app, user):
    acc = make_account(app, user, name='Kart', balance=2000.0)
    r = client.post('/api/parse-sms', json={
        'message': 'Ziraat Bankası 100 TL harcama',
        'commit': True,
        'account_id': acc.id,
        'amount': '245.75',
        'category': 'Yakıt',
        'description': 'Shell Benzin',
        'date': '2026-12-20',
    })
    assert r.status_code == 201
    body = r.get_json()
    assert body['amount'] == 245.75
    assert body['category'] == 'Yakıt'
    with app.app_context():
        assert db.session.get(Account, acc.id).current_balance == Decimal('1754.25')
        txn = db.session.get(Transaction, body['transaction_id'])
        assert txn.description == 'Shell Benzin'
        assert txn.date == date(2026, 12, 20)
