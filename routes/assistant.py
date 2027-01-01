"""In-app 0-cost Turkish Voice & Text Smart Assistant blueprint.

Routes:
  GET  /asistan              -> Web / iPhone interactive assistant page (also /assistant)
  POST /api/assistant/parse  -> Parse Turkish voice/text command (query OR transaction preview OR auto_commit)
  POST /api/assistant/commit -> Atomically save 1+ reviewed transactions / transfers
  POST /api/assistant/undo   -> Undo just-saved transactions and restore account balances
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, List

from flask import Blueprint, jsonify, render_template, request, session
from sqlalchemy import func

from models import Account, Asset, Transaction, UpcomingPayment, db, to_money
from routes._helpers import default_account, parse_money, resolve_request_user_id
from services.assistant_parser import format_tl, parse_assistant_command, tr_today

assistant_bp = Blueprint('assistant', __name__)

DEFAULT_EXPENSE_CATEGORIES = [
    'Market', 'Yemek', 'Akaryakıt', 'Ulaşım', 'Faturalar', 'Kira',
    'Sağlık', 'Alışveriş', 'Eğlence', 'Eğitim', 'Borç', 'Genel',
]
DEFAULT_INCOME_CATEGORIES = [
    'Maaş', 'Ek Gelir', 'Gelen Transfer', 'İade', 'Yatırım Geliri', 'Genel',
]


def _user_accounts(uid: int) -> List[Account]:
    return (
        Account.query.filter_by(user_id=uid)
        .order_by(Account.is_default.desc(), Account.id.asc())
        .all()
    )


def _user_custom_categories(uid: int) -> List[str]:
    rows = (
        db.session.query(Transaction.category)
        .filter_by(user_id=uid)
        .distinct()
        .limit(80)
        .all()
    )
    return [r[0] for r in rows if r and r[0]]


def _answer_query(uid: int, q_intent: Dict[str, str]) -> Dict[str, Any]:
    """Compute a live, factual Turkish response directly from the user's DB."""
    today = tr_today()
    scope = q_intent.get('scope', 'month')
    metric = q_intent.get('metric', 'summary')

    from services.finance_insights import summarize_liquid_and_cards
    accounts = _user_accounts(uid)
    liq = summarize_liquid_and_cards(accounts)
    total_balance = liq['total_balance']

    if metric == 'balance':
        assets = Asset.query.filter_by(user_id=uid).all()
        total_assets = sum((a.current_value for a in assets), Decimal('0.00'))
        net_worth = total_balance + total_assets
        if liq['has_card_debt']:
            lines = [
                f"💰 Nakit & Banka bakiyen: {format_tl(liq['liquid_balance'])}",
                f"💳 Kredi kartı borcun: {format_tl(liq['card_debt_total'])} (Tahmini asgari ödeme: {format_tl(liq['card_min_payment_total'])})",
                f"✅ Asgari ödeme sonrası kalan nakit: {format_tl(liq['cash_after_min_payment'])}",
            ]
        else:
            lines = [f"💰 Toplam hesap bakiyen: {format_tl(total_balance)}"]
        if accounts:
            acc_bits = [f"{a.name}: {format_tl(a.current_balance)}" for a in accounts[:6]]
            lines.append("• " + " · ".join(acc_bits))
        if total_assets > 0:
            lines.append(f"💎 Portföy değerin: {format_tl(total_assets)} (Net Servet: {format_tl(net_worth)})")
        return {
            'reply': '\n'.join(lines),
            'summary': {
                'total_balance': float(total_balance),
                'liquid_balance': float(liq['liquid_balance']),
                'card_debt_total': float(liq['card_debt_total']),
                'card_min_payment_total': float(liq['card_min_payment_total']),
                'cash_after_min_payment': float(liq['cash_after_min_payment']),
                'total_assets': float(total_assets),
                'net_worth': float(net_worth),
            },
        }

    if metric == 'upcoming':
        upcoming = (
            UpcomingPayment.query.filter(
                UpcomingPayment.user_id == uid,
                UpcomingPayment.status == 'pending',
            )
            .order_by(UpcomingPayment.due_date.asc())
            .limit(15)
            .all()
        )
        if not upcoming:
            return {
                'reply': '📅 Bekleyen yaklaşan ödemen veya alacağın bulunmuyor.',
                'summary': {
                    'upcoming_count': 0,
                    'upcoming_payable_count': 0,
                    'upcoming_receivable_count': 0,
                    'upcoming_total': 0.0,
                    'upcoming_receivable_total': 0.0,
                },
            }
        payables = [p for p in upcoming if p.direction != 'receivable']
        receivables = [p for p in upcoming if p.direction == 'receivable']
        pay_total = sum((p.remaining_amount for p in payables), Decimal('0.00'))
        rec_total = sum((p.remaining_amount for p in receivables), Decimal('0.00'))
        lines = []
        if payables:
            lines.append(f"📅 Yaklaşan {len(payables)} ödeme var (Toplam {format_tl(pay_total)}):")
            for p in payables[:6]:
                lines.append(f"• {p.due_date.strftime('%d.%m.%Y')} — {p.title}: {format_tl(p.remaining_amount)}")
        if receivables:
            lines.append(f"💚 Bekleyen {len(receivables)} alacağın var (Toplam +{format_tl(rec_total)}):")
            for p in receivables[:6]:
                lines.append(f"• {p.due_date.strftime('%d.%m.%Y')} — {p.title}: +{format_tl(p.remaining_amount)}")
        return {
            'reply': '\n'.join(lines),
            'summary': {
                'upcoming_count': len(upcoming),
                'upcoming_payable_count': len(payables),
                'upcoming_receivable_count': len(receivables),
                'upcoming_total': float(pay_total),
                'upcoming_receivable_total': float(rec_total),
            },
        }

    # Date window for income/expense/summary/top_category queries
    if scope == 'today':
        start_d, end_d, label = today, today, 'Bugün'
    elif scope == 'yesterday':
        y = today - timedelta(days=1)
        start_d, end_d, label = y, y, 'Dün'
    elif scope == 'week':
        start_d, end_d, label = today - timedelta(days=6), today, 'Son 7 günde'
    elif scope == 'last_month':
        first_this = today.replace(day=1)
        end_d = first_this - timedelta(days=1)
        start_d = end_d.replace(day=1)
        label = 'Geçen ay'
    else:
        start_d, end_d, label = today.replace(day=1), today, 'Bu ay'

    txns = (
        Transaction.query.filter(
            Transaction.user_id == uid,
            Transaction.category != 'Transfer',
            Transaction.date >= start_d,
            Transaction.date <= end_d,
        ).all()
    )
    inc = sum((to_money(t.amount) for t in txns if t.type == 'income'), Decimal('0.00'))
    exp = sum((to_money(t.amount) for t in txns if t.type == 'expense'), Decimal('0.00'))
    net = inc - exp

    by_cat: Dict[str, Decimal] = {}
    for t in txns:
        if t.type == 'expense':
            by_cat[t.category] = by_cat.get(t.category, Decimal('0.00')) + to_money(t.amount)
    top_cats = sorted(by_cat.items(), key=lambda kv: kv[1], reverse=True)

    cat_filter = q_intent.get('category')
    if cat_filter:
        cat_exp = sum(
            (to_money(t.amount) for t in txns if t.type == 'expense' and t.category.lower() == cat_filter.lower()),
            Decimal('0.00'),
        )
        reply = (
            f"🏷️ {label} {cat_filter} kategorisinde toplam harcaman: {format_tl(cat_exp)} "
            f"(Tüm giderlerin: {format_tl(exp)})."
        )
        return {
            'reply': reply,
            'summary': {
                'scope': scope,
                'category': cat_filter,
                'category_expense': float(cat_exp),
                'expense': float(exp),
                'total_balance': float(total_balance),
            },
        }

    if metric == 'top_category':
        if not top_cats:
            reply = f"📊 {label} henüz kayıtlı giderin yok."
        else:
            lines = [f"📊 {label} en çok harcadığın kategoriler:"]
            for cat, amt in top_cats[:4]:
                lines.append(f"• {cat}: {format_tl(amt)}")
            reply = '\n'.join(lines)
    elif metric == 'expense':
        bal_hint = (
            f" Nakit & banka bakiyen: {format_tl(liq['liquid_balance'])} (Kart asgari: {format_tl(liq['card_min_payment_total'])})."
            if liq['has_card_debt']
            else f" Güncel bakiyen: {format_tl(total_balance)}."
        )
        if exp == 0:
            reply = f"💸 {label} henüz kayıtlı giderin yok.{bal_hint}"
        else:
            top_hint = f" En yüksek kategori: {top_cats[0][0]} ({format_tl(top_cats[0][1])})." if top_cats else ''
            reply = f"💸 {label} toplam giderin: {format_tl(exp)}.{top_hint}{bal_hint}"
    elif metric == 'income':
        bal_hint = (
            f" Nakit & banka bakiyen: {format_tl(liq['liquid_balance'])} (Asgari sonrası: {format_tl(liq['cash_after_min_payment'])})."
            if liq['has_card_debt']
            else f" Güncel bakiyen: {format_tl(total_balance)}."
        )
        reply = f"📈 {label} toplam gelirin: {format_tl(inc)}.{bal_hint}"
    else:
        sign = '+' if net >= 0 else ''
        top_line = f"\n🏆 En çok gider: {top_cats[0][0]} ({format_tl(top_cats[0][1])})" if top_cats else ''
        if liq['has_card_debt']:
            reply = (
                f"📊 {label} Özeti:\n"
                f"• Gelir: {format_tl(inc)}\n"
                f"• Gider: {format_tl(exp)}\n"
                f"• Nakit & Banka: {format_tl(liq['liquid_balance'])}\n"
                f"• Kart Borcu: {format_tl(liq['card_debt_total'])} (Asgari: {format_tl(liq['card_min_payment_total'])})\n"
                f"• Asgari Sonrası Kalan Nakit: {format_tl(liq['cash_after_min_payment'])}{top_line}"
            )
        else:
            reply = (
                f"📊 {label} Özeti:\n"
                f"• Gelir: {format_tl(inc)}\n"
                f"• Gider: {format_tl(exp)}\n"
                f"• Net: {sign}{format_tl(net)}\n"
                f"• Toplam Bakiye: {format_tl(total_balance)}{top_line}"
            )

    return {
        'reply': reply,
        'summary': {
            'scope': scope,
            'income': float(inc),
            'expense': float(exp),
            'net': float(net),
            'total_balance': float(total_balance),
            'top_category': top_cats[0][0] if top_cats else None,
            'top_category_amount': float(top_cats[0][1]) if top_cats else 0.0,
        },
    }


def _find_delete_candidates(uid: int, del_q: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Find user-owned transactions matching a voice/text delete request (strict IDOR safety)."""
    from sqlalchemy import or_
    from sqlalchemy.orm import joinedload

    def _run_query(use_category: bool) -> List[Transaction]:
        q = (
            Transaction.query.options(joinedload(Transaction.account))
            .filter(Transaction.user_id == uid)
        )
        if del_q.get('type') in ('income', 'expense'):
            q = q.filter(Transaction.type == del_q['type'])
        if del_q.get('date'):
            try:
                target_d = datetime.strptime(str(del_q['date'])[:10], '%Y-%m-%d').date()
                q = q.filter(Transaction.date == target_d)
            except ValueError:
                pass
        if del_q.get('account_id'):
            q = q.filter(Transaction.account_id == int(del_q['account_id']))
        if del_q.get('amount') is not None:
            amt = to_money(del_q['amount'])
            q = q.filter(Transaction.amount == amt)
        if use_category and del_q.get('category'):
            cat = str(del_q['category']).strip()
            like = f'%{cat}%'
            q = q.filter(or_(Transaction.category.ilike(like), Transaction.description.ilike(like)))
        limit_n = 1 if del_q.get('last_only') else 5
        return q.order_by(Transaction.date.desc(), Transaction.id.desc()).limit(limit_n).all()

    rows = _run_query(use_category=True)
    # Smart relaxation: if user specified amount/date/type + a noisy category word that missed, retry without category.
    if not rows and del_q.get('category') and (del_q.get('amount') is not None or del_q.get('date')):
        rows = _run_query(use_category=False)

    return [
        {
            'id': t.id,
            'type': t.type,
            'amount': float(to_money(t.amount)),
            'category': t.category,
            'description': t.description or '',
            'date': t.date.isoformat(),
            'date_tr': t.date.strftime('%d.%m.%Y'),
            'account_id': t.account_id,
            'account_name': t.account.name if t.account else '',
            'is_transfer': (t.category == 'Transfer'),
        }
        for t in rows
    ]


def _delete_transactions_for_user(uid: int, raw_ids: List[Any]) -> Dict[str, Any]:
    """Atomically delete user-owned transactions and reverse account balances."""
    ids: List[int] = []
    for x in (raw_ids or [])[:20]:
        try:
            ids.append(int(x))
        except (TypeError, ValueError):
            pass
    if not ids:
        return {'ok': False, 'error': 'Silinecek geçerli kayıt seçilmedi.', 'status': 400}

    txns = (
        Transaction.query.filter(
            Transaction.user_id == uid,
            Transaction.id.in_(ids),
        )
        .order_by(Transaction.id.desc())
        .all()
    )
    if not txns:
        return {'ok': False, 'error': 'Kayıt zaten silinmiş veya bulunamadı.', 'status': 404}

    deleted_summary: List[Dict[str, Any]] = []
    has_transfer = False
    try:
        for txn in txns:
            acct = Account.query.filter_by(id=txn.account_id, user_id=uid).first()
            amt = to_money(txn.amount)
            if acct is not None:
                if txn.type == 'income':
                    acct.current_balance = to_money(acct.current_balance) - amt
                else:
                    acct.current_balance = to_money(acct.current_balance) + amt
            if txn.category == 'Transfer':
                has_transfer = True
            deleted_summary.append({
                'id': txn.id,
                'type': txn.type,
                'amount': float(amt),
                'category': txn.category,
                'description': txn.description or '',
                'account_name': acct.name if acct else '',
                'new_balance': float(acct.current_balance) if acct else 0.0,
            })
            db.session.delete(txn)
        db.session.commit()
    except Exception:
        db.session.rollback()
        return {'ok': False, 'error': 'Kayıt silinirken bir hata oluştu.', 'status': 500}

    if len(deleted_summary) == 1:
        s = deleted_summary[0]
        sign = '+' if s['type'] == 'income' else '-'
        reply = (
            f"🗑️ Silindi: {s['category']} · {sign}{format_tl(s['amount'])} "
            f"({s['account_name']} — Güncel bakiye: {format_tl(s['new_balance'])})."
        )
    else:
        reply = f"🗑️ {len(deleted_summary)} kayıt silindi ve hesap bakiyelerin güncellendi."
    if has_transfer:
        reply += "\nℹ️ Not: Transferin yalnız seçilen satırı silindi; gerekirse karşı hesaptaki eşini de kontrol et."

    return {
        'ok': True,
        'deleted_count': len(deleted_summary),
        'deleted_ids': [d['id'] for d in deleted_summary],
        'deleted': deleted_summary,
        'reply': reply,
        'status': 200,
    }


def _commit_items_for_user(uid: int, raw_items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Atomically save 1+ income/expense/transfer items for uid and update balances."""
    accounts = _user_accounts(uid)
    if not accounts:
        return {'ok': False, 'error': 'Önce en az bir hesap oluşturmalısın.', 'status': 403}

    accounts_by_id = {a.id: a for a in accounts}
    fallback = default_account(uid) or accounts[0]
    today = tr_today()

    saved: List[Dict[str, Any]] = []
    created_ids: List[int] = []

    try:
        for item in raw_items[:20]:
            if not isinstance(item, dict):
                continue
            amt = parse_money(item.get('amount'))
            if amt is None or amt <= 0:
                continue

            item_type = str(item.get('type') or 'expense').strip().lower()
            raw_date = str(item.get('date') or '').strip()
            try:
                txn_date = datetime.strptime(raw_date[:10], '%Y-%m-%d').date() if raw_date else today
            except ValueError:
                txn_date = today

            try:
                acc_id = int(item.get('account_id')) if item.get('account_id') not in (None, '') else fallback.id
            except (TypeError, ValueError):
                acc_id = fallback.id
            account = accounts_by_id.get(acc_id) or fallback

            if item_type == 'transfer':
                try:
                    to_id = int(item.get('to_account_id'))
                except (TypeError, ValueError):
                    to_id = None
                to_account = accounts_by_id.get(to_id) if to_id else None
                if to_account is None or to_account.id == account.id:
                    continue
                desc_base = (str(item.get('description') or '').strip() or f"{account.name} → {to_account.name}")[:160]
                t_out = Transaction(
                    user_id=uid,
                    account_id=account.id,
                    type='expense',
                    amount=amt,
                    category='Transfer',
                    description=f"Transfer çıkış ({to_account.name}): {desc_base}"[:200],
                    date=txn_date,
                )
                t_in = Transaction(
                    user_id=uid,
                    account_id=to_account.id,
                    type='income',
                    amount=amt,
                    category='Transfer',
                    description=f"Transfer giriş ({account.name}): {desc_base}"[:200],
                    date=txn_date,
                )
                db.session.add(t_out)
                db.session.add(t_in)
                account.current_balance = to_money(account.current_balance) - amt
                to_account.current_balance = to_money(to_account.current_balance) + amt
                db.session.flush()
                created_ids.extend([t_out.id, t_in.id])
                saved.append({
                    'ids': [t_out.id, t_in.id],
                    'type': 'transfer',
                    'amount': float(amt),
                    'category': 'Transfer',
                    'account_name': f"{account.name} → {to_account.name}",
                    'date': txn_date.isoformat(),
                    'description': desc_base,
                })
                continue

            if item_type not in ('income', 'expense'):
                item_type = 'expense'

            category = (str(item.get('category') or '').strip() or ('Ek Gelir' if item_type == 'income' else 'Genel'))[:50]
            description = (str(item.get('description') or '').strip() or f"{category} hareketi")[:200]
            scope = str(item.get('scope') or 'personal').strip().lower()
            if scope not in ('personal', 'business'):
                scope = 'personal'

            txn = Transaction(
                user_id=uid,
                account_id=account.id,
                type=item_type,
                amount=amt,
                category=category,
                description=description,
                scope=scope,
                date=txn_date,
            )
            db.session.add(txn)
            if item_type == 'income':
                account.current_balance = to_money(account.current_balance) + amt
            else:
                account.current_balance = to_money(account.current_balance) - amt
            db.session.flush()
            created_ids.append(txn.id)
            saved.append({
                'id': txn.id,
                'type': item_type,
                'amount': float(amt),
                'category': category,
                'account_id': account.id,
                'account_name': account.name,
                'new_balance': float(account.current_balance),
                'date': txn_date.isoformat(),
                'description': description,
            })

        if not saved:
            db.session.rollback()
            return {'ok': False, 'error': 'Kaydedilecek geçerli tutar bulunamadı.', 'status': 400}

        db.session.commit()
    except Exception:
        db.session.rollback()
        return {'ok': False, 'error': 'Hareket kaydedilirken bir hata oluştu.', 'status': 500}

    if len(saved) == 1:
        s = saved[0]
        if s['type'] == 'transfer':
            reply = f"✅ Transfer kaydedildi: {format_tl(s['amount'])} ({s['account_name']})."
        else:
            sign = '+' if s['type'] == 'income' else '-'
            reply = (
                f"✅ Kaydedildi: {s['category']} · {sign}{format_tl(s['amount'])} "
                f"({s['account_name']} — Güncel bakiye: {format_tl(s['new_balance'])})."
            )
    else:
        reply = f"✅ {len(saved)} hareket başarıyla kaydedildi ve hesap bakiyelerin güncellendi."

    return {
        'ok': True,
        'saved': saved,
        'transaction_ids': created_ids,
        'reply': reply,
        'status': 201,
    }


@assistant_bp.route('/asistan')
@assistant_bp.route('/assistant')
def assistant_page():
    uid = session['user_id']
    accounts = _user_accounts(uid)
    return render_template(
        'assistant.html',
        accounts=accounts,
        expense_categories=DEFAULT_EXPENSE_CATEGORIES,
        income_categories=DEFAULT_INCOME_CATEGORIES,
    )


@assistant_bp.route('/api/assistant/parse', methods=['POST'])
def api_assistant_parse():
    uid, _ = resolve_request_user_id()
    if not uid:
        return jsonify(error='authentication required'), 401

    body = request.get_json(silent=True) or {}
    text = str(body.get('text') or '').strip()[:1000]
    auto_commit = bool(body.get('auto_commit', False))

    accounts = _user_accounts(uid)
    acc_dicts = [
        {
            'id': a.id,
            'name': a.name,
            'type': a.type,
            'is_default': bool(a.is_default),
            'current_balance': float(a.current_balance),
        }
        for a in accounts
    ]
    custom_cats = _user_custom_categories(uid)
    parsed = parse_assistant_command(
        text=text,
        accounts=acc_dicts,
        custom_categories=custom_cats,
    )

    if parsed['mode'] == 'delete':
        matches = _find_delete_candidates(uid, parsed.get('delete_query') or {})
        if not matches:
            return jsonify(
                ok=True,
                mode='delete',
                deleted=False,
                committed=False,
                matches=[],
                items=[],
                reply=(
                    '🔍 Bu kritere uyan bir hareket bulamadım.\n'
                    'Örnek: "Bugün girdiğim 1000 TL geliri sil" veya "Son hareketi sil".'
                ),
            ), 200

        if auto_commit and len(matches) == 1:
            del_res = _delete_transactions_for_user(uid, [matches[0]['id']])
            if del_res['ok']:
                return jsonify(
                    ok=True,
                    mode='delete',
                    deleted=True,
                    committed=True,
                    deleted_ids=del_res['deleted_ids'],
                    deleted_items=del_res['deleted'],
                    matches=[],
                    items=[],
                    reply=del_res['reply'],
                ), 200

        reply_txt = (
            '🗑️ Şu kaydı buldum — silmek için onayla:'
            if len(matches) == 1
            else f'🗑️ Kriterine uyan {len(matches)} kayıt buldum — silmek istediğini seçip onayla:'
        )
        return jsonify(
            ok=True,
            mode='delete',
            deleted=False,
            committed=False,
            matches=matches,
            items=[],
            reply=reply_txt,
        ), 200

    if parsed['mode'] == 'query':
        q_res = _answer_query(uid, parsed['query'])
        return jsonify(
            ok=True,
            mode='query',
            reply=q_res['reply'],
            summary=q_res['summary'],
            items=[],
            committed=False,
        ), 200

    if parsed['mode'] == 'transaction' and auto_commit and parsed['items']:
        if not accounts:
            return jsonify(
                ok=True,
                mode='transaction',
                reply='Hareketi anladım ama önce en az bir hesap eklemelisin.',
                items=parsed['items'],
                committed=False,
                accounts=acc_dicts,
                categories={
                    'expense': DEFAULT_EXPENSE_CATEGORIES,
                    'income': DEFAULT_INCOME_CATEGORIES,
                },
            ), 200
        commit_res = _commit_items_for_user(uid, parsed['items'])
        if commit_res['ok']:
            return jsonify(
                ok=True,
                mode='transaction',
                reply=commit_res['reply'],
                items=parsed['items'],
                committed=True,
                saved=commit_res['saved'],
                transaction_ids=commit_res['transaction_ids'],
                accounts=[
                    {
                        'id': a.id,
                        'name': a.name,
                        'type': a.type,
                        'is_default': bool(a.is_default),
                        'current_balance': float(a.current_balance),
                    }
                    for a in _user_accounts(uid)
                ],
                categories={
                    'expense': DEFAULT_EXPENSE_CATEGORIES,
                    'income': DEFAULT_INCOME_CATEGORIES,
                },
            ), 201

    return jsonify(
        ok=True,
        mode=parsed['mode'],
        reply=parsed['reply'],
        items=parsed['items'],
        committed=False,
        accounts=acc_dicts,
        categories={
            'expense': DEFAULT_EXPENSE_CATEGORIES,
            'income': DEFAULT_INCOME_CATEGORIES,
        },
    ), 200


@assistant_bp.route('/api/assistant/commit', methods=['POST'])
def api_assistant_commit():
    uid, _ = resolve_request_user_id()
    if not uid:
        return jsonify(error='authentication required'), 401

    body = request.get_json(silent=True) or {}
    items = body.get('items')
    if not isinstance(items, list) or not items:
        return jsonify(error='Kaydedilecek hareket bulunamadı.'), 400

    res = _commit_items_for_user(uid, items)
    if not res['ok']:
        return jsonify(error=res['error']), res['status']
    return jsonify(
        ok=True,
        saved=res['saved'],
        transaction_ids=res['transaction_ids'],
        reply=res['reply'],
    ), 201


@assistant_bp.route('/api/assistant/delete', methods=['POST'])
def api_assistant_delete():
    """Confirm deletion of one or more user-owned transactions found by the assistant."""
    uid, _ = resolve_request_user_id()
    if not uid:
        return jsonify(error='authentication required'), 401

    body = request.get_json(silent=True) or {}
    raw_ids = body.get('transaction_ids') or []
    if not isinstance(raw_ids, list) or not raw_ids:
        return jsonify(error='Silinecek kayıt seçilmedi.'), 400

    res = _delete_transactions_for_user(uid, raw_ids)
    if not res['ok']:
        return jsonify(error=res['error']), res['status']
    return jsonify(
        ok=True,
        deleted_count=res['deleted_count'],
        deleted_ids=res['deleted_ids'],
        deleted=res['deleted'],
        reply=res['reply'],
    ), 200


@assistant_bp.route('/api/assistant/undo', methods=['POST'])
def api_assistant_undo():
    """Undo transactions just created by the assistant and restore balances."""
    uid, _ = resolve_request_user_id()
    if not uid:
        return jsonify(error='authentication required'), 401

    body = request.get_json(silent=True) or {}
    raw_ids = body.get('transaction_ids') or []
    if not isinstance(raw_ids, list) or not raw_ids:
        return jsonify(error='Geri alınacak hareket bulunamadı.'), 400

    ids = []
    for x in raw_ids[:20]:
        try:
            ids.append(int(x))
        except (TypeError, ValueError):
            pass
    if not ids:
        return jsonify(error='Geçersiz hareket kimliği.'), 400

    txns = Transaction.query.filter(
        Transaction.user_id == uid,
        Transaction.id.in_(ids),
    ).all()
    if not txns:
        return jsonify(error='Hareket zaten silinmiş veya bulunamadı.'), 404

    try:
        for txn in txns:
            acct = Account.query.filter_by(id=txn.account_id, user_id=uid).first()
            if acct is not None:
                if txn.type == 'income':
                    acct.current_balance = to_money(acct.current_balance) - to_money(txn.amount)
                else:
                    acct.current_balance = to_money(acct.current_balance) + to_money(txn.amount)
            db.session.delete(txn)
        db.session.commit()
    except Exception:
        db.session.rollback()
        return jsonify(error='Geri alma sırasında hata oluştu.'), 500

    return jsonify(
        ok=True,
        undone_count=len(txns),
        reply=f"↩️ {len(txns)} kayıt geri alındı ve hesap bakiyen eski hâline döndü.",
    ), 200
