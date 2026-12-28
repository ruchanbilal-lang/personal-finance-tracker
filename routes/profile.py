"""User profile & security settings blueprint (/profile)."""
from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from models import Account, Budget, Transaction, UpcomingPayment, User, db

profile_bp = Blueprint('profile', __name__)


def _profile_stats(uid: int) -> dict:
    return {
        'accounts': Account.query.filter_by(user_id=uid).count(),
        'transactions': Transaction.query.filter_by(user_id=uid).count(),
        'payments': UpcomingPayment.query.filter_by(user_id=uid, status='pending').count(),
        'budgets': Budget.query.filter_by(user_id=uid).count(),
    }


@profile_bp.route('/')
def index():
    uid = session['user_id']
    user = db.session.get(User, uid)
    return render_template('profile.html', user=user, stats=_profile_stats(uid))


@profile_bp.route('/email', methods=['POST'])
def update_email():
    uid = session['user_id']
    user = db.session.get(User, uid)
    new_email = (request.form.get('email') or '').strip()
    if not new_email or '@' not in new_email:
        flash('Geçerli bir e-posta adresi girin.', 'error')
        return redirect(url_for('profile.index'))
    conflict = User.query.filter(User.email == new_email, User.id != uid).first()
    if conflict is not None:
        flash('Bu e-posta adresi başka bir hesapta kullanılıyor.', 'error')
        return redirect(url_for('profile.index'))
    user.email = new_email[:120]
    db.session.commit()
    session['email'] = user.email
    flash('E-posta adresiniz güncellendi.', 'success')
    return redirect(url_for('profile.index'))


@profile_bp.route('/password', methods=['POST'])
def change_password():
    uid = session['user_id']
    user = db.session.get(User, uid)
    current_pw = request.form.get('current_password', '')
    new_pw = request.form.get('new_password', '')
    confirm_pw = request.form.get('confirm_password', '')

    if not user.check_password(current_pw):
        flash('Mevcut şifreniz hatalı.', 'error')
        return redirect(url_for('profile.index'))
    if len(new_pw) < 6:
        flash('Yeni şifre en az 6 karakter olmalıdır.', 'error')
        return redirect(url_for('profile.index'))
    if new_pw != confirm_pw:
        flash('Yeni şifreler eşleşmiyor.', 'error')
        return redirect(url_for('profile.index'))

    user.set_password(new_pw)
    db.session.commit()
    flash('Şifreniz başarıyla güncellendi.', 'success')
    return redirect(url_for('profile.index'))
