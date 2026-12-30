"""Permanent QA & Security Invariant tests + Phase 22 feature tests (goal withdraw, card payoff shortcut, recurring skip)."""
import pathlib
import re
from datetime import date
from decimal import Decimal
from models import Account, RecurringTransaction, SavingsGoal, Transaction, User, db


def _login(client, username='p22user', password='Password123'):
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, email=f'{username}@example.com')
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return user


def test_qa_invariant_all_post_forms_have_csrf_and_zero_xss_sinks():
    root = pathlib.Path(__file__).resolve().parent.parent / 'templates'
    missing_csrf = []
    dangerous_sinks = []
    for f in sorted(root.rglob('*.html')):
        txt = f.read_text(encoding='utf-8')
        for m in re.finditer(r'<form[^>]*method\s*=\s*["\']post["\'][^>]*>(.*?)</form>', txt, re.I | re.S):
            if 'csrf_token' not in m.group(1):
                missing_csrf.append(f.name)
        for pat in (r'\|\s*safe\b', r'\.innerHTML\s*=', r'\.outerHTML\s*=', r'document\.write\s*\('):
            if re.search(pat, txt):
                dangerous_sinks.append((f.name, pat))
    assert missing_csrf == [], f'POST forms missing CSRF token: {missing_csrf}'
    assert dangerous_sinks == [], f'Dangerous XSS sinks found: {dangerous_sinks}'


def test_qa_invariant_all_authenticated_static_get_routes_return_200(app, client):
    with app.app_context():
        u = _login(client, 'smoke_all_routes')
        acc = Account(user_id=u.id, name='Banka', type='Bank',
                      initial_balance=Decimal('1000.00'), current_balance=Decimal('1000.00'), is_default=True)
        db.session.add(acc)
        db.session.commit()

    static_routes = [
        '/', '/accounts/', '/accounts/add', '/accounts/transfer',
        '/transactions/', '/transactions/add', '/transactions/import', '/transactions/import-template',
        '/payments/', '/payments/add',
        '/debts/', '/debts/add',
        '/budgets/', '/budgets/add',
        '/categories/',
        '/calendar/',
        '/goals/', '/goals/add',
        '/assets/', '/assets/add',
        '/recurring/', '/recurring/add',
        '/reports/', '/reports/export', '/tools/', '/discounts', '/receipts', '/automation/', '/privacy', '/kvkk', '/profile/',
        '/manifest.json', '/sw.js', '/api/health',
    ]
    for path in static_routes:
        resp = client.get(path)
        assert resp.status_code == 200, f'{path} returned {resp.status_code}'


def test_goal_withdraw_card_payoff_shortcut_and_recurring_skip(app, client):
    with app.app_context():
        u = _login(client, 'p22_flows')
        uid = u.id
        other = User(username='p22_other', email='p22_other@example.com')
        other.set_password('Password123')
        db.session.add(other)
        db.session.flush()

        bank = Account(user_id=uid, name='Ziraat', type='Bank', is_default=True,
                       initial_balance=Decimal('20000.00'), current_balance=Decimal('20000.00'))
        card = Account(user_id=uid, name='Bonus', type='CreditCard',
                       initial_balance=Decimal('-3500.00'), current_balance=Decimal('-3500.00'),
                       credit_limit=Decimal('20000.00'))
        goal = SavingsGoal(user_id=uid, name='Acil Fon', target_amount=Decimal('50000.00'),
                           current_amount=Decimal('10000.00'))
        other_goal = SavingsGoal(user_id=other.id, name='Other Fon', target_amount=Decimal('5000.00'),
                                 current_amount=Decimal('2000.00'))
        rec = RecurringTransaction(user_id=uid, account_id=1, name='Spor Salonu', type='expense',
                                   amount=Decimal('1200.00'), category='Sağlık',
                                   day_of_month=15, next_run_date=date(2026, 6, 15), active=True)
        db.session.add_all([bank, card, goal, other_goal])
        db.session.flush()
        rec.account_id = bank.id
        db.session.add(rec)
        db.session.commit()
        bank_id, card_id, goal_id, other_goal_id, rec_id = bank.id, card.id, goal.id, other_goal.id, rec.id

    # 1. Credit card detail page shows 1-click payoff shortcut link
    r_det = client.get(f'/accounts/{card_id}')
    assert r_det.status_code == 200
    assert 'Kart Borcunu Öde' in r_det.get_data(as_text=True)
    assert f'to_account_id={card_id}' in r_det.get_data(as_text=True)

    # Transfer page pre-fills amount & target account
    r_tr = client.get(f'/accounts/transfer?to_account_id={card_id}&amount=3500.00&description=Kart')
    assert r_tr.status_code == 200
    assert 'value="3500.00"' in r_tr.get_data(as_text=True)

    # 2. Goal withdraw credits bank account & rejects over-withdrawal + cross-tenant withdrawal
    client.post(f'/goals/withdraw/{goal_id}', data={'amount': '99999', 'account_id': str(bank_id)})
    client.post(f'/goals/withdraw/{other_goal_id}', data={'amount': '500'})
    client.post(f'/goals/withdraw/{goal_id}', data={'amount': '2500', 'account_id': str(bank_id)})
    with app.app_context():
        assert db.session.get(SavingsGoal, goal_id).current_amount == Decimal('7500.00')
        assert db.session.get(SavingsGoal, other_goal_id).current_amount == Decimal('2000.00')
        assert db.session.get(Account, bank_id).current_balance == Decimal('22500.00')
        assert Transaction.query.filter_by(user_id=uid, category='Birikim İadesi').count() == 1

    # 3. Recurring skip advances next_run_date by 1 month without creating transaction
    tx_before = 0
    with app.app_context():
        tx_before = Transaction.query.filter_by(user_id=uid).count()
    client.post(f'/recurring/skip/{rec_id}')
    with app.app_context():
        assert db.session.get(RecurringTransaction, rec_id).next_run_date == date(2026, 7, 15)
        assert Transaction.query.filter_by(user_id=uid).count() == tx_before
