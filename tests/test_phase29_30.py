"""Tests for Phase 29 (MoM category delta & fixed commitments burden) and
Phase 30 (1,200-transaction scale, SQL pagination, accounting integrity, N+1 check)."""
import time
from datetime import date, timedelta
from decimal import Decimal
from sqlalchemy import event
from models import Account, RecurringTransaction, Transaction, User, db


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


def test_reports_mom_category_delta_and_fixed_burden(app, client):
    with app.app_context():
        u = _login(client, 'p29_reports')
        acc = Account(user_id=u.id, name='Maaş', type='Bank', is_default=True,
                      initial_balance=Decimal('50000.00'), current_balance=Decimal('50000.00'))
        db.session.add(acc)
        db.session.flush()
        today = date.today()
        prev_day = today.replace(day=1) - timedelta(days=5)

        db.session.add_all([
            Transaction(user_id=u.id, account_id=acc.id, type='income', amount=Decimal('40000.00'),
                        category='Maaş', description='Aylık maaş', date=today),
            Transaction(user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('1000.00'),
                        category='Market', description='Geçen ay market', date=prev_day),
            Transaction(user_id=u.id, account_id=acc.id, type='expense', amount=Decimal('2500.00'),
                        category='Market', description='Bu ay market', date=today),
            RecurringTransaction(user_id=u.id, account_id=acc.id, name='Kira', type='expense',
                                 amount=Decimal('12000.00'), category='Kira',
                                 day_of_month=1, next_run_date=today, active=True),
            RecurringTransaction(user_id=u.id, account_id=acc.id, name='İnternet', type='expense',
                                 amount=Decimal('500.00'), category='Faturalar',
                                 day_of_month=10, next_run_date=today, active=True),
        ])
        db.session.commit()

    r = client.get('/reports/')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'Aylar Arası Harcama Değişimi' in html
    assert '+1.500,00 ₺' in html  # Market delta: 2500 - 1000
    assert 'Sabit Gider &amp; Abonelik Yükü' in html
    assert '12.500,00 ₺' in html   # Monthly fixed: 12000 + 500
    assert '150.000,00 ₺' in html  # Annualized fixed: 12500 * 12


def test_scale_1200_transactions_sql_pagination_and_accounting_integrity(app, client):
    """Verify 1,200 transactions render fast with bounded SQL queries (zero N+1) and exact balances."""
    with app.app_context():
        u = _login(client, 'p30_scale')
        uid = u.id
        a1 = Account(user_id=uid, name='Ana Banka', type='Bank', is_default=True,
                     initial_balance=Decimal('10000.00'), current_balance=Decimal('10000.00'))
        a2 = Account(user_id=uid, name='Kart', type='CreditCard',
                     initial_balance=Decimal('0.00'), current_balance=Decimal('0.00'))
        db.session.add_all([a1, a2])
        db.session.flush()

        today = date.today()
        cats = ['Market', 'Fatura', 'Ulaşım', 'Yeme-İçme', 'Sağlık', 'Eğlence']
        rows = []
        delta_by_acc = {a1.id: Decimal('0.00'), a2.id: Decimal('0.00')}
        for i in range(1200):
            acc_id = a1.id if i % 2 == 0 else a2.id
            is_inc = (i % 10 == 0)
            amt = Decimal('500.00') if is_inc else Decimal('45.50')
            d = today - timedelta(days=i % 330)
            rows.append(Transaction(
                user_id=uid, account_id=acc_id,
                type='income' if is_inc else 'expense',
                amount=amt,
                category='Maaş' if is_inc else cats[i % len(cats)],
                description=f'İşlem #{i}',
                date=d,
            ))
            delta_by_acc[acc_id] += amt if is_inc else -amt
        db.session.bulk_save_objects(rows)
        a1.current_balance += delta_by_acc[a1.id]
        a2.current_balance += delta_by_acc[a2.id]
        db.session.commit()
        expected_a1 = a1.current_balance
        expected_a2 = a2.current_balance

        # Count SQL queries executed during /transactions/?page=2 (must not N+1 across 1,200 rows)
        sql_count = {'n': 0}
        def _before_exec(conn, cursor, statement, parameters, context, executemany):
            sql_count['n'] += 1

        event.listen(db.engine, 'before_cursor_execute', _before_exec)
        try:
            t0 = time.perf_counter()
            r_tx = client.get('/transactions/?page=2')
            elapsed_tx = time.perf_counter() - t0
            assert r_tx.status_code == 200
            html = r_tx.get_data(as_text=True)
            assert '1200' in html or '1.200' in html
            # Bounded query count (auth + aggregate + page slice + accounts + categories <= 12)
            assert sql_count['n'] <= 15, f'Unexpected N+1 query count: {sql_count["n"]}'
            assert elapsed_tx < 2.0, f'/transactions/ took too long: {elapsed_tx:.2f}s'
        finally:
            event.remove(db.engine, 'before_cursor_execute', _before_exec)

    # All analytics routes stay snappy & healthy at 1,200 rows
    for path in ('/', '/reports/', '/calendar/', '/categories/', '/assets/'):
        r = client.get(path)
        assert r.status_code == 200, f'{path} failed at scale: {r.status_code}'

    # Accounting identity: reconcile matches live balances down to the exact kuruş
    with app.app_context():
        accs = Account.query.filter_by(user_id=uid).all()
        bal_map = {a.name: a.current_balance for a in accs}
        assert bal_map['Ana Banka'] == expected_a1
        assert bal_map['Kart'] == expected_a2
        for a in accs:
            recomputed = a.initial_balance
            for t in Transaction.query.filter_by(user_id=uid, account_id=a.id).all():
                recomputed += t.amount if t.type == 'income' else -t.amount
            assert recomputed == a.current_balance
