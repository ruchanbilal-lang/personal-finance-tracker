"""Family / Couple Shared Household Budget Vaults (Aile & Ortak Kasa)."""
import secrets
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from models import SharedVault, SharedVaultMember, SharedVaultTransaction, User, db, to_money
from routes._helpers import parse_money

shared_vaults_bp = Blueprint('shared_vaults', __name__)

_CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'

SHARED_CATEGORIES = [
    'Market', 'Kira', 'Faturalar', 'Yemek', 'Ulaşım', 'Akaryakıt',
    'Sağlık', 'Eğitim', 'Alışveriş', 'Ev & Tadilat', 'Çocuk & Aile',
    'Maaş Katkısı', 'Ortak Gelir', 'Diğer',
]


def generate_invite_code() -> str:
    """Generate a unique human-friendly 8-char invite code like ARMA-7K4P."""
    for _ in range(16):
        suffix = ''.join(secrets.choice(_CODE_ALPHABET) for _ in range(4))
        code = f'ARMA-{suffix}'
        if SharedVault.query.filter_by(invite_code=code).first() is None:
            return code
    return f'ARMA-{secrets.token_hex(3).upper()}'


def _tr_today() -> date:
    return (datetime.now(timezone.utc) + timedelta(hours=3)).date()


def serialize_shared_vault(vault: SharedVault, current_uid: int) -> dict:
    """Return full summary, per-member totals, and recent transactions for a shared vault."""
    members_rows = (
        db.session.query(SharedVaultMember, User)
        .join(User, User.id == SharedVaultMember.user_id)
        .filter(SharedVaultMember.vault_id == vault.id)
        .order_by(SharedVaultMember.joined_at.asc())
        .all()
    )
    txns_rows = (
        db.session.query(SharedVaultTransaction, User.username)
        .join(User, User.id == SharedVaultTransaction.user_id)
        .filter(SharedVaultTransaction.vault_id == vault.id)
        .order_by(SharedVaultTransaction.date.desc(), SharedVaultTransaction.id.desc())
        .limit(120)
        .all()
    )

    total_income = Decimal('0.00')
    total_expense = Decimal('0.00')
    month_income = Decimal('0.00')
    month_expense = Decimal('0.00')
    today = _tr_today()
    month_prefix = today.strftime('%Y-%m')

    per_member = {}
    for m, u in members_rows:
        per_member[u.id] = {
            'user_id': u.id,
            'username': u.username,
            'role': m.role,
            'income': Decimal('0.00'),
            'expense': Decimal('0.00'),
        }

    all_txns = SharedVaultTransaction.query.filter_by(vault_id=vault.id).all()
    for t in all_txns:
        amt = to_money(t.amount)
        is_this_month = t.date.strftime('%Y-%m') == month_prefix
        if t.type == 'income':
            total_income += amt
            if is_this_month:
                month_income += amt
            if t.user_id in per_member:
                per_member[t.user_id]['income'] += amt
        else:
            total_expense += amt
            if is_this_month:
                month_expense += amt
            if t.user_id in per_member:
                per_member[t.user_id]['expense'] += amt

    members_out = []
    is_owner = vault.owner_id == current_uid
    for m_data in per_member.values():
        inc = float(m_data['income'])
        exp = float(m_data['expense'])
        members_out.append({
            'user_id': m_data['user_id'],
            'username': m_data['username'],
            'role': m_data['role'],
            'income': inc,
            'expense': exp,
            'net': round(inc - exp, 2),
        })

    txns_out = []
    for t, uname in txns_rows:
        txns_out.append({
            'id': t.id,
            'user_id': t.user_id,
            'username': uname,
            'type': t.type,
            'amount': float(t.amount),
            'category': t.category,
            'description': t.description or '',
            'date': t.date.isoformat(),
            'can_delete': bool(t.user_id == current_uid or is_owner),
        })

    wa_msg = (
        f'Merhaba! ARMA Kasam\'da "{vault.name}" ortak aile kasasına davetlisin.\n'
        f'Uygulamada Aile Kasası ekranından şu davet kodunu girerek katılabilirsin: {vault.invite_code}'
    )
    wa_url = 'https://wa.me/?text=' + urllib.parse.quote(wa_msg)

    return {
        'id': vault.id,
        'name': vault.name,
        'invite_code': vault.invite_code,
        'is_owner': is_owner,
        'member_count': len(members_out),
        'total_income': float(total_income),
        'total_expense': float(total_expense),
        'balance': float(total_income - total_expense),
        'month_income': float(month_income),
        'month_expense': float(month_expense),
        'month_net': float(month_income - month_expense),
        'members': members_out,
        'transactions': txns_out,
        'whatsapp_invite_url': wa_url,
    }


def list_user_shared_vaults(uid: int) -> list[dict]:
    memberships = (
        SharedVaultMember.query
        .filter_by(user_id=uid)
        .order_by(SharedVaultMember.joined_at.desc())
        .all()
    )
    out = []
    for m in memberships:
        v = db.session.get(SharedVault, m.vault_id)
        if v is not None:
            out.append(serialize_shared_vault(v, uid))
    return out


def leave_or_delete_vault(vault: SharedVault, uid: int) -> str:
    """Remove `uid` from `vault`; promote next member if owner leaves, or delete empty vault."""
    membership = SharedVaultMember.query.filter_by(vault_id=vault.id, user_id=uid).first()
    if membership is None:
        return 'not_member'
    db.session.delete(membership)
    db.session.flush()

    remaining = (
        SharedVaultMember.query
        .filter_by(vault_id=vault.id)
        .order_by(SharedVaultMember.joined_at.asc())
        .all()
    )
    if not remaining:
        db.session.delete(vault)
        db.session.commit()
        return 'deleted'
    if vault.owner_id == uid:
        new_owner = remaining[0]
        new_owner.role = 'owner'
        vault.owner_id = new_owner.user_id
    db.session.commit()
    return 'left'


@shared_vaults_bp.route('/', methods=['GET'])
def index():
    uid = session['user_id']
    vaults = list_user_shared_vaults(uid)
    return render_template(
        'shared_vaults.html',
        vaults=vaults,
        categories=SHARED_CATEGORIES,
    )


@shared_vaults_bp.route('/create', methods=['POST'])
def create_vault():
    uid = session['user_id']
    name = (request.form.get('name') or '').strip()[:100]
    if not name:
        flash('Ortak kasa adı boş olamaz (ör. Ev Bütçesi).', 'error')
        return redirect(url_for('shared_vaults.index'))
    vault = SharedVault(name=name, invite_code=generate_invite_code(), owner_id=uid)
    db.session.add(vault)
    db.session.flush()
    db.session.add(SharedVaultMember(vault_id=vault.id, user_id=uid, role='owner'))
    db.session.commit()
    flash(f'"{vault.name}" ortak kasası açıldı! Davet kodu: {vault.invite_code}', 'success')
    return redirect(url_for('shared_vaults.index'))


@shared_vaults_bp.route('/join', methods=['POST'])
def join_vault():
    uid = session['user_id']
    code = (request.form.get('invite_code') or '').strip().upper()
    if not code:
        flash('Lütfen bir davet kodu girin.', 'error')
        return redirect(url_for('shared_vaults.index'))
    vault = SharedVault.query.filter(db.func.upper(SharedVault.invite_code) == code).first()
    if vault is None:
        flash('Bu davet koduna ait ortak kasa bulunamadı.', 'error')
        return redirect(url_for('shared_vaults.index'))
    existing = SharedVaultMember.query.filter_by(vault_id=vault.id, user_id=uid).first()
    if existing is not None:
        flash(f'"{vault.name}" kasasına zaten üyesiniz.', 'warning')
        return redirect(url_for('shared_vaults.index'))
    db.session.add(SharedVaultMember(vault_id=vault.id, user_id=uid, role='member'))
    db.session.commit()
    flash(f'"{vault.name}" ortak kasasına katıldınız!', 'success')
    return redirect(url_for('shared_vaults.index'))


@shared_vaults_bp.route('/<int:vault_id>/transaction', methods=['POST'])
def add_transaction(vault_id):
    uid = session['user_id']
    member = SharedVaultMember.query.filter_by(vault_id=vault_id, user_id=uid).first()
    if member is None:
        flash('Bu ortak kasaya erişim yetkiniz yok.', 'error')
        return redirect(url_for('shared_vaults.index'))
    tx_type = (request.form.get('type') or 'expense').strip().lower()
    if tx_type not in ('income', 'expense'):
        tx_type = 'expense'
    amount = parse_money(request.form.get('amount'))
    if amount is None or amount <= 0:
        flash('Geçerli bir pozitif tutar girin.', 'error')
        return redirect(url_for('shared_vaults.index'))
    category = (request.form.get('category') or 'Market').strip()[:50] or 'Market'
    desc = (request.form.get('description') or '').strip()[:200]
    raw_date = (request.form.get('date') or '').strip()
    try:
        tx_date = datetime.strptime(raw_date, '%Y-%m-%d').date() if raw_date else _tr_today()
    except ValueError:
        tx_date = _tr_today()

    db.session.add(SharedVaultTransaction(
        vault_id=vault_id,
        user_id=uid,
        type=tx_type,
        amount=amount,
        category=category,
        description=desc,
        date=tx_date,
    ))
    db.session.commit()
    flash('Ortak kasa hareketi kaydedildi.', 'success')
    return redirect(url_for('shared_vaults.index'))


@shared_vaults_bp.route('/<int:vault_id>/transaction/<int:tx_id>/delete', methods=['POST'])
def delete_transaction(vault_id, tx_id):
    uid = session['user_id']
    vault = db.session.get(SharedVault, vault_id)
    member = SharedVaultMember.query.filter_by(vault_id=vault_id, user_id=uid).first()
    if vault is None or member is None:
        flash('Ortak kasa bulunamadı.', 'error')
        return redirect(url_for('shared_vaults.index'))
    tx = SharedVaultTransaction.query.filter_by(id=tx_id, vault_id=vault_id).first()
    if tx is None:
        flash('Hareket bulunamadı.', 'error')
        return redirect(url_for('shared_vaults.index'))
    if tx.user_id != uid and vault.owner_id != uid:
        flash('Yalnızca kendi eklediğiniz hareketi veya kasa yöneticisi silebilir.', 'error')
        return redirect(url_for('shared_vaults.index'))
    db.session.delete(tx)
    db.session.commit()
    flash('Ortak kasa hareketi silindi.', 'success')
    return redirect(url_for('shared_vaults.index'))


@shared_vaults_bp.route('/<int:vault_id>/leave', methods=['POST'])
def leave_vault(vault_id):
    uid = session['user_id']
    vault = db.session.get(SharedVault, vault_id)
    if vault is None:
        flash('Ortak kasa bulunamadı.', 'error')
        return redirect(url_for('shared_vaults.index'))
    outcome = leave_or_delete_vault(vault, uid)
    if outcome == 'deleted':
        flash('Son üye ayrıldığı için ortak kasa kapatıldı.', 'success')
    elif outcome == 'left':
        flash('Ortak kasadan ayrıldınız.', 'success')
    else:
        flash('Bu kasaya üye değilsiniz.', 'error')
    return redirect(url_for('shared_vaults.index'))
