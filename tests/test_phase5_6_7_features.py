"""Tests for Phase 5-7 features: Recurring payments & clone-next, Savings Goals,
Annual Reports, Turkish percentage grammar, JSON backup export, and CSV bulk import."""
import io
import json
from datetime import date
from decimal import Decimal

from models import Account, Budget, SavingsGoal, Transaction, UpcomingPayment, User, db
from routes.dashboard import _tr_pct_acc, _tr_pct_poss
from routes.payments import _add_one_month
from tests.conftest import make_account, make_transaction


def test_recurring_payment_creates_next_month_and_clamps_month_end(client, app, user):
    assert _add_one_month(date(2026, 1, 31)) == date(2026, 2, 28)
    assert _add_one_month(date(2026, 12, 15)) == date(2027, 1, 15)

    acc = make_account(app, user, name='Ana Banka', balance=2000.0)
    r_add = client.post('/payments/add', data={
        'title': 'Kira', 'counterparty': 'Ev Sahibi', 'amount': '500.00',
        'due_date': '2026-01-31', 'category': 'Kira', 'is_recurring': '1',
    }, follow_redirects=False)
    assert r_add.status_code == 302

    with app.app_context():
        p = UpcomingPayment.query.filter_by(user_id=user.id, title='Kira').first()
        assert p.is_recurring is True
        p_id = p.id

    # Mark paid -> auto-creates Feb 28 recurring entry
    r_pay = client.post(f'/payments/pay/{p_id}', data={'account_id': str(acc.id)})
    assert r_pay.status_code == 302
    with app.app_context():
        all_rent = UpcomingPayment.query.filter_by(user_id=user.id, title='Kira').order_by(UpcomingPayment.due_date.asc()).all()
        assert len(all_rent) == 2
        assert all_rent[0].status == 'paid'
        assert all_rent[1].status == 'pending'
        assert all_rent[1].due_date == date(2026, 2, 28)
        assert all_rent[1].is_recurring is True
        assert db.session.get(Account, acc.id).current_balance == Decimal('1500.00')

    # Clone-next manual button works too
    r_clone = client.post(f'/payments/clone-next/{all_rent[1].id}')
    assert r_clone.status_code == 302
    with app.app_context():
        assert UpcomingPayment.query.filter_by(user_id=user.id, title='Kira').count() == 3


def test_savings_goals_crud_contribute_and_dashboard_summary(client, app, user):
    acc = make_account(app, user, name='Vadesiz', balance=5000.0)

    assert client.post('/goals/add', data={
        'name': 'Acil Durum Fonu', 'category': 'Acil Durum',
        'target_amount': '1000.00', 'current_amount': '400.00',
        'target_date': '2027-06-01',
    }).status_code == 302

    with app.app_context():
        g = SavingsGoal.query.filter_by(user_id=user.id).first()
        assert g is not None and g.current_amount == Decimal('400.00')
        g_id = g.id

    # Contribute 600 from account -> reaches 1000 (completed) and deducts account
    assert client.post(f'/goals/contribute/{g_id}', data={
        'amount': '600.00', 'account_id': str(acc.id),
    }).status_code == 302
    with app.app_context():
        g2 = db.session.get(SavingsGoal, g_id)
        assert g2.current_amount == Decimal('1000.00')
        assert db.session.get(Account, acc.id).current_balance == Decimal('4400.00')
        assert Transaction.query.filter_by(user_id=user.id, category='Birikim').count() == 1

    goals_html = client.get('/goals/').get_data(as_text=True)
    assert 'Tamamlandı' in goals_html

    dash_html = client.get('/').get_data(as_text=True)
    assert 'Acil Durum Fonu' in dash_html

    # Edit & Delete
    assert client.post(f'/goals/edit/{g_id}', data={
        'name': 'Acil Fon v2', 'category': 'Acil Durum',
        'target_amount': '2000.00', 'current_amount': '1000.00',
    }).status_code == 302
    assert 'Acil Fon v2' in client.get('/goals/').get_data(as_text=True)
    assert client.post(f'/goals/delete/{g_id}').status_code == 302
    with app.app_context():
        assert SavingsGoal.query.filter_by(user_id=user.id).count() == 0


def test_annual_reports_and_turkish_percentage_grammar(client, app, user):
    assert _tr_pct_acc(52) == "%52'sini"
    assert _tr_pct_acc(60) == "%60'ını"
    assert _tr_pct_acc(80) == "%80'ini"
    assert _tr_pct_acc(100) == "%100'ünü"
    assert _tr_pct_poss(71) == "%71'i"
    assert _tr_pct_poss(52) == "%52'si"

    acc = make_account(app, user, name='Banka', balance=10000.0)
    today = date.today()
    make_transaction(app, user, acc, type='income', amount=20000.0, category='Maaş', date=date(today.year, 3, 1))
    make_transaction(app, user, acc, type='expense', amount=5000.0, category='Kira', date=date(today.year, 3, 5))

    r = client.get(f'/reports/?year={today.year}')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert '20.000,00 ₺' in html
    assert '5.000,00 ₺' in html
    assert '15.000,00 ₺' in html
    assert '%75,0' in html
    assert client.get('/reports/?year=bad').status_code == 200


def test_profile_json_backup_contains_all_data_and_no_secrets(client, app, user):
    acc = make_account(app, user, name='Yedek Hesap', balance=1234.56)
    make_transaction(app, user, acc, type='expense', amount=100.0, category='Market')
    with app.app_context():
        db.session.add(SavingsGoal(user_id=user.id, name='Tatil', target_amount=Decimal('5000.00')))
        db.session.add(Budget(user_id=user.id, category='Market', limit_amount=Decimal('2000.00'), month=date.today().replace(day=1)))
        db.session.commit()

    r = client.get('/profile/export-json')
    assert r.status_code == 200
    raw = r.get_data(as_text=True)
    assert 'password_hash' not in raw
    assert 'password_reset_token' not in raw
    data = json.loads(raw)
    assert data['user']['username'] == user.username
    assert len(data['accounts']) == 1
    assert len(data['transactions']) == 1
    assert len(data['savings_goals']) == 1
    assert len(data['budgets']) == 1


def test_csv_bulk_import_turkish_excel_format_and_idor_protection(client, app, user):
    acc = make_account(app, user, name='İmport Bank', balance=1000.0)
    csv_content = (
        '\ufeffTarih;Tür;Tutar;Kategori;Açıklama;Kişi\n'
        '28.12.2026;Gider;450,50;Market;Migros alışverişi;\n'
        '25.12.2026;Gelir;1.250,00;Freelance;Proje ödemesi;Ali\n'
        '24.12.2026;;-100,00;Ulaşım;Taksi;\n'
        '23.12.2026;Gider;gecersiz;Hata;Atlanmalı;\n'
    ).encode('utf-8')

    r = client.post(
        '/transactions/import',
        data={'account_id': str(acc.id), 'csv_file': (io.BytesIO(csv_content), 'ekstre.csv')},
        content_type='multipart/form-data',
        follow_redirects=False,
    )
    assert r.status_code == 302
    with app.app_context():
        # 1000 - 450.50 + 1250.00 - 100.00 = 1699.50
        assert db.session.get(Account, acc.id).current_balance == Decimal('1699.50')
        assert Transaction.query.filter_by(user_id=user.id).count() == 3

    # IDOR: another user cannot import into user A's account
    with app.app_context():
        eve = User(username='eve_imp', email='eve_imp@x.com')
        eve.set_password('secret123')
        db.session.add(eve)
        db.session.commit()
    ce = app.test_client()
    ce.post('/login', data={'username': 'eve_imp', 'password': 'secret123'})
    r_idor = ce.post(
        '/transactions/import',
        data={'account_id': str(acc.id), 'csv_file': (io.BytesIO(csv_content), 'ekstre.csv')},
        content_type='multipart/form-data',
    )
    assert r_idor.status_code == 403
