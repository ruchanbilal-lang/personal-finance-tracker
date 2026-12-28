"""Tests for Phase 26: Account running-balance Excel statement CSV export & tenant isolation."""
from datetime import date, timedelta
from decimal import Decimal
from models import Account, Transaction, User, db


def _login(client, username, password='Password123'):
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, email=f'{username}@example.com')
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return user


def test_account_statement_csv_export_with_running_balance_and_formula_guard(app, client):
    with app.app_context():
        u = _login(client, 'p26_owner')
        acc = Account(
            user_id=u.id, name='Bonus Kart', type='CreditCard',
            initial_balance=Decimal('0.00'), current_balance=Decimal('-750.00'),
            credit_limit=Decimal('10000.00'),
        )
        db.session.add(acc)
        db.session.flush()
        today = date.today()
        # Day 1: -1000 -> bal -1000; Day 2: +250 -> bal -750
        db.session.add_all([
            Transaction(user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('1000.00'),
                        category='Market', description='=HYPERLINK("http://evil")', date=today - timedelta(days=1)),
            Transaction(user_id=u.id, account_id=acc.id, type='income', amount=Decimal('250.00'),
                        category='İade', description='Kısmi iade', date=today),
        ])
        db.session.commit()
        acc_id = acc.id

    r = client.get(f'/accounts/{acc_id}/statement.csv')
    assert r.status_code == 200
    assert 'text/csv' in r.content_type
    assert 'attachment;' in r.headers.get('Content-Disposition', '')
    text = r.get_data(as_text=True)
    assert text.startswith('\ufeffTarih;Tür;Kategori;Açıklama;Tutar (TL);Bakiye (TL)')
    # Running balances: latest row -750,00; prior row -1000,00
    assert '250,00;-750,00' in text
    assert '-1000,00;-1000,00' in text
    # Formula injection neutralized with leading apostrophe
    assert "';=HYPERLINK" not in text
    assert "'=HYPERLINK" in text


def test_account_statement_csv_tenant_isolation(app, client):
    with app.app_context():
        owner = User(username='p26_victim', email='p26_victim@example.com')
        owner.set_password('Password123')
        db.session.add(owner)
        db.session.flush()
        acc = Account(user_id=owner.id, name='Gizli Hesap', type='Bank',
                      initial_balance=Decimal('500.00'), current_balance=Decimal('500.00'))
        db.session.add(acc)
        db.session.commit()
        victim_acc_id = acc.id

        _login(client, 'p26_attacker')

    r = client.get(f'/accounts/{victim_acc_id}/statement.csv')
    assert r.status_code == 302
    assert 'Gizli Hesap' not in r.get_data(as_text=True)


def test_privacy_mode_controls_present_for_authenticated_user(app, client):
    with app.app_context():
        _login(client, 'p26_privacy')
    r = client.get('/')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'data-privacy-toggle' in html
    assert 'window.togglePrivacy' in html
    assert 'fpu_privacy' in html

