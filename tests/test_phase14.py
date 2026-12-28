"""Tests for Phase 14: Dashboard cashflow crunch alert, budget month/drill-down & collision guard, JSON import hardening, auth a11y, Light Mode CSS."""
import io
import json
from datetime import date, timedelta
from decimal import Decimal
from models import Account, Budget, RecurringTransaction, Transaction, UpcomingPayment, User, db


def _login(client, username='p14user', password='Password123'):
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, email=f'{username}@example.com')
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return user


def test_dashboard_proactive_cashflow_crunch_alert(app, client):
    with app.app_context():
        u = _login(client, 'dash_crunch')
        acc = Account(
            user_id=u.id, name='Banka', type='Bank',
            initial_balance=Decimal('1000.00'), current_balance=Decimal('1000.00'),
            is_default=True,
        )
        db.session.add(acc)
        db.session.add(UpcomingPayment(
            user_id=u.id, title='Acil Ödeme', amount=Decimal('3500.00'),
            due_date=date.today() + timedelta(days=3), status='pending',
            category='Faturalar', direction='payable',
        ))
        db.session.commit()

    resp = client.get('/')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '30 Günlük Nakit Sıkışıklığı Uyarısı' in html
    assert 'Tahmini İncele' in html


def test_budget_custom_month_drilldown_and_edit_duplicate_guard(app, client):
    with app.app_context():
        u = _login(client, 'bud_p14')
        uid = u.id
        acc = Account(
            user_id=uid, name='Cüzdan', type='Cash',
            initial_balance=Decimal('5000.00'), current_balance=Decimal('5000.00'),
            is_default=True,
        )
        db.session.add(acc)
        db.session.commit()

    # Create two budgets in a specific past month (2026-05)
    r1 = client.post('/budgets/add', data={
        'category': 'Market', 'limit_amount': '4000', 'month': '2026-05',
    })
    assert r1.status_code == 302
    assert 'month=2026-05' in r1.headers['Location']

    r2 = client.post('/budgets/add', data={
        'category': 'Yakıt', 'limit_amount': '2000', 'month': '2026-05',
    })
    assert r2.status_code == 302

    # List budgets for 2026-05 and verify drill-down link
    r_list = client.get('/budgets/?month=2026-05')
    assert r_list.status_code == 200
    body = r_list.get_data(as_text=True)
    assert 'Market' in body
    assert 'start_date=2026-05-01' in body
    assert 'end_date=2026-05-31' in body

    # Attempt to rename Yakıt -> market (case-insensitive collision) must return 400
    with app.app_context():
        yakit = Budget.query.filter_by(user_id=uid, category='Yakıt').first()
        yakit_id = yakit.id
    r_dup = client.post(f'/budgets/edit/{yakit_id}', data={
        'category': 'market', 'limit_amount': '2500',
    })
    assert r_dup.status_code == 400
    assert 'zaten bir bütçe tanımlı' in r_dup.get_data(as_text=True)


def test_profile_import_json_recurring_count_bad_day_and_budget_upsert(app, client):
    with app.app_context():
        u = _login(client, 'imp_p14')
        uid = u.id
        db.session.add(Budget(
            user_id=uid, category='Market', limit_amount=Decimal('1000.00'),
            month=date(2026, 6, 1),
        ))
        db.session.commit()

    payload = {
        'accounts': [
            {'id': 99, 'name': 'İthal Banka', 'type': 'Bank', 'initial_balance': '500.00', 'current_balance': '500.00'}
        ],
        'budgets': [
            {'category': 'market', 'limit_amount': '2500.00', 'month': '2026-06-01'}
        ],
        'recurring_transactions': [
            {
                'account_id': 99, 'name': 'Kira', 'type': 'expense', 'amount': '12000.00',
                'category': 'Kira', 'day_of_month': 'not-an-int', 'next_run_date': '2026-07-05', 'active': True,
            }
        ],
    }
    raw = io.BytesIO(json.dumps(payload).encode('utf-8'))
    resp = client.post(
        '/profile/import-json',
        data={'backup_file': (raw, 'backup.json')},
        content_type='multipart/form-data',
        follow_redirects=True,
    )
    assert resp.status_code == 200
    text = resp.get_data(as_text=True)
    assert '1 düzenli işlem' in text

    with app.app_context():
        # Budget was upserted instead of duplicated
        budgets = Budget.query.filter_by(user_id=uid, month=date(2026, 6, 1)).all()
        assert len(budgets) == 1
        assert budgets[0].limit_amount == Decimal('2500.00')
        # Recurring rule fell back to next_run_date.day == 5 safely
        recs = RecurringTransaction.query.filter_by(user_id=uid).all()
        assert len(recs) == 1
        assert recs[0].day_of_month == 5


def test_auth_pages_accessibility_and_light_mode_contrast_css(client):
    for path, expected_id in [
        ('/register', 'id="reg-username"'),
        ('/forgot-password', 'id="fp-email"'),
        ('/login', 'id="username"'),
    ]:
        resp = client.get(path)
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert expected_id in html
        assert 'html.light .text-blue-200' in html
        assert 'html.light .text-red-200' in html
