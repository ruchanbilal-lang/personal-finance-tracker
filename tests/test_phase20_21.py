"""Tests for Phases 20-21: Smart budget recommendations, CSV sample template, Dashboard MoM KPI deltas, Reports income breakdown, PWA offline banner."""
from datetime import date, timedelta
from decimal import Decimal
from models import Account, Budget, Transaction, User, db


def _login(client, username='p20user', password='Password123'):
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, email=f'{username}@example.com')
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return user


def test_smart_budget_suggestions_and_csv_import_template(app, client):
    with app.app_context():
        u = _login(client, 'bud_sugg')
        acc = Account(
            user_id=u.id, name='Banka', type='Bank',
            initial_balance=Decimal('10000.00'), current_balance=Decimal('10000.00'),
            is_default=True,
        )
        db.session.add(acc)
        db.session.flush()
        today = date.today()
        db.session.add_all([
            Transaction(user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('1450.00'),
                        category='Kahve', description='Kafe', date=today),
            Transaction(user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('3000.00'),
                        category='Market', description='Market', date=today),
            Budget(user_id=u.id, category='Market', limit_amount=Decimal('5000.00'),
                   month=today.replace(day=1)),
        ])
        db.session.commit()

    r_bud = client.get('/budgets/')
    assert r_bud.status_code == 200
    body = r_bud.get_data(as_text=True)
    assert 'Bütçe Önerileri' in body
    assert 'Kahve' in body
    # Already budgeted 'Market' should not be suggested again
    assert 'name="category" value="Kahve"' in body
    assert 'name="category" value="Market"' not in body

    r_tpl = client.get('/transactions/import-template')
    assert r_tpl.status_code == 200
    text = r_tpl.get_data(as_text=True)
    assert text.startswith('\ufeff')
    assert 'Tarih;Tür;Tutar;Kategori;Açıklama;Kişi' in text


def test_dashboard_mom_deltas_reports_income_sources_and_pwa_banner(app, client):
    with app.app_context():
        u = _login(client, 'mom_rep_user')
        acc = Account(
            user_id=u.id, name='Banka', type='Bank',
            initial_balance=Decimal('5000.00'), current_balance=Decimal('5000.00'),
            is_default=True,
        )
        db.session.add(acc)
        db.session.flush()
        today = date.today()
        prev_day = today.replace(day=1) - timedelta(days=5)
        db.session.add_all([
            Transaction(user_id=u.id, account_id=acc.id, type='income', amount=Decimal('40000.00'),
                        category='Maaş', description='Geçen ay maaş', date=prev_day),
            Transaction(user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('20000.00'),
                        category='Kira', description='Geçen ay gider', date=prev_day),
            Transaction(user_id=u.id, account_id=acc.id, type='income', amount=Decimal('44000.00'),
                        category='Maaş', description='Bu ay maaş', date=today.replace(day=1)),
            Transaction(user_id=u.id, account_id=acc.id, type='income', amount=Decimal('6000.00'),
                        category='Freelance', description='Yan gelir', date=today),
            Transaction(user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('15000.00'),
                        category='Kira', description='Bu ay gider', date=today),
        ])
        db.session.commit()

    r_dash = client.get('/')
    assert r_dash.status_code == 200
    d_html = r_dash.get_data(as_text=True)
    assert 'Geçen aya göre' in d_html
    assert 'id="offline-banner"' in d_html
    assert 'id="dash-install-banner"' in d_html
    assert 'id="install-helper-modal"' in d_html

    r_rep = client.get(f'/reports/?year={today.year}')
    assert r_rep.status_code == 200
    r_html = r_rep.get_data(as_text=True)
    assert 'Yıllık Gelir Kaynakları' in r_html
    assert 'Freelance' in r_html
    assert 'Maaş' in r_html
