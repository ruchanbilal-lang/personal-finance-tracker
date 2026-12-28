"""Tests for Phase 8 features: Account statement detail, Budget previous-month copy
& month picker, Debt installment planner (exact split), and JSON backup round-trip restore."""
import io
from datetime import date, timedelta
from decimal import Decimal

from models import Account, Budget, SavingsGoal, Transaction, UpcomingPayment, User, db
from tests.conftest import make_account, make_transaction


def test_account_detail_statement_and_idor(client, app, user):
    acc = make_account(app, user, name='Ana Ekstre', type='Bank', balance=1000.0)
    make_transaction(app, user, acc, type='income', amount=500.0, category='Maaş', description='Giriş test')
    make_transaction(app, user, acc, type='expense', amount=200.0, category='Market', description='Çıkış test')

    r = client.get(f'/accounts/{acc.id}')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'Ana Ekstre' in html
    assert 'Giriş test' in html
    assert 'Çıkış test' in html
    assert '1.300,00 ₺' in html

    # Another user cannot view this account statement
    with app.app_context():
        other = User(username='other_stmt', email='other_stmt@x.com')
        other.set_password('secret123')
        db.session.add(other)
        db.session.commit()
    co = app.test_client()
    co.post('/login', data={'username': 'other_stmt', 'password': 'secret123'})
    r_other = co.get(f'/accounts/{acc.id}', follow_redirects=False)
    assert r_other.status_code == 302


def test_budget_copy_from_previous_month(client, app, user):
    today = date.today()
    cur_month = today.replace(day=1)
    prev_month = (cur_month - timedelta(days=1)).replace(day=1)
    with app.app_context():
        db.session.add_all([
            Budget(user_id=user.id, category='Market', limit_amount=Decimal('4000.00'), month=prev_month),
            Budget(user_id=user.id, category='Faturalar', limit_amount=Decimal('2500.00'), month=prev_month),
            # Market already exists in current month with different limit (must not be overwritten)
            Budget(user_id=user.id, category='Market', limit_amount=Decimal('5000.00'), month=cur_month),
        ])
        db.session.commit()

    r = client.post('/budgets/copy-previous', data={'month': cur_month.strftime('%Y-%m')}, follow_redirects=False)
    assert r.status_code == 302
    with app.app_context():
        cur_rows = {b.category: b.limit_amount for b in Budget.query.filter_by(user_id=user.id, month=cur_month).all()}
        assert cur_rows == {'Market': Decimal('5000.00'), 'Faturalar': Decimal('2500.00')}


def test_debt_installment_planner_exact_split(client, app, user):
    r = client.post('/debts/add', data={
        'direction': 'payable',
        'title': 'Telefon Taksiti',
        'counterparty': 'Teknosa',
        'amount': '100.00',
        'due_date': '2026-01-31',
        'category': 'Kredi Kartı',
        'installments': '3',
        'amount_mode': 'split_total',
    }, follow_redirects=False)
    assert r.status_code == 302

    with app.app_context():
        rows = UpcomingPayment.query.filter_by(user_id=user.id).order_by(UpcomingPayment.due_date.asc()).all()
        assert len(rows) == 3
        assert [r.title for r in rows] == ['Telefon Taksiti (1/3)', 'Telefon Taksiti (2/3)', 'Telefon Taksiti (3/3)']
        assert [r.due_date for r in rows] == [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)]
        assert [r.amount for r in rows] == [Decimal('33.33'), Decimal('33.33'), Decimal('33.34')]
        assert sum(r.amount for r in rows) == Decimal('100.00')


def test_json_backup_and_restore_round_trip(client, app, user):
    acc = make_account(app, user, name='Ana Kasa', type='Cash', balance=2500.0)
    make_transaction(app, user, acc, type='expense', amount=300.0, category='Market', description='Yedek txn')
    with app.app_context():
        db.session.add_all([
            UpcomingPayment(user_id=user.id, title='Kira', amount=Decimal('10000.00'), due_date=date.today(), category='Kira', is_recurring=True),
            Budget(user_id=user.id, category='Market', limit_amount=Decimal('3000.00'), month=date.today().replace(day=1)),
            SavingsGoal(user_id=user.id, name='Ev Fonu', target_amount=Decimal('100000.00'), current_amount=Decimal('10000.00')),
        ])
        db.session.commit()

    # Export JSON from user A
    backup_bytes = client.get('/profile/export-json').data

    # Create fresh user B and restore A's JSON backup into B's isolated workspace
    with app.app_context():
        bob = User(username='bob_restore', email='bob_restore@x.com')
        bob.set_password('secret123')
        db.session.add(bob)
        db.session.commit()
        bob_id = bob.id

    cb = app.test_client()
    assert cb.post('/login', data={'username': 'bob_restore', 'password': 'secret123'}).status_code == 302
    r_imp = cb.post(
        '/profile/import-json',
        data={'backup_file': (io.BytesIO(backup_bytes), 'yedek.json')},
        content_type='multipart/form-data',
        follow_redirects=False,
    )
    assert r_imp.status_code == 302
    with app.app_context():
        assert Account.query.filter_by(user_id=bob_id).count() == 1
        assert Transaction.query.filter_by(user_id=bob_id).count() == 1
        assert UpcomingPayment.query.filter_by(user_id=bob_id).count() == 1
        assert Budget.query.filter_by(user_id=bob_id).count() == 1
        assert SavingsGoal.query.filter_by(user_id=bob_id).count() == 1


def test_onboarding_banner_empty_account_guard_and_new_apis(client, app, user):
    # New user with 0 accounts sees onboarding banner on Dashboard & guard on /transactions/add
    dash_html = client.get('/').get_data(as_text=True)
    assert 'İlk Hesabını Ekle' in dash_html

    add_html = client.get('/transactions/add').get_data(as_text=True)
    assert 'Önce bir hesap oluşturmalısınız' in add_html

    # Goals & Summary JSON APIs (full CRUD)
    r_g = client.post('/api/goals', json={
        'name': 'API Hedef', 'target_amount': 3000, 'current_amount': 500, 'category': 'Yatırım',
    })
    assert r_g.status_code == 201
    gid = r_g.get_json()['id']
    goals = client.get('/api/goals').get_json()
    assert len(goals) == 1 and goals[0]['name'] == 'API Hedef'

    r_up = client.put(f'/api/goals/{gid}', json={'current_amount': 1250, 'name': 'API Hedef v2'})
    assert r_up.status_code == 200
    assert r_up.get_json()['current_amount'] == 1250.0

    r_del = client.delete(f'/api/goals/{gid}')
    assert r_del.status_code == 200
    assert client.get('/api/goals').get_json() == []

    acc = make_account(app, user, name='API Bank', balance=2000.0)
    make_transaction(app, user, acc, type='income', amount=5000.0, category='Maaş')
    make_transaction(app, user, acc, type='expense', amount=1000.0, category='Kira')
    summary = client.get('/api/summary').get_json()
    assert summary['total_balance'] == 6000.0
    assert summary['month_income'] == 5000.0
    assert summary['month_expense'] == 1000.0
    assert summary['month_net'] == 4000.0

    # Custom 400 error page renders on missing CSRF for HTML POST
    app.config['WTF_CSRF_ENABLED'] = True
    try:
        r_400 = client.post('/accounts/add', data={'name': 'X', 'type': 'Cash'})
        assert r_400.status_code == 400
        assert 'İstek doğrulanamadı' in r_400.get_data(as_text=True)
    finally:
        app.config['WTF_CSRF_ENABLED'] = False

