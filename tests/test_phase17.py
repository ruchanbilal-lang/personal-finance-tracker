"""Tests for Phase 17: Full-history server-side search (?q=) on web & API & export, 6-card profile stats, quick date chips, login password toggle."""
from datetime import date, timedelta
from decimal import Decimal
from models import Account, RecurringTransaction, SavingsGoal, Transaction, User, db


def _login(client, username='p17user', password='Password123'):
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, email=f'{username}@example.com')
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return user


def test_full_history_server_search_across_pages_export_and_api(app, client):
    with app.app_context():
        u = _login(client, 'search_p17')
        acc = Account(
            user_id=u.id, name='Özel Banka', type='Bank',
            initial_balance=Decimal('10000.00'), current_balance=Decimal('10000.00'),
            is_default=True,
        )
        db.session.add(acc)
        db.session.flush()
        # Create 30 filler rows so target row is pushed past page 1 (>25 rows)
        for i in range(30):
            db.session.add(Transaction(
                user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('10.00'),
                category='Genel', description=f'Dolgu {i}', date=date.today() - timedelta(days=i),
            ))
        # Target row far in the past (page 2 without search)
        db.session.add(Transaction(
            user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('750.00'),
            category='Sağlık', description='Özel Diş Kliniği', person_name='Dr. Kaya',
            date=date.today() - timedelta(days=90),
        ))
        db.session.commit()

    # Server-side search finds the page-2 item on page 1 immediately
    r_q = client.get('/transactions/?q=Kaya')
    assert r_q.status_code == 200
    html = r_q.get_data(as_text=True)
    assert 'Özel Diş Kliniği' in html
    assert 'Dolgu 0' not in html

    # Export respects ?q=
    r_exp = client.get('/transactions/export?q=Klini&format=excel')
    assert r_exp.status_code == 200
    csv_text = r_exp.get_data(as_text=True)
    assert 'Özel Diş Kliniği' in csv_text
    assert 'Dolgu 0' not in csv_text

    # API /api/transactions?q= respects search
    r_api = client.get('/api/transactions?q=Kaya')
    assert r_api.status_code == 200
    items = r_api.get_json()
    assert len(items) == 1 and items[0]['person_name'] == 'Dr. Kaya'


def test_profile_six_card_stats_and_add_txn_quick_dates_and_login_toggle(app, client):
    r_login = client.get('/login')
    assert r_login.status_code == 200
    assert 'Şifreyi göster/gizle' in r_login.get_data(as_text=True)

    with app.app_context():
        u = _login(client, 'prof6_p17')
        acc = Account(
            user_id=u.id, name='Banka', type='Bank',
            initial_balance=Decimal('500.00'), current_balance=Decimal('500.00'),
            is_default=True,
        )
        db.session.add(acc)
        db.session.flush()
        db.session.add(SavingsGoal(user_id=u.id, name='Tatil', target_amount=Decimal('10000.00')))
        db.session.add(RecurringTransaction(
            user_id=u.id, account_id=acc.id, name='Maaş', type='income',
            amount=Decimal('30000.00'), category='Maaş',
            day_of_month=1, next_run_date=date.today(), active=True,
        ))
        db.session.commit()

    r_prof = client.get('/profile/')
    assert r_prof.status_code == 200
    p_html = r_prof.get_data(as_text=True)
    assert 'Birikim Hedefi' in p_html
    assert 'Düzenli Kural' in p_html

    r_add = client.get('/transactions/add')
    assert r_add.status_code == 200
    a_html = r_add.get_data(as_text=True)
    assert 'Bugün' in a_html and 'Dün' in a_html


def test_parse_money_direct_decimal_and_numeric_12_2_bounds():
    from routes._helpers import parse_money
    assert parse_money('9999999999.99') == Decimal('9999999999.99')
    assert parse_money('10000000000.00') is None  # exceeds NUMERIC(12, 2)
    assert parse_money('NaN') is None
    assert parse_money('Infinity') is None
    assert parse_money(True) is None
    assert parse_money('1234,56') == Decimal('1234.56')
