"""Tests for Phase 23: Visual Monthly Financial Calendar (/calendar) with transactions, payments, recurring & tenant isolation."""
from datetime import date
from decimal import Decimal
from models import Account, RecurringTransaction, Transaction, UpcomingPayment, User, db


def _login(client, username='p23user', password='Password123'):
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, email=f'{username}@example.com')
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return user


def test_financial_calendar_aggregates_all_sources_and_isolates_tenants(app, client):
    with app.app_context():
        u = _login(client, 'cal_owner')
        other = User(username='cal_other', email='cal_other@example.com')
        other.set_password('Password123')
        db.session.add(other)
        db.session.flush()

        a1 = Account(user_id=u.id, name='Banka', type='Bank',
                     initial_balance=Decimal('10000.00'), current_balance=Decimal('10000.00'), is_default=True)
        a2 = Account(user_id=other.id, name='OtherB', type='Bank',
                     initial_balance=Decimal('5000.00'), current_balance=Decimal('5000.00'), is_default=True)
        db.session.add_all([a1, a2])
        db.session.flush()

        db.session.add_all([
            Transaction(user_id=u.id, account_id=a1.id, type='income', amount=Decimal('45000.00'),
                        category='Maaş', description='Haziran Maaşı', date=date(2026, 6, 1)),
            UpcomingPayment(user_id=u.id, title='Elektrik Faturası', amount=Decimal('850.00'),
                            due_date=date(2026, 6, 12), status='pending', category='Faturalar', direction='payable'),
            RecurringTransaction(user_id=u.id, account_id=a1.id, name='Spotify', type='expense',
                                 amount=Decimal('99.90'), category='Abonelik',
                                 day_of_month=20, next_run_date=date(2026, 6, 20), active=True),
            # Other user's entry in same month must NEVER appear
            Transaction(user_id=other.id, account_id=a2.id, type='expense', amount=Decimal('7777.00'),
                        category='Gizli', description='GizliHarca', date=date(2026, 6, 5)),
        ])
        db.session.commit()

    resp = client.get('/calendar/?month=2026-06')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'Haziran 2026' in html
    assert 'Haziran Maaşı' in html
    assert 'Elektrik Faturası' in html
    assert 'Spotify' in html
    assert 'GizliHarca' not in html
    assert '45.000,00 ₺' in html
