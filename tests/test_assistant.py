"""Comprehensive tests for the 0-cost Turkish Voice & Text Smart Assistant."""
from datetime import date, timedelta

from models import Account, Transaction, db
from services.assistant_parser import parse_assistant_command


SAMPLE_ACCOUNTS = [
    {'id': 1, 'name': 'Ziraat Bankası', 'type': 'bank', 'is_default': True},
    {'id': 2, 'name': 'Nakit Cüzdan', 'type': 'cash', 'is_default': False},
    {'id': 3, 'name': 'Garanti Bonus Kart', 'type': 'credit_card', 'is_default': False},
]


def test_parse_basic_turkish_expense():
    ref = date(2026, 12, 31)
    res = parse_assistant_command(
        'Bugün markette 100 TL harcadım',
        accounts=SAMPLE_ACCOUNTS,
        ref_today=ref,
    )
    assert res['mode'] == 'transaction'
    assert len(res['items']) == 1
    it = res['items'][0]
    assert it['type'] == 'expense'
    assert it['amount'] == 100.0
    assert it['category'] == 'Market'
    assert it['date'] == '2026-12-31'
    assert it['account_id'] == 1


def test_parse_bilal_income_with_10000_bin_quirk():
    ref = date(2026, 12, 31)
    res = parse_assistant_command(
        'bügün 10000 bin şu çekim işten kazandım',
        accounts=SAMPLE_ACCOUNTS,
        ref_today=ref,
    )
    assert res['mode'] == 'transaction'
    assert len(res['items']) == 1
    it = res['items'][0]
    assert it['type'] == 'income'
    assert it['amount'] == 10000.0
    assert it['category'] == 'Ek Gelir'
    assert it['date'] == '2026-12-31'


def test_parse_spoken_turkish_words_and_relative_dates():
    ref = date(2026, 12, 31)
    r1 = parse_assistant_command(
        'Dün iki yüz elli lira benzin aldım',
        accounts=SAMPLE_ACCOUNTS,
        ref_today=ref,
    )
    assert r1['mode'] == 'transaction'
    assert r1['items'][0]['amount'] == 250.0
    assert r1['items'][0]['type'] == 'expense'
    assert r1['items'][0]['category'] == 'Akaryakıt'
    assert r1['items'][0]['date'] == '2026-12-30'

    r2 = parse_assistant_command(
        '3 gün önce on bin beş yüz lira maaş yattı',
        accounts=SAMPLE_ACCOUNTS,
        ref_today=ref,
    )
    assert r2['items'][0]['amount'] == 10500.0
    assert r2['items'][0]['type'] == 'income'
    assert r2['items'][0]['category'] == 'Maaş'
    assert r2['items'][0]['date'] == '2026-12-28'

    r3 = parse_assistant_command(
        '2 buçuk bin TL kira ödedim',
        accounts=SAMPLE_ACCOUNTS,
        ref_today=ref,
    )
    assert r3['items'][0]['amount'] == 2500.0
    assert r3['items'][0]['category'] == 'Kira'


def test_parse_decimal_turkish_currency_not_split():
    ref = date(2026, 12, 31)
    res = parse_assistant_command(
        'Migros marketten 1.250,75 TL alışveriş yaptım',
        accounts=SAMPLE_ACCOUNTS,
        ref_today=ref,
    )
    assert res['mode'] == 'transaction'
    assert len(res['items']) == 1
    assert res['items'][0]['amount'] == 1250.75
    assert res['items'][0]['category'] == 'Market'


def test_parse_multiple_transactions_in_one_sentence():
    ref = date(2026, 12, 31)
    res = parse_assistant_command(
        'Bugün markete 450 TL, kahveye 120 TL harcadım',
        accounts=SAMPLE_ACCOUNTS,
        ref_today=ref,
    )
    assert res['mode'] == 'transaction'
    assert len(res['items']) == 2
    assert res['items'][0]['amount'] == 450.0
    assert res['items'][0]['category'] == 'Market'
    assert res['items'][1]['amount'] == 120.0
    assert res['items'][1]['category'] == 'Yemek'

    res2 = parse_assistant_command(
        'Dün 80 TL taksi verdim bir de bugün 5 bin TL satıştan kazandım',
        accounts=SAMPLE_ACCOUNTS,
        ref_today=ref,
    )
    assert len(res2['items']) == 2
    assert res2['items'][0]['type'] == 'expense'
    assert res2['items'][0]['amount'] == 80.0
    assert res2['items'][0]['date'] == '2026-12-30'
    assert res2['items'][1]['type'] == 'income'
    assert res2['items'][1]['amount'] == 5000.0
    assert res2['items'][1]['date'] == '2026-12-31'


def test_parse_account_matching_and_transfer():
    ref = date(2026, 12, 31)
    r_cash = parse_assistant_command(
        'Nakitten 75 TL kahve aldım',
        accounts=SAMPLE_ACCOUNTS,
        ref_today=ref,
    )
    assert r_cash['items'][0]['account_id'] == 2

    r_card = parse_assistant_command(
        'Garanti kartımdan 890 TL eczane ödedim',
        accounts=SAMPLE_ACCOUNTS,
        ref_today=ref,
    )
    assert r_card['items'][0]['account_id'] == 3
    assert r_card['items'][0]['category'] == 'Sağlık'

    r_tr = parse_assistant_command(
        "Ziraat'ten Nakit'e 500 TL aktardım",
        accounts=SAMPLE_ACCOUNTS,
        ref_today=ref,
    )
    assert r_tr['items'][0]['type'] == 'transfer'
    assert r_tr['items'][0]['account_id'] == 1
    assert r_tr['items'][0]['to_account_id'] == 2
    assert r_tr['items'][0]['amount'] == 500.0


def test_parse_query_intents():
    q1 = parse_assistant_command('Bu ay ne kadar harcadım?', accounts=SAMPLE_ACCOUNTS)
    assert q1['mode'] == 'query'
    assert q1['query']['scope'] == 'month'
    assert q1['query']['metric'] == 'expense'

    q2 = parse_assistant_command('Bakiyem ne kadar?', accounts=SAMPLE_ACCOUNTS)
    assert q2['mode'] == 'query'
    assert q2['query']['metric'] == 'balance'

    q3 = parse_assistant_command('Bu ay markete ne kadar harcadım?', accounts=SAMPLE_ACCOUNTS)
    assert q3['mode'] == 'query'
    assert q3['query']['category'] == 'Market'


def test_assistant_endpoints_preview_commit_query_and_undo(client, user):
    # Auth page renders cleanly
    page = client.get('/asistan')
    assert page.status_code == 200
    assert 'ARMA Kasam Asistanı' in page.get_data(as_text=True)

    # Create two accounts for the test user
    r_a1 = client.post('/api/accounts', json={
        'name': 'Ziraat Bankası', 'type': 'bank', 'initial_balance': 2000,
    })
    assert r_a1.status_code == 201
    acc1 = r_a1.get_json()['id']

    r_a2 = client.post('/api/accounts', json={
        'name': 'Nakit Cüzdan', 'type': 'cash', 'initial_balance': 500,
    })
    assert r_a2.status_code == 201
    acc2 = r_a2.get_json()['id']

    # 1) Preview expense (does not save yet)
    p = client.post('/api/assistant/parse', json={
        'text': 'Bugün markette 150 TL harcadım',
        'auto_commit': False,
    })
    assert p.status_code == 200
    pd = p.get_json()
    assert pd['mode'] == 'transaction'
    assert pd['committed'] is False
    assert pd['items'][0]['amount'] == 150.0
    assert pd['items'][0]['category'] == 'Market'

    # 2) Commit previewed item
    c = client.post('/api/assistant/commit', json={'items': pd['items']})
    assert c.status_code == 201
    cd = c.get_json()
    assert cd['ok'] is True
    assert len(cd['transaction_ids']) == 1

    # Verify balance updated (2000 - 150 = 1850)
    accs = {a['id']: a for a in client.get('/api/accounts').get_json()}
    assert accs[acc1]['current_balance'] == 1850.0

    # 3) Auto-commit income
    inc_res = client.post('/api/assistant/parse', json={
        'text': 'Bugün çekim işinden 10000 bin kazandım',
        'auto_commit': True,
    })
    assert inc_res.status_code == 201
    id_data = inc_res.get_json()
    assert id_data['committed'] is True
    assert len(id_data['transaction_ids']) == 1
    accs = {a['id']: a for a in client.get('/api/accounts').get_json()}
    assert accs[acc1]['current_balance'] == 11850.0

    # 4) Live balance & spending queries
    q_bal = client.post('/api/assistant/parse', json={'text': 'Bakiyem ne kadar?'})
    assert q_bal.status_code == 200
    assert q_bal.get_json()['mode'] == 'query'
    assert q_bal.get_json()['summary']['total_balance'] == 12350.0

    q_cat = client.post('/api/assistant/parse', json={'text': 'Bu ay markete ne kadar harcadım?'})
    assert q_cat.status_code == 200
    assert q_cat.get_json()['summary']['category_expense'] == 150.0

    # 5) Auto-commit transfer between Ziraat and Nakit
    tr_res = client.post('/api/assistant/parse', json={
        'text': "Ziraat'ten Nakit'e 300 TL aktardım",
        'auto_commit': True,
    })
    assert tr_res.status_code == 201
    tr_ids = tr_res.get_json()['transaction_ids']
    assert len(tr_ids) == 2
    accs = {a['id']: a for a in client.get('/api/accounts').get_json()}
    assert accs[acc1]['current_balance'] == 11550.0
    assert accs[acc2]['current_balance'] == 800.0

    # 6) Undo transfer cleanly restores BOTH accounts
    u = client.post('/api/assistant/undo', json={'transaction_ids': tr_ids})
    assert u.status_code == 200
    assert u.get_json()['undone_count'] == 2
    accs = {a['id']: a for a in client.get('/api/accounts').get_json()}
    assert accs[acc1]['current_balance'] == 11850.0
    assert accs[acc2]['current_balance'] == 500.0


def test_assistant_requires_auth(client):
    assert client.get('/asistan').status_code == 302
    assert client.post('/api/assistant/parse', json={'text': '100 TL harcadım'}).status_code == 401
    assert client.post('/api/assistant/commit', json={'items': []}).status_code == 401
    assert client.post('/api/assistant/delete', json={'transaction_ids': [1]}).status_code == 401
    assert client.post('/api/assistant/undo', json={'transaction_ids': [1]}).status_code == 401


def test_assistant_delete_intent_parser_and_false_positive_guard():
    ref_today = date(2026, 12, 31)
    # Bilal's exact phrasing: must parse as delete, NOT add a second +1000 TL income!
    r1 = parse_assistant_command(
        'Bugün gelir diye 1000 tl girdim yanlış yazdım sil',
        accounts=SAMPLE_ACCOUNTS,
        ref_today=ref_today,
    )
    assert r1['mode'] == 'delete'
    assert r1['delete_query']['amount'] == 1000.0
    assert r1['delete_query']['type'] == 'income'
    assert r1['delete_query']['date'] == '2026-12-31'

    r2 = parse_assistant_command('Son hareketi sil', accounts=SAMPLE_ACCOUNTS, ref_today=ref_today)
    assert r2['mode'] == 'delete'
    assert r2['delete_query']['last_only'] is True

    # False-positive guard: buying "cam sil" or "silgi" must remain a normal expense transaction
    r_prod = parse_assistant_command('Markette 85 TL cam sil aldım', accounts=SAMPLE_ACCOUNTS, ref_today=ref_today)
    assert r_prod['mode'] == 'transaction'
    assert r_prod['items'][0]['amount'] == 85.0


def test_assistant_delete_end_to_end_balance_restore_and_idor(client, app, user):
    # Create default account and seed 2 transactions via assistant
    acc = client.post('/api/accounts', json={
        'name': 'Nakit Cüzdan', 'type': 'Cash', 'initial_balance': 500, 'is_default': True,
    }).get_json()
    acc_id = acc['id']

    c1 = client.post('/api/assistant/parse', json={
        'text': 'Bugün işten 1000 TL gelir kazandım',
        'auto_commit': True,
    })
    assert c1.status_code == 201
    tx_inc_id = c1.get_json()['transaction_ids'][0]

    c2 = client.post('/api/assistant/parse', json={
        'text': 'Bugün markette 200 TL harcadım',
        'auto_commit': True,
    })
    assert c2.status_code == 201
    tx_exp_id = c2.get_json()['transaction_ids'][0]
    # Balance is now 500 + 1000 - 200 = 1300
    assert client.get('/api/accounts').get_json()[0]['current_balance'] == 1300.0

    # 1) Preview delete for Bilal's exact sentence -> finds ONLY the 1000 TL income (not the 200 TL market expense)
    p_del = client.post('/api/assistant/parse', json={
        'text': 'Bugün gelir diye 1000 tl girdim yanlış yazdım sil',
        'auto_commit': False,
    })
    assert p_del.status_code == 200
    pd = p_del.get_json()
    assert pd['mode'] == 'delete'
    assert pd['deleted'] is False
    assert len(pd['matches']) == 1
    assert pd['matches'][0]['id'] == tx_inc_id

    # 2) Confirm deletion via /api/assistant/delete -> balance drops from 1300 back to 300
    d_ok = client.post('/api/assistant/delete', json={'transaction_ids': [tx_inc_id]})
    assert d_ok.status_code == 200
    assert d_ok.get_json()['deleted_count'] == 1
    assert '1.000,00 ₺' in d_ok.get_json()['reply']
    assert client.get('/api/accounts').get_json()[0]['current_balance'] == 300.0

    # 3) Auto-commit "Son hareketi sil" -> deletes the 200 TL market expense and restores balance to 500
    auto_del = client.post('/api/assistant/parse', json={
        'text': 'Son hareketi sil',
        'auto_commit': True,
    })
    assert auto_del.status_code == 200
    ad = auto_del.get_json()
    assert ad['mode'] == 'delete' and ad['deleted'] is True and ad['deleted_ids'] == [tx_exp_id]
    assert client.get('/api/accounts').get_json()[0]['current_balance'] == 500.0

    # 4) IDOR protection: a second user cannot delete first user's transaction
    c3 = client.post('/api/assistant/parse', json={'text': 'Bugün 75 TL kahve aldım', 'auto_commit': True})
    victim_tx_id = c3.get_json()['transaction_ids'][0]

    attacker = app.test_client()
    r_att = attacker.post('/api/auth/register', json={
        'username': 'attacker_del', 'email': 'attacker_del@example.com', 'password': 'Password123!',
    })
    att_tok = r_att.get_json()['token']
    r_idor = attacker.post(
        '/api/assistant/delete',
        json={'transaction_ids': [victim_tx_id]},
        headers={'Authorization': f'Bearer {att_tok}'},
    )
    assert r_idor.status_code == 404
    with app.app_context():
        from models import Transaction
        assert db.session.get(Transaction, victim_tx_id) is not None
