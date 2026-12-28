"""Tests for Phase 24: Annual report Excel export (/reports/export) & 1-click transaction repeat pre-fill."""
from datetime import date
from decimal import Decimal
from models import Account, Transaction, User, db


def _login(client, username='p24user', password='Password123'):
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, email=f'{username}@example.com')
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return user


def test_annual_report_excel_export_and_csv_formula_safety(app, client):
    with app.app_context():
        u = _login(client, 'rep_exp_p24')
        acc = Account(user_id=u.id, name='Banka', type='Bank',
                      initial_balance=Decimal('0.00'), current_balance=Decimal('30000.00'), is_default=True)
        db.session.add(acc)
        db.session.flush()
        y = date.today().year
        db.session.add_all([
            Transaction(user_id=u.id, account_id=acc.id, type='income', amount=Decimal('40000.00'),
                        category='Maaş', description='Maaş', date=date(y, 1, 5)),
            Transaction(user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('10000.00'),
                        category='=CMD()Market', description='Gider', date=date(y, 1, 10)),
            # Transfer must be excluded from annual Excel income/expense totals
            Transaction(user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('5000.00'),
                        category='Transfer', description='Transfer', date=date(y, 1, 12)),
        ])
        db.session.commit()

    resp = client.get(f'/reports/export?year={y}')
    assert resp.status_code == 200
    text = resp.get_data(as_text=True)
    assert text.startswith('\ufeff')
    assert '40000,00;10000,00;30000,00' in text
    assert "'=CMD()Market" in text
    assert 'Transfer' not in text


def test_transaction_repeat_prefills_add_form(app, client):
    with app.app_context():
        u = _login(client, 'rep_tx_p24')
        acc = Account(user_id=u.id, name='Cüzdan', type='Cash',
                      initial_balance=Decimal('1000.00'), current_balance=Decimal('850.00'), is_default=True)
        db.session.add(acc)
        db.session.flush()
        db.session.add(Transaction(
            user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('150.00'),
            category='Kahve', description='Sabah kahvesi', person_name='Kafe', date=date.today(),
        ))
        db.session.commit()
        acc_id = acc.id

    r_list = client.get('/transactions/')
    assert r_list.status_code == 200
    assert 'Benzerini bugünkü tarihle tekrar ekle' in r_list.get_data(as_text=True)

    r_add = client.get(
        f'/transactions/add?account_id={acc_id}&type=expense&amount=150.00&category=Kahve&description=Sabah+kahvesi&person_name=Kafe'
    )
    assert r_add.status_code == 200
    html = r_add.get_data(as_text=True)
    assert 'value="150.00"' in html
    assert 'value="Kahve"' in html
    assert 'Sabah kahvesi' in html
    assert 'value="Kafe"' in html
