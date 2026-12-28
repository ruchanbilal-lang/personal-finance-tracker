"""Tests for Phase 4 features: Dashboard Pro (month selector, recent txns,
actionable insights), Profile password/email update, Discounts sorting,
and Payments excluding receivables."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from models import PromoDeal, UpcomingPayment, User, db
from tests.conftest import make_account, make_transaction


def test_dashboard_month_selector_recent_txns_and_insights(client, app, user):
    acc = make_account(app, user, name='Ziraat', balance=10000.0)
    today = date.today()
    prev_month = (today.replace(day=1) - timedelta(days=1)).replace(day=15)

    make_transaction(app, user, acc, type='income', amount=30000.0, category='Maaş', date=today)
    make_transaction(app, user, acc, type='expense', amount=6000.0, category='Kira', description='Aralık kira', date=today)
    make_transaction(app, user, acc, type='expense', amount=1200.0, category='Market', description='Geçen ay market', date=prev_month)

    r_cur = client.get('/')
    assert r_cur.status_code == 200
    html = r_cur.get_data(as_text=True)
    assert 'Son Hareketler' in html
    assert 'Aralık kira' in html
    assert '%80' in html  # savings rate (24k / 30k)
    assert 'En yüksek harcama kalemi' in html

    # Select previous month
    r_prev = client.get(f'/?month={prev_month.strftime("%Y-%m")}')
    assert r_prev.status_code == 200
    prev_html = r_prev.get_data(as_text=True)
    assert '1.200,00 ₺' in prev_html

    # Malformed month param safely falls back to current month (no 500)
    assert client.get('/?month=not-a-month').status_code == 200


def test_profile_email_and_password_change(client, app, user):
    assert client.get('/profile/').status_code == 200

    # Update email
    r_email = client.post('/profile/email', data={'email': 'yeni@example.com'}, follow_redirects=False)
    assert r_email.status_code == 302
    with app.app_context():
        assert db.session.get(User, user.id).email == 'yeni@example.com'

    # Wrong current password rejected
    client.post('/profile/password', data={
        'current_password': 'wrong', 'new_password': 'newpassword99', 'confirm_password': 'newpassword99',
    })
    with app.app_context():
        assert db.session.get(User, user.id).check_password('secret123')

    # Valid password change succeeds
    client.post('/profile/password', data={
        'current_password': 'secret123', 'new_password': 'newpassword99', 'confirm_password': 'newpassword99',
    })
    with app.app_context():
        assert db.session.get(User, user.id).check_password('newpassword99')


def test_discounts_sorting_and_payments_exclude_receivables(client, app, user):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with app.app_context():
        db.session.add_all([
            PromoDeal(market='BIM', product='Ucuz Ürün', price=Decimal('25.00'), discount_pct=10.0, scraped_at=now),
            PromoDeal(market='SOK', product='Pahalı Ürün', price=Decimal('250.00'), discount_pct=45.0, scraped_at=now),
            UpcomingPayment(
                user_id=user.id, title='Sadece Alacak', amount=Decimal('900.00'),
                due_date=date.today(), status='pending', category='Alacak', direction='receivable',
            ),
            UpcomingPayment(
                user_id=user.id, title='Normal Fatura', amount=Decimal('200.00'),
                due_date=date.today(), status='pending', category='Faturalar', direction='payable',
            ),
        ])
        db.session.commit()

    asc_html = client.get('/discounts?sort=price_asc').get_data(as_text=True)
    assert asc_html.index('Ucuz Ürün') < asc_html.index('Pahalı Ürün')

    desc_html = client.get('/discounts?sort=discount_desc').get_data(as_text=True)
    assert desc_html.index('Pahalı Ürün') < desc_html.index('Ucuz Ürün')
    assert 'BİM' in desc_html and 'ŞOK' in desc_html

    pay_html = client.get('/payments/').get_data(as_text=True)
    assert 'Normal Fatura' in pay_html
    assert 'Sadece Alacak' not in pay_html
