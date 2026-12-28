"""Tests for Phase 15: Debts counterparty summary & filtering + payment/debt reopen flows."""
from datetime import date, timedelta
from decimal import Decimal
from models import Account, UpcomingPayment, User, db


def _login(client, username='p15user', password='Password123'):
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, email=f'{username}@example.com')
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return user


def test_debts_counterparty_summary_and_filter(app, client):
    with app.app_context():
        u = _login(client, 'cp_user')
        db.session.add_all([
            UpcomingPayment(
                user_id=u.id, title='Kredi Taksit 1', amount=Decimal('3000.00'),
                due_date=date.today() + timedelta(days=5), status='pending',
                category='Kredi', direction='payable', counterparty='Ziraat Bankası',
            ),
            UpcomingPayment(
                user_id=u.id, title='Kredi Taksit 2', amount=Decimal('3000.00'),
                due_date=date.today() + timedelta(days=35), status='pending',
                category='Kredi', direction='payable', counterparty='Ziraat Bankası',
            ),
            UpcomingPayment(
                user_id=u.id, title='Danışmanlık Alacağı', amount=Decimal('4500.00'),
                due_date=date.today() + timedelta(days=10), status='pending',
                category='Alacak', direction='receivable', counterparty='Ahmet Yılmaz',
            ),
        ])
        db.session.commit()

    r_all = client.get('/debts/')
    assert r_all.status_code == 200
    html = r_all.get_data(as_text=True)
    assert 'Kişi / Kurum Bazlı Bekleyen Durum' in html
    assert 'Ziraat Bankası' in html
    assert '-6.000,00 ₺' in html
    assert 'Ahmet Yılmaz' in html
    assert '+4.500,00 ₺' in html

    # Filter by counterparty
    r_cp = client.get('/debts/?counterparty=Ahmet+Y%C4%B1lmaz')
    assert r_cp.status_code == 200
    body = r_cp.get_data(as_text=True)
    assert 'Danışmanlık Alacağı' in body
    assert 'Kredi Taksit 1' not in body


def test_payment_and_debt_reopen_with_tenant_isolation(app, client):
    with app.app_context():
        u = _login(client, 'reopen_owner')
        other = User(username='reopen_other', email='reopen_other@example.com')
        other.set_password('Password123')
        db.session.add(other)
        db.session.flush()

        p_bill = UpcomingPayment(
            user_id=u.id, title='Su Faturası', amount=Decimal('250.00'),
            due_date=date.today(), status='paid', category='Faturalar', direction='payable',
        )
        p_debt = UpcomingPayment(
            user_id=u.id, title='Kişisel Borç', amount=Decimal('500.00'),
            due_date=date.today(), status='paid', category='Borç', direction='payable',
        )
        other_paid = UpcomingPayment(
            user_id=other.id, title='Other Paid', amount=Decimal('900.00'),
            due_date=date.today(), status='paid', category='Borç', direction='payable',
        )
        db.session.add_all([p_bill, p_debt, other_paid])
        db.session.commit()
        bill_id, debt_id, other_id = p_bill.id, p_debt.id, other_paid.id

    # Owner reopens paid bill and paid debt
    assert client.post(f'/payments/reopen/{bill_id}').status_code == 302
    assert client.post(f'/debts/reopen/{debt_id}').status_code == 302
    # Attempting to reopen another user's paid item must NOT alter it
    assert client.post(f'/payments/reopen/{other_id}').status_code == 302
    assert client.post(f'/debts/reopen/{other_id}').status_code == 302

    with app.app_context():
        assert db.session.get(UpcomingPayment, bill_id).status == 'pending'
        assert db.session.get(UpcomingPayment, debt_id).status == 'pending'
        assert db.session.get(UpcomingPayment, other_id).status == 'paid'
