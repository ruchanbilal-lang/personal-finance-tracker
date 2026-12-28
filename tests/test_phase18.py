"""Tests for Phase 18: Credit Card limit & utilization tracking + Category Management (rename, merge, standardize, tenant isolation)."""
import io
import json
from datetime import date
from decimal import Decimal
from models import Account, Budget, RecurringTransaction, Transaction, UpcomingPayment, User, db


def _login(client, username='p18user', password='Password123'):
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, email=f'{username}@example.com')
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return user


def test_credit_card_limit_crud_utilization_api_and_json_backup(app, client):
    with app.app_context():
        u = _login(client, 'cc_p18')
        uid = u.id

    # Create credit card account with 50,000 limit and -10,000 balance (20% used)
    r = client.post('/accounts/add', data={
        'name': 'Bonus Kart', 'type': 'CreditCard',
        'initial_balance': '-10000', 'credit_limit': '50000',
    })
    assert r.status_code == 302

    with app.app_context():
        acc = Account.query.filter_by(user_id=uid, name='Bonus Kart').first()
        assert acc is not None
        assert acc.credit_limit == Decimal('50000.00')
        acc_id = acc.id

    # List page & detail page display limit utilization
    r_list = client.get('/accounts/')
    assert r_list.status_code == 200
    body = r_list.get_data(as_text=True)
    assert '10.000,00 ₺' in body
    assert '50.000,00 ₺' in body
    assert '40.000,00 ₺' in body

    r_det = client.get(f'/accounts/{acc_id}')
    assert r_det.status_code == 200
    assert 'Kart Limiti Kullanımı' in r_det.get_data(as_text=True)

    # API exposes and updates credit_limit
    api_list = client.get('/api/accounts').get_json()
    assert api_list[0]['credit_limit'] == 50000.0
    api_put = client.put(f'/api/accounts/{acc_id}', json={'credit_limit': 60000})
    assert api_put.status_code == 200
    assert api_put.get_json()['credit_limit'] == 60000.0

    # JSON export preserves credit_limit and import restores it
    exp_bytes = client.get('/profile/export-json').data
    exported = json.loads(exp_bytes.decode('utf-8'))
    assert exported['accounts'][0]['credit_limit'] == '60000.00'

    # Restore into a fresh second user
    client.get('/logout')
    with app.app_context():
        u2 = _login(client, 'cc_p18_restore')
        u2_id = u2.id
    r_imp = client.post(
        '/profile/import-json',
        data={'backup_file': (io.BytesIO(exp_bytes), 'backup.json')},
        content_type='multipart/form-data',
    )
    assert r_imp.status_code == 302
    with app.app_context():
        restored = Account.query.filter_by(user_id=u2_id, name='Bonus Kart').first()
        assert restored is not None
        assert restored.credit_limit == Decimal('60000.00')


def test_category_rename_merge_budgets_standardize_and_tenant_isolation(app, client):
    with app.app_context():
        u = _login(client, 'cat_owner')
        uid = u.id
        other = User(username='cat_other', email='cat_other@example.com')
        other.set_password('Password123')
        db.session.add(other)
        db.session.flush()
        other_id = other.id

        a1 = Account(user_id=uid, name='Banka', type='Bank',
                     initial_balance=Decimal('5000.00'), current_balance=Decimal('5000.00'), is_default=True)
        a2 = Account(user_id=other_id, name='OtherB', type='Bank',
                     initial_balance=Decimal('5000.00'), current_balance=Decimal('5000.00'), is_default=True)
        db.session.add_all([a1, a2])
        db.session.flush()

        m = date(2026, 6, 1)
        db.session.add_all([
            Transaction(user_id=uid, account_id=a1.id, type='expense', amount=Decimal('300.00'),
                        category='Bills', description='Elektrik', date=m),
            Transaction(user_id=uid, account_id=a1.id, type='expense', amount=Decimal('200.00'),
                        category='Faturalar', description='Su', date=m),
            Transaction(user_id=uid, account_id=a1.id, type='expense', amount=Decimal('150.00'),
                        category='Fuel', description='Benzin', date=m),
            # Both Bills & Faturalar budgets in same month -> must SUM on merge without duplicate!
            Budget(user_id=uid, category='Bills', limit_amount=Decimal('1000.00'), month=m),
            Budget(user_id=uid, category='Faturalar', limit_amount=Decimal('2000.00'), month=m),
            UpcomingPayment(user_id=uid, title='İnternet', amount=Decimal('400.00'),
                            due_date=m, status='pending', category='Bills'),
            RecurringTransaction(user_id=uid, account_id=a1.id, name='Mobil', type='expense',
                                 amount=Decimal('250.00'), category='Bills',
                                 day_of_month=1, next_run_date=m, active=True),
            # Other user's Bills transaction -> must remain untouched!
            Transaction(user_id=other_id, account_id=a2.id, type='expense', amount=Decimal('99.00'),
                        category='Bills', description='Other', date=m),
        ])
        db.session.commit()

    # Category list shows English standardization banner
    r_idx = client.get('/categories/')
    assert r_idx.status_code == 200
    html = r_idx.get_data(as_text=True)
    assert 'İngilizce kategori tespit edildi' in html
    assert 'Bills' in html and 'Fuel' in html

    # One-click standardize converts Bills -> Faturalar (merging budgets 1000+2000=3000) and Fuel -> Yakıt
    r_std = client.post('/categories/standardize', follow_redirects=True)
    assert r_std.status_code == 200
    assert 'standartlaştırıldı' in r_std.get_data(as_text=True)

    with app.app_context():
        assert Transaction.query.filter_by(user_id=uid, category='Bills').count() == 0
        assert Transaction.query.filter_by(user_id=uid, category='Faturalar').count() == 2
        assert Transaction.query.filter_by(user_id=uid, category='Yakıt').count() == 1
        buds = Budget.query.filter_by(user_id=uid, month=m, category='Faturalar').all()
        assert len(buds) == 1
        assert buds[0].limit_amount == Decimal('3000.00')
        assert UpcomingPayment.query.filter_by(user_id=uid, category='Faturalar').count() == 1
        assert RecurringTransaction.query.filter_by(user_id=uid, category='Faturalar').count() == 1
        # Other user's category untouched
        assert Transaction.query.filter_by(user_id=other_id, category='Bills').count() == 1
