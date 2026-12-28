"""Security hardening & regression tests for all audited vulnerabilities and bugs."""
import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app import create_app
from models import Account, PromoDeal, Transaction, UpcomingPayment, User, db
from services import refresh_jobs
from services.sms_parser import _to_float, parse_bank_sms
from tests.conftest import make_account, make_transaction


def test_api_health_is_public_200(app):
    """Docker HEALTHCHECK calls /api/health without a login cookie."""
    anon = app.test_client()
    r = anon.get('/api/health')
    assert r.status_code == 200
    assert r.get_json() == {'status': 'ok'}


def test_forgot_password_does_not_leak_token_in_html(client, user, app):
    """Reset token must NEVER be rendered in the HTML response by default."""
    r = client.post('/forgot-password', data={'email': user.email})
    assert r.status_code == 200
    with app.app_context():
        u = db.session.get(User, user.id)
        token = u.password_reset_token
    assert token is not None
    assert token not in r.get_data(as_text=True)


def test_reset_password_rejects_expired_token(client, user, app):
    client.post('/forgot-password', data={'email': user.email})
    with app.app_context():
        u = db.session.get(User, user.id)
        token = u.password_reset_token
        u.password_reset_sent_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=2)
        db.session.commit()

    r = client.post(
        f'/reset-password/{token}',
        data={'password': 'newpassword', 'confirm': 'newpassword'},
        follow_redirects=False,
    )
    assert r.status_code == 302
    assert '/forgot-password' in r.headers['Location']
    with app.app_context():
        u = db.session.get(User, user.id)
        assert u.password_reset_token is None
        assert u.check_password('secret123')  # unchanged


def test_login_blocks_open_redirect(app, user):
    for bad_next in ('https://evil.example/phish', '//evil.example/phish', '/\\evil.example'):
        c = app.test_client()
        r = c.post(
            f'/login?next={bad_next}',
            data={'username': user.username, 'password': 'secret123'},
            follow_redirects=False,
        )
        assert r.status_code == 302
        assert 'evil.example' not in r.headers['Location']
        assert r.headers['Location'].endswith('/')

    # Safe relative path is allowed.
    c_ok = app.test_client()
    r_ok = c_ok.post(
        '/login?next=/accounts/',
        data={'username': user.username, 'password': 'secret123'},
        follow_redirects=False,
    )
    assert r_ok.status_code == 302
    assert r_ok.headers['Location'].endswith('/accounts/')


def test_logged_in_register_post_returns_403_json(client, user):
    """Previously raised NameError (500) because jsonify was not imported."""
    r = client.post('/register', data={'username': 'x', 'email': 'x@x.com', 'password': 'secret'})
    assert r.status_code == 403
    assert 'error' in r.get_json()


def test_csrf_protection_blocks_missing_token_and_accepts_valid_token(app, user):
    app.config['WTF_CSRF_ENABLED'] = True
    try:
        c = app.test_client()
        # Missing CSRF on login POST -> 400
        r_bad = c.post('/login', data={'username': user.username, 'password': 'secret123'})
        assert r_bad.status_code == 400

        # Fetch login page to obtain session-bound CSRF token
        page = c.get('/login').get_data(as_text=True)
        m = re.search(r'name="csrf_token"\s+value="([^"]+)"', page)
        assert m, 'login form must include csrf_token'
        token = m.group(1)

        r_ok = c.post(
            '/login',
            data={'username': user.username, 'password': 'secret123', 'csrf_token': token},
            follow_redirects=False,
        )
        assert r_ok.status_code == 302
    finally:
        app.config['WTF_CSRF_ENABLED'] = False


def test_production_rejects_default_secret_key(monkeypatch):
    monkeypatch.setenv('FLASK_ENV', 'production')
    monkeypatch.delenv('FPU_SECRET_KEY', raising=False)
    with pytest.raises(RuntimeError, match='FPU_SECRET_KEY'):
        create_app(database_uri='sqlite:///:memory:')


def test_idor_blocked_on_form_add_transaction(app, user):
    """User B must not be able to attach a transaction to User A's account."""
    acc_a = make_account(app, user, name='Secret Bank A', balance=500.0)
    with app.app_context():
        bob = User(username='bob_idor', email='bob_idor@x.com')
        bob.set_password('secret123')
        db.session.add(bob)
        db.session.commit()
        bob_id = bob.id

    cb = app.test_client()
    assert cb.post('/login', data={'username': 'bob_idor', 'password': 'secret123'}).status_code == 302
    r = cb.post('/transactions/add', data={
        'account_id': str(acc_a.id),
        'type': 'expense',
        'amount': '100',
        'category': 'Market',
        'date': '2026-01-01',
    })
    assert r.status_code == 403
    with app.app_context():
        assert Transaction.query.filter_by(user_id=bob_id).count() == 0
        assert db.session.get(Account, acc_a.id).current_balance == 500.0


def test_state_changing_routes_reject_get(client, app, user):
    acc = make_account(app, user, name='Cash', balance=200.0)
    txn = make_transaction(app, user, acc, amount=20.0)
    with app.app_context():
        p = UpcomingPayment(user_id=user.id, title='Bill', amount=30.0,
                            due_date=date.today(), category='Bills')
        d = UpcomingPayment(user_id=user.id, title='Loan', amount=40.0,
                            due_date=date.today(), category='Borç')
        db.session.add_all([p, d])
        db.session.commit()
        p_id, d_id = p.id, d.id

    assert client.get(f'/transactions/delete/{txn.id}').status_code == 405
    assert client.get(f'/payments/pay/{p_id}').status_code == 405
    assert client.get(f'/debts/pay/{d_id}').status_code == 405


def test_double_pay_prevented_and_uses_default_account(client, app, user):
    acc1 = make_account(app, user, name='Secondary', balance=500.0)
    acc2 = make_account(app, user, name='Primary', balance=500.0)
    with app.app_context():
        a2 = db.session.get(Account, acc2.id)
        a2.is_default = True
        p = UpcomingPayment(user_id=user.id, title='Elektrik', amount=120.0,
                            due_date=date.today(), category='Bills')
        db.session.add(p)
        db.session.commit()
        p_id = p.id

    r1 = client.post(f'/payments/pay/{p_id}', follow_redirects=False)
    r2 = client.post(f'/payments/pay/{p_id}', follow_redirects=False)
    assert r1.status_code == 302 and r2.status_code == 302

    with app.app_context():
        assert db.session.get(Account, acc1.id).current_balance == 500.0
        assert db.session.get(Account, acc2.id).current_balance == 380.0
        assert Transaction.query.filter_by(user_id=user.id).count() == 1


def test_turkish_debt_categories_listed(client, app, user):
    r_add = client.post('/debts/add', data={
        'title': 'Kredi Taksiti',
        'amount': '1500',
        'due_date': date.today().isoformat(),
        'category': 'Kredi',
    }, follow_redirects=False)
    assert r_add.status_code == 302
    assert 'Kredi Taksiti' in client.get('/debts/').get_data(as_text=True)
    api_debts = client.get('/api/debts').get_json()
    assert any(d['title'] == 'Kredi Taksiti' for d in api_debts)


def test_csv_export_neutralizes_formula_injection(client, app, user):
    acc = make_account(app, user, name='Bank', balance=500.0)
    make_transaction(app, user, acc, amount=10.0, category='Market',
                     description="=CMD|' /C calc'!A0")
    r_api = client.get('/api/export/csv')
    r_web = client.get('/transactions/export')
    assert r_api.status_code == 200 and r_web.status_code == 200
    assert "'=CMD" in r_api.get_data(as_text=True)
    assert "'=CMD" in r_web.get_data(as_text=True)


def test_api_rejects_nan_negative_and_bad_account_filter(client, app, user):
    acc = make_account(app, user, name='Cash', balance=100.0)
    assert client.get('/api/transactions?account_id=abc').status_code == 400
    assert client.get('/api/export/csv?account_id=abc').status_code == 400
    assert client.post('/api/transactions', json={
        'account_id': acc.id, 'type': 'expense', 'amount': -10,
    }).status_code == 400
    assert client.post('/api/transactions', json={
        'account_id': acc.id, 'type': 'expense', 'amount': 'nan',
    }).status_code == 400


def test_refresh_jobs_enters_app_context_for_db_writes(client, app, user):
    """Background thread must have Flask app_context so PromoDeal writes succeed."""
    refresh_jobs.reset_for_tests()

    def _scrape_writing_to_db():
        deal = PromoDeal(market='BIM', product='Context Test 1L', price=49.90)
        db.session.add(deal)
        db.session.commit()
        return {'BIM': 1, 'A101': 0, 'SOK': 0, 'MIGROS': 0}

    try:
        with patch('services.refresh_jobs.scrape_all_markets', side_effect=_scrape_writing_to_db):
            r = client.post('/api/discounts/refresh')
            assert r.status_code == 202
            for _ in range(50):
                job = client.get('/api/discounts/refresh/status').get_json()
                if job['status'] != 'running':
                    break
                time.sleep(0.05)
        assert job['status'] == 'ok', job
        with app.app_context():
            assert PromoDeal.query.filter_by(product='Context Test 1L').count() == 1
    finally:
        refresh_jobs.reset_for_tests()


def test_sms_parser_decimal_dot_and_card_last4_not_confused_for_amount():
    assert _to_float('12.50') == 12.5
    assert _to_float('1.500') == 1500.0
    assert _to_float('1.234,56') == 1234.56
    parsed = parse_bank_sms('Ziraat Bankası 4321 nolu kartınızdan 150,00 TL harcama yapılmıştır.')
    assert parsed['amount'] == 150.0


def test_dashboard_shows_overdue_and_tomorrow_due_soon(client, app, user):
    with app.app_context():
        p1 = UpcomingPayment(user_id=user.id, title='Yarınki Fatura', amount=80.0,
                             due_date=date.today() + timedelta(days=1), category='Bills')
        p2 = UpcomingPayment(user_id=user.id, title='Gecikmiş Fatura', amount=90.0,
                             due_date=date.today() - timedelta(days=2), category='Bills')
        db.session.add_all([p1, p2])
        db.session.commit()
    html = client.get('/').get_data(as_text=True)
    assert 'Yarınki Fatura' in html
    assert 'Gecikmiş Fatura' in html


def test_decimal_money_precision_no_float_drift(client, app, user):
    """0.10 + 0.20 must equal exact Decimal('0.30'), never 0.30000000000000004."""
    from decimal import Decimal
    acc = make_account(app, user, name='Kurush', balance=Decimal('0.00'))
    for val in ('0.10', '0.20'):
        r = client.post('/api/transactions', json={
            'account_id': acc.id, 'type': 'income', 'amount': val, 'category': 'Test',
        })
        assert r.status_code == 201
    with app.app_context():
        fresh = db.session.get(Account, acc.id)
        assert isinstance(fresh.current_balance, Decimal)
        assert fresh.current_balance == Decimal('0.30')


def test_excel_export_has_utf8_bom_and_semicolon_delimiter(client, app, user):
    acc = make_account(app, user, name='Ziraat Bankası', balance=1000.0)
    make_transaction(app, user, acc, type='expense', amount=125.50,
                     category='Faturalar', description='Elektrik faturası')
    r = client.get('/transactions/export?format=excel')
    assert r.status_code == 200
    assert r.data.startswith(b'\xef\xbb\xbf')
    text = r.data.decode('utf-8-sig')
    assert 'Hesap;Tür;Tutar (₺)' in text
    assert 'Ziraat Bankası;Gider;125,50;Faturalar' in text


def test_turkish_labels_overdue_badge_and_valid_svg_icon(client, app, user):
    acc = make_account(app, user, name='Cüzdan', type='Cash', balance=-250.0)
    make_transaction(app, user, acc, type='expense', amount=50.0, category='Market')
    with app.app_context():
        overdue = UpcomingPayment(
            user_id=user.id, title='Geciken Kira', amount=5000.0,
            due_date=date.today() - timedelta(days=3), status='pending', category='Kira',
        )
        db.session.add(overdue)
        db.session.commit()

    acc_html = client.get('/accounts/').get_data(as_text=True)
    assert 'Nakit' in acc_html
    assert 'text-red-400' in acc_html

    txn_html = client.get('/transactions/').get_data(as_text=True)
    assert 'Gider' in txn_html
    assert '>None<' not in txn_html

    pay_html = client.get('/payments/').get_data(as_text=True)
    assert 'Gecikmiş' in pay_html

    icon_r = client.get('/static/icon.svg')
    assert icon_r.status_code == 200
    assert b'<svg' in icon_r.data and b'<!DOCTYPE html>' not in icon_r.data


