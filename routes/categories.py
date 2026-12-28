"""Category Management — list, rename, merge & standardize categories across all models (/categories)."""
from decimal import Decimal
from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from sqlalchemy import func
from models import Budget, RecurringTransaction, Transaction, UpcomingPayment, db, to_money

categories_bp = Blueprint('categories', __name__)

_LEGACY_EN_TO_TR = {
    'bills': 'Faturalar',
    'fuel': 'Yakıt',
    'transport': 'Ulaşım',
    'health': 'Sağlık',
    'debt': 'Borç',
    'personal': 'Kişisel',
    'general': 'Genel',
    'entertainment': 'Eğlence',
    'salary': 'Maaş',
    'rent': 'Kira',
    'food': 'Yemek',
    'other': 'Diğer',
}


def _rename_category_for_user(uid: int, old_name: str, new_name: str) -> dict:
    """Atomically rename/merge `old_name` -> `new_name` across all user tables without duplicating budgets."""
    old_clean = old_name.strip()
    new_clean = new_name.strip()[:50]
    if not old_clean or not new_clean or old_clean == new_clean:
        return {'txns': 0, 'budgets': 0, 'payments': 0, 'recurring': 0}

    txn_count = Transaction.query.filter_by(user_id=uid, category=old_clean).update(
        {'category': new_clean}, synchronize_session=False
    )
    pay_count = UpcomingPayment.query.filter_by(user_id=uid, category=old_clean).update(
        {'category': new_clean}, synchronize_session=False
    )
    rec_count = RecurringTransaction.query.filter_by(user_id=uid, category=old_clean).update(
        {'category': new_clean}, synchronize_session=False
    )

    # Budgets: handle merge if (user_id, month, new_clean) already exists!
    old_budgets = Budget.query.filter_by(user_id=uid, category=old_clean).all()
    bud_count = 0
    for ob in old_budgets:
        existing_target = Budget.query.filter(
            Budget.user_id == uid,
            Budget.month == ob.month,
            Budget.id != ob.id,
            func.lower(Budget.category) == new_clean.lower(),
        ).first()
        if existing_target is not None:
            existing_target.limit_amount = to_money(existing_target.limit_amount) + to_money(ob.limit_amount)
            db.session.delete(ob)
        else:
            ob.category = new_clean
        bud_count += 1

    return {'txns': txn_count, 'budgets': bud_count, 'payments': pay_count, 'recurring': rec_count}


@categories_bp.route('/')
def index():
    uid = session['user_id']
    cat_map = {}

    def _entry(name: str):
        key = name.strip()
        return cat_map.setdefault(key, {
            'name': key,
            'txn_count': 0,
            'income': Decimal('0.00'),
            'expense': Decimal('0.00'),
            'budget_count': 0,
            'payment_count': 0,
            'recurring_count': 0,
            'legacy_tr': _LEGACY_EN_TO_TR.get(key.lower()),
        })

    txns = Transaction.query.filter_by(user_id=uid).all()
    for t in txns:
        e = _entry(t.category)
        e['txn_count'] += 1
        if t.type == 'income':
            e['income'] += to_money(t.amount)
        else:
            e['expense'] += to_money(t.amount)

    for b in Budget.query.filter_by(user_id=uid).all():
        _entry(b.category)['budget_count'] += 1
    for p in UpcomingPayment.query.filter_by(user_id=uid).all():
        _entry(p.category)['payment_count'] += 1
    for r in RecurringTransaction.query.filter_by(user_id=uid).all():
        _entry(r.category)['recurring_count'] += 1

    rows = sorted(
        cat_map.values(),
        key=lambda x: (x['expense'] + x['income'], x['txn_count'], x['name'].lower()),
        reverse=True,
    )
    legacy_candidates = [r for r in rows if r['legacy_tr'] and r['legacy_tr'] != r['name']]

    return render_template(
        'categories.html',
        rows=rows,
        legacy_candidates=legacy_candidates,
    )


@categories_bp.route('/rename', methods=['POST'])
def rename_category():
    uid = session['user_id']
    old_name = (request.form.get('old_name') or '').strip()
    new_name = (request.form.get('new_name') or '').strip()[:50]
    if not old_name or not new_name:
        flash('Eski ve yeni kategori adı boş olamaz.', 'error')
        return redirect(url_for('categories.index'))
    if old_name == new_name:
        flash('Yeni kategori adı mevcut adla aynı.', 'warning')
        return redirect(url_for('categories.index'))

    stats = _rename_category_for_user(uid, old_name, new_name)
    db.session.commit()
    total = sum(stats.values())
    if total == 0:
        flash('Güncellenecek kayıt bulunamadı.', 'warning')
    else:
        flash(
            f'"{old_name}" → "{new_name}" olarak birleştirildi '
            f"({stats['txns']} hareket, {stats['budgets']} bütçe, "
            f"{stats['payments']} ödeme, {stats['recurring']} düzenli kural).",
            'success',
        )
    return redirect(url_for('categories.index'))


@categories_bp.route('/standardize', methods=['POST'])
def standardize_legacy():
    """Convert all legacy English category names to clean Turkish equivalents."""
    uid = session['user_id']
    distinct_cats = set()
    for (c,) in db.session.query(Transaction.category).filter_by(user_id=uid).distinct().all():
        distinct_cats.add(c)
    for (c,) in db.session.query(Budget.category).filter_by(user_id=uid).distinct().all():
        distinct_cats.add(c)
    for (c,) in db.session.query(UpcomingPayment.category).filter_by(user_id=uid).distinct().all():
        distinct_cats.add(c)
    for (c,) in db.session.query(RecurringTransaction.category).filter_by(user_id=uid).distinct().all():
        distinct_cats.add(c)

    converted = 0
    total_rows = 0
    for cat in sorted(distinct_cats):
        target = _LEGACY_EN_TO_TR.get((cat or '').strip().lower())
        if target and target != cat:
            stats = _rename_category_for_user(uid, cat, target)
            if sum(stats.values()) > 0:
                converted += 1
                total_rows += sum(stats.values())
    db.session.commit()
    if converted:
        flash(f'{converted} İngilizce kategori Türkçeye standartlaştırıldı ({total_rows} kayıt güncellendi).', 'success')
    else:
        flash('Türkçeleştirilecek İngilizce kategori bulunamadı.', 'warning')
    return redirect(url_for('categories.index'))
