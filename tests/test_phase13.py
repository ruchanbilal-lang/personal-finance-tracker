"""Tests for Phase 13: 30-day cashflow forecast, txn quick/type filters, account breakdown, print statement, mobile UX & API parity."""
from datetime import date, timedelta
from decimal import Decimal
from models import Account, RecurringTransaction, Transaction, UpcomingPayment, User, db
from routes.reports import compute_cashflow_forecast


def _login(client, username='p13user', password='Password123'):
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, email=f'{username}@example.com')
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return user


def test_cashflow_forecast_projects_payments_recurring_and_crunch(app, client):
    with app.app_context():
        u = _login(client, 'fc_user')
        other = User(username='fc_other', email='fc_other@example.com')
        other.set_password('Password123')
        db.session.add(other)
        db.session.flush()

        acc = Account(
            user_id=u.id, name='Vadesiz', type='bank',
            initial_balance=Decimal('5000.00'), current_balance=Decimal('5000.00'),
            is_default=True,
        )
        other_acc = Account(
            user_id=other.id, name='OtherAcc', type='bank',
            initial_balance=Decimal('99999.00'), current_balance=Decimal('99999.00'),
        )
        db.session.add_all([acc, other_acc])
        db.session.flush()

        fixed_today = date(2026, 6, 10)
        # Overdue unpaid payable (flagged separately, not in future 30d delta)
        db.session.add(UpcomingPayment(
            user_id=u.id, title='Eski Fatura', amount=Decimal('300.00'),
            due_date=date(2026, 6, 5), status='pending', category='Faturalar', direction='payable',
        ))
        # Large upcoming payable on June 15 -> dips balance to -2000
        db.session.add(UpcomingPayment(
            user_id=u.id, title='Büyük Kira', amount=Decimal('7000.00'),
            due_date=date(2026, 6, 15), status='pending', category='Kira', direction='payable',
        ))
        # Upcoming receivable on June 20 -> recovers to +3000
        db.session.add(UpcomingPayment(
            user_id=u.id, title='Freelance Tahsilat', amount=Decimal('5000.00'),
            due_date=date(2026, 6, 20), status='pending', category='Alacak', direction='receivable',
        ))
        # Active recurring expense next_run June 25 -> -1000 => end_balance +2000
        db.session.add(RecurringTransaction(
            user_id=u.id, account_id=acc.id, name='İnternet', type='expense',
            amount=Decimal('1000.00'), category='Faturalar',
            day_of_month=25, next_run_date=date(2026, 6, 25), active=True,
        ))
        # Already applied for June -> next_run is July 12 (> July 10 horizon), must be excluded
        db.session.add(RecurringTransaction(
            user_id=u.id, account_id=acc.id, name='Uygulanmış Maaş', type='income',
            amount=Decimal('20000.00'), category='Maaş',
            day_of_month=12, next_run_date=date(2026, 7, 12), active=True,
        ))
        # Inactive rule -> must be ignored
        db.session.add(RecurringTransaction(
            user_id=u.id, account_id=acc.id, name='Pasif Abonelik', type='expense',
            amount=Decimal('500.00'), category='Eğlence',
            day_of_month=18, next_run_date=date(2026, 6, 18), active=False,
        ))
        # Another user's huge upcoming payment -> must NEVER leak
        db.session.add(UpcomingPayment(
            user_id=other.id, title='Gizli Borç', amount=Decimal('88888.00'),
            due_date=date(2026, 6, 14), status='pending', category='Borç', direction='payable',
        ))
        db.session.commit()

        fc = compute_cashflow_forecast(u.id, days=30, today=fixed_today)
        assert fc['start_balance'] == Decimal('5000.00')
        assert fc['min_balance'] == Decimal('-2000.00')
        assert fc['min_balance_date'] == date(2026, 6, 15)
        assert fc['end_balance'] == Decimal('2000.00')
        assert fc['cash_crunch'] is True
        assert fc['overdue_count'] == 1
        assert fc['overdue_total'] == Decimal('300.00')
        titles = [e['title'] for e in fc['events']]
        assert 'Büyük Kira' in titles
        assert 'Freelance Tahsilat' in titles
        assert any('İnternet' in t for t in titles)
        assert not any('Gizli Borç' in t for t in titles)
        assert not any('Pasif Abonelik' in t for t in titles)
        assert not any('Uygulanmış Maaş' in t for t in titles)


def test_reports_and_api_forecast(app, client):
    # Unauthenticated /api/forecast must return 401
    assert client.get('/api/forecast').status_code == 401

    with app.app_context():
        u = _login(client, 'fc_page_user')
        acc = Account(
            user_id=u.id, name='Banka', type='bank',
            initial_balance=Decimal('1000.00'), current_balance=Decimal('1000.00'),
            is_default=True,
        )
        db.session.add(acc)
        db.session.add(UpcomingPayment(
            user_id=u.id, title='Önümüzdeki Fatura', amount=Decimal('2500.00'),
            due_date=date.today() + timedelta(days=5), status='pending',
            category='Faturalar', direction='payable',
        ))
        db.session.commit()

    resp = client.get('/reports/')
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert '30 Gün Nakit Akışı Tahmini' in body
    assert 'Önümüzdeki Fatura' in body
    assert 'Nakit sıkışıklığı riski' in body

    api_resp = client.get('/api/forecast?days=15')
    assert api_resp.status_code == 200
    data = api_resp.get_json()
    assert data['days'] == 15
    assert data['cash_crunch'] is True
    assert data['end_balance'] == -1500.0
    assert len(data['events']) == 1


def test_transactions_type_filter_quick_chips_and_export(app, client):
    with app.app_context():
        u = _login(client, 'tx_type_user')
        acc = Account(
            user_id=u.id, name='Cüzdan', type='cash',
            initial_balance=Decimal('0.00'), current_balance=Decimal('700.00'),
            is_default=True,
        )
        db.session.add(acc)
        db.session.flush()
        db.session.add_all([
            Transaction(user_id=u.id, account_id=acc.id, type='income', amount=Decimal('1000.00'),
                        category='Maaş', description='GelirSatir', date=date.today()),
            Transaction(user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('300.00'),
                        category='Market', description='GiderSatir', date=date.today()),
        ])
        db.session.commit()

    r_inc = client.get('/transactions/?type=income')
    assert r_inc.status_code == 200
    b_inc = r_inc.get_data(as_text=True)
    assert 'GelirSatir' in b_inc
    assert 'GiderSatir' not in b_inc
    assert 'Sadece Gelirler' in b_inc
    assert 'Bu Ay' in b_inc

    r_exp = client.get('/transactions/?type=expense')
    assert r_exp.status_code == 200
    b_exp = r_exp.get_data(as_text=True)
    assert 'GiderSatir' in b_exp
    assert 'GelirSatir' not in b_exp

    csv_exp = client.get('/transactions/export?type=expense&format=excel')
    assert csv_exp.status_code == 200
    csv_text = csv_exp.get_data(as_text=True)
    assert 'GiderSatir' in csv_text
    assert 'GelirSatir' not in csv_text

    # API type filter parity
    api_exp = client.get('/api/transactions?type=expense')
    assert api_exp.status_code == 200
    items = api_exp.get_json()
    assert len(items) == 1 and items[0]['description'] == 'GiderSatir'


def test_accounts_type_breakdown_and_statement_print(app, client):
    with app.app_context():
        u = _login(client, 'acc_bd_user')
        a1 = Account(user_id=u.id, name='Ziraat', type='bank',
                     initial_balance=Decimal('8000.00'), current_balance=Decimal('8000.00'), is_default=True)
        a2 = Account(user_id=u.id, name='Nakit', type='cash',
                     initial_balance=Decimal('2000.00'), current_balance=Decimal('2000.00'))
        db.session.add_all([a1, a2])
        db.session.commit()
        a1_id, a2_id = a1.id, a2.id

    resp = client.get('/accounts/')
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'Hesap Türüne Göre Dağılım' in body
    assert 'Banka' in body
    assert 'Nakit' in body

    det = client.get(f'/accounts/{a1_id}')
    assert det.status_code == 200
    det_body = det.get_data(as_text=True)
    assert 'Yazdır / PDF' in det_body
    assert f'/transactions/add?account_id={a1_id}' in det_body

    # API PUT is_default=True clears previous default account
    put_r = client.put(f'/api/accounts/{a2_id}', json={'is_default': True})
    assert put_r.status_code == 200
    with app.app_context():
        assert db.session.get(Account, a1_id).is_default is False
        assert db.session.get(Account, a2_id).is_default is True

    # API POST transaction with malformed date returns 400
    bad_tx = client.post('/api/transactions', json={
        'account_id': a1_id, 'type': 'expense', 'amount': 10, 'date': 'not-a-date',
    })
    assert bad_tx.status_code == 400


def test_add_transaction_expense_default_and_mobile_ux_elements(app, client):
    with app.app_context():
        u = _login(client, 'ux_p13_user')
        acc = Account(user_id=u.id, name='Banka', type='bank',
                      initial_balance=Decimal('100.00'), current_balance=Decimal('100.00'), is_default=True)
        db.session.add(acc)
        db.session.commit()

    r_add = client.get('/transactions/add?type=expense')
    assert r_add.status_code == 200
    assert '<option value="expense" selected>' in r_add.get_data(as_text=True)

    r_dash = client.get('/')
    assert r_dash.status_code == 200
    dash_html = r_dash.get_data(as_text=True)
    assert 'data-theme-toggle' in dash_html
    assert 'Hızlı Arama' in dash_html
    assert '/tools/' in dash_html
