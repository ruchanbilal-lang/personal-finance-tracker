"""Tests for Phase 19: Dashboard Spending Pace & EOM Projection + Reports Net Worth Curve."""
from datetime import date
from decimal import Decimal
from models import Account, Transaction, User, db


def _login(client, username='p19user', password='Password123'):
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, email=f'{username}@example.com')
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return user


def test_dashboard_spending_pace_and_reports_net_worth_curve(app, client):
    with app.app_context():
        u = _login(client, 'pace_nw_user')
        acc = Account(
            user_id=u.id, name='Ana Banka', type='Bank',
            initial_balance=Decimal('10000.00'), current_balance=Decimal('18000.00'),
            is_default=True,
        )
        db.session.add(acc)
        db.session.flush()
        today = date.today()
        db.session.add_all([
            Transaction(user_id=u.id, account_id=acc.id, type='income', amount=Decimal('12000.00'),
                        category='Maaş', description='Maaş', date=today.replace(day=1)),
            Transaction(user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('4000.00'),
                        category='Market', description='Alışveriş', date=today),
        ])
        db.session.commit()

    r_dash = client.get('/')
    assert r_dash.status_code == 200
    d_html = r_dash.get_data(as_text=True)
    assert 'Harcama Hızı' in d_html
    assert 'Bu Gidişle Ay Sonu' in d_html
    assert '/gün' in d_html

    r_rep = client.get(f'/reports/?year={today.year}')
    assert r_rep.status_code == 200
    rep_html = r_rep.get_data(as_text=True)
    assert 'Aylık Net Değer (Toplam Bakiye) Gelişimi' in rep_html
    assert 'id="netWorthChart"' in rep_html
    assert '18000.0' in rep_html  # Current month anchored to exact live balance
