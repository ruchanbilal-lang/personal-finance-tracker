"""Mobile automation setup, personal API tokens, and public Privacy/KVKK pages."""
from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from models import ApiToken, db
from routes._helpers import generate_api_token

automation_bp = Blueprint('automation', __name__)


@automation_bp.route('/automation/')
def guide():
    uid = session['user_id']
    tokens = ApiToken.query.filter_by(user_id=uid).order_by(ApiToken.created_at.desc()).all()
    new_token = session.pop('_new_api_token', None)
    webhook_url = request.host_url.rstrip('/') + '/api/sms-webhook'
    return render_template(
        'automation_guide.html',
        tokens=tokens,
        new_token=new_token,
        webhook_url=webhook_url,
    )


@automation_bp.route('/automation/tokens/create', methods=['POST'])
def create_token():
    uid = session['user_id']
    name = (request.form.get('name') or 'Telefon Otomasyonu').strip()[:80] or 'Telefon Otomasyonu'
    raw, digest, prefix = generate_api_token()
    tok = ApiToken(user_id=uid, name=name, token_hash=digest, prefix=prefix)
    db.session.add(tok)
    db.session.commit()
    session['_new_api_token'] = raw
    flash('API anahtarı oluşturuldu. Güvenlik için bu ekranda yalnızca bir kez gösterilir.', 'success')
    return redirect(url_for('automation.guide'))


@automation_bp.route('/automation/tokens/revoke/<int:id>', methods=['POST'])
def revoke_token(id):
    uid = session['user_id']
    tok = ApiToken.query.filter_by(id=id, user_id=uid).first()
    if tok is None:
        flash('API anahtarı bulunamadı.', 'error')
        return redirect(url_for('automation.guide'))
    tok.revoked = True
    db.session.commit()
    flash(f'"{tok.name}" anahtarı iptal edildi.', 'success')
    return redirect(url_for('automation.guide'))


@automation_bp.route('/privacy')
@automation_bp.route('/kvkk')
def privacy():
    """Public Privacy Policy & KVKK Clarification Notice (Web + Android Play Store)."""
    return render_template('legal_privacy.html')


@automation_bp.route('/account-deletion')
@automation_bp.route('/hesap-silme')
def account_deletion():
    """Public Account & Data Deletion instructions (Google Play Data Deletion Policy)."""
    return render_template('legal_account_deletion.html')


@automation_bp.route('/indir')
@automation_bp.route('/download')
def download_app():
    """Unified smart download & onboarding landing page for Android, iPhone (PWA), and Desktop."""
    import os
    app_version = os.environ.get('FPU_MOBILE_VERSION', '1.5.0').strip() or '1.5.0'
    apk_url = os.environ.get(
        'FPU_MOBILE_APK_URL',
        'https://github.com/ruchanbilal-lang/personal-finance-tracker/releases/latest/download/FinansTakip-Android-arm64.apk',
    ).strip()
    apk_url_armv7 = os.environ.get(
        'FPU_MOBILE_APK_URL_ARMV7',
        'https://github.com/ruchanbilal-lang/personal-finance-tracker/releases/latest/download/FinansTakip-Android-armv7.apk',
    ).strip()
    releases_url = os.environ.get(
        'FPU_MOBILE_RELEASES_URL',
        'https://github.com/ruchanbilal-lang/personal-finance-tracker/releases/latest',
    ).strip()
    return render_template(
        'download.html',
        app_version=app_version,
        apk_url=apk_url,
        apk_url_armv7=apk_url_armv7,
        releases_url=releases_url,
    )


@automation_bp.route('/demo')
def demo_preview():
    """Public 0-signup interactive Turkish Demo preview (zero DB writes)."""
    return render_template('demo.html')
