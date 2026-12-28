"""Tests for Phase 16: Inflation/Real-Return calculator, /tools real income prefill, expanded Turkish banks SMS parser."""
from datetime import date
from decimal import Decimal
from models import Account, Transaction, User, db
from services.sms_parser import parse_bank_sms


def _login(client, username='p16user', password='Password123'):
    user = User.query.filter_by(username=username).first()
    if user is None:
        user = User(username=username, email=f'{username}@example.com')
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
    resp = client.post('/login', data={'username': username, 'password': password})
    assert resp.status_code in (200, 302)
    return user


def test_tools_prefills_real_monthly_income_and_has_inflation_calculator(app, client):
    with app.app_context():
        u = _login(client, 'tools_inc_user')
        acc = Account(
            user_id=u.id, name='Maaş Hesabı', type='Bank',
            initial_balance=Decimal('0.00'), current_balance=Decimal('62500.00'),
            is_default=True,
        )
        db.session.add(acc)
        db.session.flush()
        db.session.add(Transaction(
            user_id=u.id, account_id=acc.id, type='income', amount=Decimal('62500.00'),
            category='Maaş', description='Aylık maaş', date=date.today(),
        ))
        db.session.commit()

    resp = client.get('/tools/')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'Enflasyon &amp; Reel Getiri Hesaplayıcı' in html
    assert 'value="62500"' in html
    assert 'Bu ayki gelirinizden dolduruldu' in html


def test_sms_parser_expanded_turkish_banks_and_categories():
    samples = [
        ("VakıfBank 4321 nolu kartınızdan 890,00 TL Petrol Ofisi harcaması.", "VakıfBank", 890.0, "Fuel"),
        ("Enpara.com hesabınızdan 450,25 TL ŞOK Market alışverişi.", "Enpara", 450.25, "Market"),
        ("Papara kartınızdan 199,90 TL Netflix aboneliği çekildi.", "Papara", 199.90, "Entertainment"),
        ("QNB Finansbank kartınızdan 320,00 TL Eczane harcaması yapılmıştır.", "QNB Finansbank", 320.0, "Health"),
        ("DenizBank 1.150,00 TL elektrik faturası ödemesi gerçekleşti.", "DenizBank", 1150.0, "Bills"),
    ]
    for msg, exp_bank, exp_amt, exp_cat in samples:
        parsed = parse_bank_sms(msg)
        assert parsed['bank'] == exp_bank, msg
        assert parsed['amount'] == exp_amt, msg
        assert parsed['category'] == exp_cat, msg
