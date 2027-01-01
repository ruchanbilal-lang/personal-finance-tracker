import hmac
import logging
import os
import re
import secrets
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from flask import (
    Flask, Blueprint, Response, abort, current_app, flash, jsonify,
    redirect, render_template, request, send_from_directory, session, url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix
from models import db, User
from routes.dashboard import dashboard_bp
from routes.accounts import accounts_bp
from routes.transactions import transactions_bp
from routes.payments import payments_bp
from routes.debts import debts_bp
from routes.budgets import budgets_bp
from routes.discounts import discounts_bp
from routes.receipts import receipt_bp
from routes.profile import profile_bp
from routes.goals import goals_bp
from routes.reports import reports_bp
from routes.recurring import recurring_bp
from routes.tools import tools_bp
from routes.categories import categories_bp
from routes.calendar_view import calendar_bp
from routes.assets import assets_bp
from routes.automation import automation_bp
from routes.assistant import assistant_bp
from routes.shared_vaults import shared_vaults_bp

try:
    from dotenv import load_dotenv
    load_dotenv()  # load .env if present (no-op in production where env is set by host)
except ImportError:
    pass


# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------
# All application logging goes to:
#   * the console (stdout/stderr — captured by gunicorn / Docker logs)
#   * a rotating file at logs/app.log (10 MB × 5 backups), overridable via
#     FPU_LOG_FILE (set to the empty string to disable file logging).
# Error handler and request-logging hooks below use the root "fpu" logger
# namespace so the same streams receive everything.
def _setup_logging(app):
    level = getattr(logging, os.environ.get('FPU_LOG_LEVEL', 'INFO').upper(), logging.INFO)
    handlers = [logging.StreamHandler()]
    log_file = os.environ.get('FPU_LOG_FILE', 'logs/app.log')
    if log_file:
        try:
            from logging.handlers import RotatingFileHandler
            os.makedirs(os.path.dirname(log_file) or '.', exist_ok=True)
            handlers.append(RotatingFileHandler(
                log_file, maxBytes=10 * 1024 * 1024, backupCount=5,
                encoding='utf-8'))
        except OSError:
            # Log directory not writable (e.g. read-only container fs) —
            # keep console-only logging rather than crash startup.
            app.logger.warning('FPU_LOG_FILE=%s not writable; console-only logging', log_file)
    fmt = logging.Formatter('%(asctime)s %(levelname)-7s %(name)s: %(message)s')
    for h in handlers:
        h.setFormatter(fmt)
    logger = logging.getLogger('fpu')
    logger.setLevel(level)
    logger.handlers = handlers
    logger.propagate = False
    app.logger = logger
    return logger


# Optional: Flask-Mail for password-reset emails
MAIL_SUPPORTED = False
try:
    from flask_mail import Mail, Message
    MAIL_SUPPORTED = True
except Exception:
    pass


auth_bp = Blueprint('auth', __name__)


# Simple in-memory rate limiter for auth endpoints (per-IP).  In production,
# swap for a Redis-backed limiter (e.g. flask-limiter) once you add the dep.
_login_attempts = {}
_RATE_WINDOW = 300          # 5 minutes
_RATE_LIMIT = 10            # max attempts per window
_RATE_MAX_BUCKETS = 2000    # cap memory growth under spoofed IPs
_RESET_TOKEN_TTL = timedelta(hours=1)
_INSECURE_DEFAULT_SECRET = 'dev-secret-change-in-production'


def _utcnow_naive():
    """Return current UTC time as a naive datetime (SQLite-compatible, no deprecation warning)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _is_safe_redirect_url(target):
    """Allow only relative same-origin paths (block open redirects like //evil.com)."""
    if not target or not isinstance(target, str):
        return False
    target = target.strip()
    if '\\' in target or not target.startswith('/') or target.startswith('//'):
        return False
    parsed = urllib.parse.urlparse(target)
    return parsed.scheme == '' and parsed.netloc == ''


def _client_ip():
    return request.remote_addr or 'unknown'


def _rate_limited(ip):
    now = time.time()
    if len(_login_attempts) > _RATE_MAX_BUCKETS:
        # Prune stale IPs to bound memory usage.
        stale = [k for k, v in _login_attempts.items() if not v or now - v[-1] >= _RATE_WINDOW]
        for k in stale:
            _login_attempts.pop(k, None)
    bucket = _login_attempts.get(ip, [])
    bucket = [t for t in bucket if now - t < _RATE_WINDOW]
    _login_attempts[ip] = bucket
    if len(bucket) >= _RATE_LIMIT:
        return True
    bucket.append(now)
    return False


def _rate_limit_active():
    if current_app.config.get('TESTING'):
        return False
    env = os.environ.get('FLASK_ENV', '').lower()
    return env not in ('', 'test', 'testing')


def _get_csrf_token():
    token = session.get('_csrf_token')
    if not token:
        token = secrets.token_urlsafe(32)
        session['_csrf_token'] = token
    return token


_USERNAME_RE = re.compile(r'^[a-zA-Z0-9._-]{3,30}$')


def validate_username(username: str):
    """Return a Turkish validation error string if username is invalid, else None."""
    if not username or len(username) < 3 or len(username) > 30:
        return 'Kullanıcı adı 3 ile 30 karakter arasında olmalıdır.'
    if not _USERNAME_RE.match(username):
        return (
            'Kullanıcı adı yalnızca İngilizce harf (a-z), rakam (0-9), nokta (.), '
            'tire (-) ve alt çizgi (_) içerebilir; Türkçe karakter ve boşluk kullanılamaz.'
        )
    return None


def generate_username_from_email(email: str) -> str:
    """Derive a unique, valid ASCII username from an email address for frictionless email-only signup."""
    local = (email or '').split('@')[0].strip().lower()
    tr_map = str.maketrans('çğıöşüÇĞİÖŞÜ', 'cgiosucgiosu')
    cleaned = re.sub(r'[^a-z0-9._-]+', '_', local.translate(tr_map)).strip('._-')
    if len(cleaned) < 3:
        cleaned = (cleaned + '_uye')[:20]
    base = cleaned[:22]
    cand = base
    for _ in range(12):
        if not User.query.filter(db.func.lower(User.username) == cand.lower()).first():
            return cand
        cand = f"{base[:17]}_{secrets.token_hex(2)}"
    return f"uye_{secrets.token_hex(4)}"


def _ensure_v140_columns():
    """Idempotently add v1.4.0 columns to existing SQLite / PostgreSQL tables without data loss."""
    from sqlalchemy import inspect as sa_inspect, text as sa_text
    insp = sa_inspect(db.engine)
    existing_tables = set(insp.get_table_names())
    specs = [
        ('accounts', 'statement_day', 'INTEGER'),
        ('accounts', 'due_day', 'INTEGER'),
        ('accounts', 'min_payment_rate', 'INTEGER'),
        ('transactions', 'scope', "VARCHAR(16) NOT NULL DEFAULT 'personal'"),
        ('upcoming_payments', 'paid_amount', 'NUMERIC(12, 2) NOT NULL DEFAULT 0.00'),
        ('assets', 'storage_type', "VARCHAR(20) NOT NULL DEFAULT 'bank'"),
        ('users', 'google_sub', 'VARCHAR(64)'),
    ]
    altered = False
    for table, col, ddl in specs:
        if table not in existing_tables:
            continue
        cols = {c['name'] for c in insp.get_columns(table)}
        if col not in cols:
            db.session.execute(sa_text(f'ALTER TABLE {table} ADD COLUMN {col} {ddl}'))
            altered = True
    if altered:
        db.session.commit()


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if session.get('user_id'):
        return redirect(url_for('dashboard.dashboard'))
    error = None
    if request.method == 'POST':
        if _rate_limit_active() and _rate_limited(_client_ip()):
            error = 'Çok fazla deneme. Lütfen 5 dakika sonra tekrar deneyin.'
        else:
            raw_ident = request.form.get('username', '').strip()
            password = request.form.get('password', '')
            ident = raw_ident.lower()
            user = (
                User.query.filter(
                    (db.func.lower(User.username) == ident)
                    | (db.func.lower(User.email) == ident)
                ).first()
                if ident
                else None
            )
            if user and user.check_password(password):
                session.clear()
                session.permanent = True
                session['user_id'] = user.id
                session['username'] = user.username
                session['email'] = user.email
                next_url = request.args.get('next') or request.form.get('next')
                if _is_safe_redirect_url(next_url):
                    return redirect(next_url)
                return redirect(url_for('dashboard.dashboard'))
            error = 'Kullanıcı adı veya şifre hatalı'
    return render_template('login.html', error=error, username=(request.form.get('username', '').strip() if request.method == 'POST' else ''))


@auth_bp.route('/register', methods=['GET', 'POST'])
def register():
    if session.get('user_id'):
        if request.method == 'POST':
            # Reject POSTs from already-authenticated users explicitly.
            return jsonify(error='Zaten giriş yaptınız; önce çıkış yapın.'), 403
        return redirect(url_for('dashboard.dashboard'))
    errors = []
    form_username = ''
    form_email = ''
    if request.method == 'POST':
        form_username = request.form.get('username', '').strip()
        form_email = request.form.get('email', '').strip().lower()
        if _rate_limit_active() and _rate_limited(f"reg:{_client_ip()}"):
            errors.append('Çok fazla deneme. Lütfen 5 dakika sonra tekrar deneyin.')
            return render_template('register.html', errors=errors, form_username=form_username, form_email=form_email), 429
        username = form_username
        email = form_email
        password = request.form.get('password', '')
        confirm = request.form.get('confirm', '')

        # Allow frictionless email-only signup when username is left blank.
        if not username and email and '@' in email:
            username = generate_username_from_email(email)

        uname_err = validate_username(username) if username else None
        if not email or not password:
            errors.append('E-posta ve şifre zorunludur')
        elif uname_err:
            errors.append(uname_err)
        elif '@' not in email or '.' not in email.split('@')[-1]:
            errors.append('Geçerli bir e-posta adresi girin')
        elif len(password) < 6:
            errors.append('Şifre en az 6 karakter olmalı')
        elif confirm and password != confirm:
            errors.append('Şifreler eşleşmiyor')
        elif request.form.get('confirm') is not None and password != confirm:
            errors.append('Şifreler eşleşmiyor')
        elif User.query.filter(db.func.lower(User.username) == username.lower()).first():
            errors.append('Bu kullanıcı adı zaten alınmış')
        elif User.query.filter(db.func.lower(User.email) == email).first():
            errors.append('Bu e-posta adresi zaten kayıtlı')
        else:
            from decimal import Decimal
            from models import Account
            new_user = User(username=username, email=email)
            new_user.set_password(password)
            db.session.add(new_user)
            db.session.flush()
            # Ensure brand-new web users immediately have a default wallet so Assistant & quick entries work on turn 1.
            if request.form.get('auto_login') == '1':
                db.session.add(Account(
                    user_id=new_user.id,
                    name='Nakit Cüzdan',
                    type='Cash',
                    is_default=True,
                    initial_balance=Decimal('0.00'),
                    current_balance=Decimal('0.00'),
                ))
                db.session.commit()
                session.clear()
                session.permanent = True
                session['user_id'] = new_user.id
                session['username'] = new_user.username
                session['email'] = new_user.email
                flash('Hoş geldin! Hesabın açıldı ve varsayılan cüzdanın hazır.', 'success')
                return redirect(url_for('dashboard.dashboard'))
            db.session.commit()
            flash('Hesabınız oluşturuldu. Şimdi giriş yapabilirsiniz.', 'success')
            return redirect(url_for('auth.login'))
    return render_template('register.html', errors=errors, form_username=form_username, form_email=form_email)


def _mail_transport_configured() -> bool:
    """Return True if at least one outbound email transport is configured."""
    if os.environ.get('FPU_MAIL_WEBHOOK_URL', '').strip():
        return True
    if os.environ.get('FPU_RESEND_API_KEY', '').strip():
        return True
    if MAIL_SUPPORTED and current_app.config.get('MAIL_USERNAME'):
        return True
    return False


def _build_reset_email_content(link: str) -> tuple[str, str, str]:
    """Return (subject, plain_text, html_body) for password reset emails."""
    subject = "[ARMA Kasam] Şifre Sıfırlama Bağlantınız"
    text_body = (
        "Merhaba,\n\n"
        "ARMA Kasam hesabınız için şifre sıfırlama talebi aldık.\n"
        "Yeni şifrenizi belirlemek için aşağıdaki bağlantıya dokunun:\n\n"
        f"{link}\n\n"
        "Bu bağlantı 1 saat boyunca geçerlidir.\n"
        "Eğer bu talebi siz oluşturmadıysanız bu e-postayı güvenle yok sayabilirsiniz.\n\n"
        "— ARMA Kasam"
    )
    html_body = (
        '<div style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;'
        'max-width:520px;margin:0 auto;padding:24px;background:#111827;color:#f3f4f6;border-radius:14px;">'
        '<h2 style="margin:0 0 12px;color:#10b981;font-size:20px;">₺ ARMA Kasam</h2>'
        '<p style="margin:0 0 14px;font-size:15px;line-height:1.5;color:#e5e7eb;">'
        'Hesabınız için şifre sıfırlama talebi aldık. Yeni şifrenizi belirlemek için aşağıdaki butona dokunun:</p>'
        f'<p style="margin:22px 0;text-align:center;">'
        f'<a href="{link}" style="display:inline-block;background:#10b981;color:#ffffff;font-weight:700;'
        f'text-decoration:none;padding:12px 26px;border-radius:10px;font-size:15px;">Şifremi Sıfırla</a></p>'
        '<p style="margin:0 0 10px;font-size:12px;color:#9ca3af;word-break:break-all;">'
        f'Buton çalışmazsa bu bağlantıyı tarayıcıya yapıştırın:<br><a href="{link}" style="color:#34d399;">{link}</a></p>'
        '<p style="margin:16px 0 0;font-size:12px;color:#6b7280;border-top:1px solid #374151;padding-top:12px;">'
        'Bu bağlantı 1 saat geçerlidir. Talebi siz yapmadıysanız bu e-postayı dikkate almayın.</p>'
        '</div>'
    )
    return subject, text_body, html_body


def _send_reset_email(to_email: str, token: str) -> bool:
    """Attempt to send a password-reset email using the first configured transport:
      1. HTTPS Mail Webhook (FPU_MAIL_WEBHOOK_URL + FPU_MAIL_WEBHOOK_SECRET) — works on Render Free port 443 (e.g. Google Apps Script)
      2. Resend HTTPS API (FPU_RESEND_API_KEY + FPU_EMAIL_FROM)
      3. SMTP via Flask-Mail (FPU_SMTP_USER + FPU_SMTP_PASS)

    Returns True on success, False otherwise. Never raises so the reset flow continues cleanly.
    """
    log = logging.getLogger(__name__)
    base_url = (os.environ.get('FPU_PUBLIC_URL') or request.host_url).rstrip('/')
    link = f"{base_url}{url_for('auth.reset_password', token=token, _external=False)}"
    subject, text_body, html_body = _build_reset_email_content(link)

    # 1. HTTPS Mail Webhook (Render Free friendly — Port 443, e.g. Google Apps Script MailApp)
    webhook_url = os.environ.get('FPU_MAIL_WEBHOOK_URL', '').strip()
    if webhook_url:
        try:
            import requests as _requests
            payload = {
                'secret': os.environ.get('FPU_MAIL_WEBHOOK_SECRET', ''),
                'to': to_email,
                'subject': subject,
                'text': text_body,
                'html': html_body,
                'name': os.environ.get('FPU_EMAIL_SENDER_NAME', 'ARMA Kasam'),
            }
            resp = _requests.post(webhook_url, json=payload, timeout=15, allow_redirects=True)
            if resp.status_code == 200:
                try:
                    data = resp.json()
                    if data.get('ok') is True:
                        log.info("Reset email sent via HTTPS mail webhook to %s", to_email)
                        return True
                    log.warning("HTTPS mail webhook returned error for %s: %s", to_email, data.get('error'))
                    return False
                except ValueError:
                    log.warning("HTTPS mail webhook returned non-JSON response (status 200) for %s", to_email)
                    return False
            log.warning("HTTPS mail webhook HTTP %s for %s", resp.status_code, to_email)
            return False
        except Exception:
            log.exception("Failed to send reset email via HTTPS mail webhook to %s", to_email)
            return False

    # 2. Resend HTTPS API (Port 443 — for custom domain deployments)
    resend_key = os.environ.get('FPU_RESEND_API_KEY', '').strip()
    if resend_key:
        try:
            import requests as _requests
            sender = os.environ.get('FPU_EMAIL_FROM', 'ARMA Kasam <onboarding@resend.dev>').strip()
            resp = _requests.post(
                'https://api.resend.com/emails',
                headers={
                    'Authorization': f'Bearer {resend_key}',
                    'Content-Type': 'application/json',
                },
                json={
                    'from': sender,
                    'to': [to_email],
                    'subject': subject,
                    'text': text_body,
                    'html': html_body,
                },
                timeout=15,
            )
            if 200 <= resp.status_code < 300:
                log.info("Reset email sent via Resend API to %s", to_email)
                return True
            log.warning("Resend API HTTP %s for %s", resp.status_code, to_email)
            return False
        except Exception:
            log.exception("Failed to send reset email via Resend API to %s", to_email)
            return False

    # 3. Direct SMTP fallback (Flask-Mail)
    if not MAIL_SUPPORTED:
        return False
    try:
        mail = getattr(current_app._get_current_object(), '_mail', None)
        if mail is None or not current_app.config.get('MAIL_USERNAME'):
            return False
        msg = Message(subject=subject, recipients=[to_email], body=text_body, html=html_body)
        mail.send(msg)
        log.info("Reset email sent via SMTP to %s", to_email)
        return True
    except Exception:
        log.exception("Failed to send reset email via SMTP to %s", to_email)
        return False


@auth_bp.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    """Password-reset request flow.

    Never exposes reset tokens in production HTML responses and always returns
    a neutral message so registered emails cannot be enumerated.
    """
    error = None
    reset_token = None
    email = None
    submitted = False
    mail_ready = _mail_transport_configured()
    if request.method == 'POST':
        if _rate_limit_active() and _rate_limited(f"fp:{_client_ip()}"):
            error = 'Çok fazla deneme. Lütfen 5 dakika sonra tekrar deneyin.'
            return render_template('forgot_password.html', error=error, mail_ready=mail_ready), 429
        email = request.form.get('email', '').strip()
        user = User.query.filter(db.func.lower(User.email) == email.lower()).first() if email else None
        submitted = True
        if user:
            token = secrets.token_urlsafe(32)
            user.password_reset_token = token
            user.password_reset_sent_at = _utcnow_naive()
            db.session.commit()
            _send_reset_email(user.email, token)
            # Only expose raw reset token in explicit local dev mode, NEVER in production.
            if (current_app.config.get('DEBUG')
                    and not current_app.config.get('IS_PRODUCTION')
                    and os.environ.get('FPU_EXPOSE_RESET_TOKEN') == '1'):
                reset_token = token
        if mail_ready or not current_app.config.get('IS_PRODUCTION'):
            flash('Eğer bu e-posta kayıtlıysa, sıfırlama bağlantısı gönderildi. Gelen kutunuzu ve spam klasörünüzü kontrol edin.', 'success')
        else:
            flash('E-posta gönderim servisi şu an yapılandırılıyor. Acil destek için ruchanbilal@gmail.com adresine yazabilirsiniz.', 'warning')
        return render_template('forgot_password.html', email=email,
                               reset_token=reset_token, submitted=submitted, mail_ready=mail_ready)

    return render_template('forgot_password.html', error=error, submitted=False, mail_ready=mail_ready)


@auth_bp.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    """Consume a valid, non-expired reset token and set a new password."""
    if _rate_limit_active() and _rate_limited(f"rp:{_client_ip()}"):
        flash('Çok fazla deneme. Lütfen 5 dakika sonra tekrar deneyin.', 'error')
        return redirect(url_for('auth.forgot_password'))
    user = User.query.filter_by(password_reset_token=token).first()
    if user is None:
        flash('Sıfırlama bağlantısı geçersiz veya süresi dolmuş.', 'error')
        return redirect(url_for('auth.forgot_password'))
    sent_at = user.password_reset_sent_at
    if sent_at is None or (_utcnow_naive() - sent_at) > _RESET_TOKEN_TTL:
        user.password_reset_token = None
        user.password_reset_sent_at = None
        db.session.commit()
        flash('Sıfırlama bağlantısının süresi dolmuş. Lütfen yeni talep oluşturun.', 'error')
        return redirect(url_for('auth.forgot_password'))
    if request.method == 'POST':
        password = request.form.get('password', '')
        confirm = request.form.get('confirm', '')
        if len(password) < 6:
            return render_template('reset_password.html', token=token,
                                   error='Şifre en az 6 karakter olmalı')
        if password != confirm:
            return render_template('reset_password.html', token=token,
                                   error='Şifreler eşleşmiyor')
        user.set_password(password)
        user.password_reset_token = None
        user.password_reset_sent_at = None
        db.session.commit()
        flash('Şifreniz güncellendi. Şimdi giriş yapabilirsiniz.', 'success')
        return redirect(url_for('auth.login'))
    return render_template('reset_password.html', token=token, error=None)


@auth_bp.route('/auth/google', methods=['POST'])
def google_web_login():
    """Verify Google Identity Services ID token and sign user into web session."""
    from services.google_auth import find_or_create_google_user, verify_google_id_token
    if _rate_limit_active() and _rate_limited(f"gweb:{_client_ip()}"):
        return jsonify(error='Çok fazla deneme. Lütfen 5 dakika sonra tekrar deneyin.'), 429
    body = request.get_json(silent=True) or {}
    credential = (body.get('credential') or request.form.get('credential') or '').strip()
    if not credential:
        return jsonify(error='Google oturum belirteci eksik.'), 400
    try:
        info = verify_google_id_token(credential)
        user, created = find_or_create_google_user(info)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    session.clear()
    session.permanent = True
    session['user_id'] = user.id
    session['username'] = user.username
    session['email'] = user.email
    next_url = body.get('next') or request.args.get('next') or '/'
    if not _is_safe_redirect_url(next_url):
        next_url = '/'
    return jsonify(ok=True, created=created, redirect=next_url), 200


@auth_bp.route('/auth/google/mobile', methods=['GET'])
def google_mobile_start():
    """Launch Google OAuth 2.0 Web flow from Android browser and return a Bearer token via deep link."""
    from services.google_auth import get_google_client_id
    cid = get_google_client_id()
    csec = os.environ.get('GOOGLE_CLIENT_SECRET', '').strip()
    if not cid or not csec:
        flash('Google ile mobil giriş henüz yapılandırılmadı.', 'warning')
        return redirect(url_for('auth.login'))
    state_nonce = secrets.token_urlsafe(24)
    session['_google_mobile_state'] = state_nonce
    base_url = (os.environ.get('FPU_PUBLIC_URL') or request.host_url).rstrip('/')
    redirect_uri = f"{base_url}{url_for('auth.google_mobile_callback', _external=False)}"
    params = urllib.parse.urlencode({
        'client_id': cid,
        'redirect_uri': redirect_uri,
        'response_type': 'code',
        'scope': 'openid email profile',
        'state': state_nonce,
        'prompt': 'select_account',
    })
    return redirect(f'https://accounts.google.com/o/oauth2/v2/auth?{params}')


@auth_bp.route('/auth/google/mobile/callback', methods=['GET'])
def google_mobile_callback():
    """Exchange Google OAuth code for ID token and bounce signed-in mobile user back to armakasam://."""
    import requests as _requests
    from routes._helpers import generate_api_token
    from models import ApiToken
    from services.google_auth import (
        find_or_create_google_user,
        get_google_client_id,
        verify_google_id_token,
    )
    expected_state = session.pop('_google_mobile_state', None)
    got_state = request.args.get('state', '')
    code = request.args.get('code', '').strip()
    if not expected_state or not got_state or not hmac.compare_digest(expected_state, got_state) or not code:
        return redirect('armakasam://google-auth?error=invalid_state')
    cid = get_google_client_id()
    csec = os.environ.get('GOOGLE_CLIENT_SECRET', '').strip()
    base_url = (os.environ.get('FPU_PUBLIC_URL') or request.host_url).rstrip('/')
    redirect_uri = f"{base_url}{url_for('auth.google_mobile_callback', _external=False)}"
    try:
        tok_resp = _requests.post(
            'https://oauth2.googleapis.com/token',
            data={
                'code': code,
                'client_id': cid,
                'client_secret': csec,
                'redirect_uri': redirect_uri,
                'grant_type': 'authorization_code',
            },
            timeout=15,
        )
        tok_data = tok_resp.json() if tok_resp.status_code == 200 else {}
        id_token = (tok_data.get('id_token') or '').strip()
        info = verify_google_id_token(id_token)
        user, _ = find_or_create_google_user(info)
    except Exception:
        return redirect('armakasam://google-auth?error=google_verify_failed')
    raw, digest, prefix = generate_api_token()
    db.session.add(ApiToken(user_id=user.id, name='Android Google Giriş', token_hash=digest, prefix=prefix))
    db.session.commit()
    qs = urllib.parse.urlencode({'token': raw, 'username': user.username, 'email': user.email, 'uid': str(user.id)})
    return redirect(f'armakasam://google-auth?{qs}')


@auth_bp.route('/logout', methods=['GET', 'POST'])
def logout():
    session.clear()
    return redirect(url_for('auth.login'))


def create_app(database_uri=None, engine_options=None):
    app = Flask(__name__)

    is_production = os.environ.get('FLASK_ENV', '').lower() == 'production'

    # --- Security hardening ---
    raw_uri = (
        database_uri
        or os.environ.get('FPU_DATABASE_URL')
        or os.environ.get('DATABASE_URI')
        or 'sqlite:///finance.db'
    ).strip()
    if raw_uri.lower().startswith('psql '):
        raw_uri = raw_uri[5:].strip()
    raw_uri = raw_uri.strip("'\"")
    # Normalize postgres:// → postgresql:// for SQLAlchemy compatibility.
    if raw_uri.startswith('postgres://'):
        raw_uri = raw_uri.replace('postgres://', 'postgresql://', 1)
    app.config['SQLALCHEMY_DATABASE_URI'] = raw_uri
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    secret_key = os.environ.get('FPU_SECRET_KEY', _INSECURE_DEFAULT_SECRET)
    if is_production and (not secret_key or secret_key == _INSECURE_DEFAULT_SECRET or len(secret_key) < 16):
        raise RuntimeError(
            'FPU_SECRET_KEY must be set to a strong secret (>=16 chars) in production'
        )
    app.config['SECRET_KEY'] = secret_key
    app.config['IS_PRODUCTION'] = is_production
    app.config['MAX_CONTENT_LENGTH'] = int(
        os.environ.get('FPU_MAX_UPLOAD_BYTES', 10 * 1024 * 1024)
    )
    merged_engine_opts = {}
    if raw_uri.startswith('postgresql'):
        # Keep pooled Neon/cloud Postgres connections resilient across idle auto-suspend.
        merged_engine_opts.update({'pool_pre_ping': True, 'pool_recycle': 300})
    if engine_options:
        merged_engine_opts.update(engine_options)
    if merged_engine_opts:
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = merged_engine_opts
    app.config['DEBUG'] = not is_production
    # Run in TESTING mode when an in-memory/ephemeral DB is requested, so
    # session & commit behaviour stays predictable in the test-suite.
    is_testing = bool(database_uri and database_uri.startswith('sqlite://'))
    app.config['TESTING'] = is_testing
    app.config['WTF_CSRF_ENABLED'] = not is_testing
    if is_production:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    db.init_app(app)

    # Structured app logging (console + optional rotating file).
    _setup_logging(app)

    # Initialize Flask-Mail if configured (SMTP env vars must be set).
    if MAIL_SUPPORTED:
        app.config.update(
            MAIL_SERVER=os.environ.get('FPU_SMTP_HOST', 'smtp.gmail.com'),
            MAIL_PORT=int(os.environ.get('FPU_SMTP_PORT', 587)),
            MAIL_USE_TLS=True,
            MAIL_USERNAME=os.environ.get('FPU_SMTP_USER', ''),
            MAIL_PASSWORD=os.environ.get('FPU_SMTP_PASS', ''),
            MAIL_DEFAULT_SENDER=os.environ.get(
                'FPU_EMAIL_FROM', os.environ.get('FPU_SMTP_USER', 'noreply@localhost')),
        )
        mail = Mail(app)
        app._mail = mail  # expose for _send_reset_email lookup


    # --- Session cookies ---
    app.config['SESSION_COOKIE_NAME'] = os.environ.get(
        'FPU_SESSION_COOKIE', 'fpu_session')
    app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=7)

    if is_production:
        app.config.update(
            SESSION_COOKIE_SECURE=True,
            SESSION_COOKIE_HTTPONLY=True,
            SESSION_COOKIE_SAMESITE='Lax',
        )
    else:
        app.config.update(
            SESSION_COOKIE_HTTPONLY=True,
            SESSION_COOKIE_SAMESITE='Lax',
        )

    # Register blueprints
    app.register_blueprint(auth_bp)
    app.register_blueprint(budgets_bp, url_prefix='/budgets')
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(accounts_bp, url_prefix='/accounts')
    app.register_blueprint(transactions_bp, url_prefix='/transactions')
    app.register_blueprint(payments_bp, url_prefix='/payments')
    app.register_blueprint(debts_bp, url_prefix='/debts')
    app.register_blueprint(discounts_bp)
    # Register the JSON API blueprint
    from routes.api import api_bp
    app.register_blueprint(api_bp, url_prefix='/api')
    app.register_blueprint(receipt_bp)
    app.register_blueprint(profile_bp, url_prefix='/profile')
    app.register_blueprint(goals_bp, url_prefix='/goals')
    app.register_blueprint(reports_bp, url_prefix='/reports')
    app.register_blueprint(recurring_bp, url_prefix='/recurring')
    app.register_blueprint(tools_bp, url_prefix='/tools')
    app.register_blueprint(categories_bp, url_prefix='/categories')
    app.register_blueprint(calendar_bp, url_prefix='/calendar')
    app.register_blueprint(assets_bp, url_prefix='/assets')
    app.register_blueprint(automation_bp)
    app.register_blueprint(assistant_bp)
    app.register_blueprint(shared_vaults_bp, url_prefix='/aile')

    # --- Content-Security-Policy header (production only, dev loosened) ---
    @app.after_request
    def _add_security_headers(resp):
        if is_production:
            resp.headers['Content-Security-Policy'] = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline' https://accounts.google.com/gsi/client; "
                "style-src 'self' 'unsafe-inline' https://accounts.google.com/gsi/style; "
                "img-src 'self' data: https:; "
                "connect-src 'self' https://accounts.google.com/gsi/; "
                "frame-src 'self' https://accounts.google.com/gsi/; "
                "object-src 'none'; frame-ancestors 'self'; base-uri 'self'"
            )
            resp.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'
        resp.headers['X-Content-Type-Options'] = 'nosniff'
        resp.headers['X-Frame-Options'] = 'SAMEORIGIN'
        resp.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        return resp

    # --- Global error handlers (400 / 404 / 413 / 500) ---
    @app.errorhandler(400)
    def bad_request(e):
        app.logger.warning('400 %s %s', request.method, request.path)
        if request.path.startswith('/api') or request.is_json:
            return jsonify(error=getattr(e, 'description', 'bad request')), 400
        return render_template('errors/400.html'), 400

    @app.errorhandler(404)
    def not_found(e):
        app.logger.warning('404 %s %s', request.method, request.path)
        if request.path.startswith('/api'):
            return jsonify(error='not found'), 404
        return render_template('errors/404.html'), 404

    @app.errorhandler(413)
    def payload_too_large(e):
        app.logger.warning('413 %s %s', request.method, request.path)
        if request.path.startswith('/api') or request.path.startswith('/receipts/upload'):
            return jsonify(error='dosya boyutu çok büyük (maks. 10 MB)'), 413
        flash('Yüklenen dosya çok büyük (maks. 10 MB).', 'error')
        return redirect(url_for('dashboard.dashboard'))

    @app.errorhandler(500)
    def server_error(e):
        # Always log the full traceback so a 500 is never silent.
        app.logger.exception('500 handling %s %s', request.method, request.path)
        db.session.rollback()
        if request.path.startswith('/api'):
            return jsonify(error='internal server error'), 500
        return render_template('errors/500.html'), 500

    @app.errorhandler(401)
    def unauthorized(e):
        return jsonify(error='authentication required'), 401

    # Log failed requests after response is generated.
    @app.after_request
    def _log_requests(resp):
        if resp.status_code >= 500:
            app.logger.error('%s %s -> %s', request.method,
                            request.path, resp.status_code)
        elif resp.status_code >= 400 and not request.path.startswith('/static'):
            app.logger.warning('%s %s -> %s', request.method,
                              request.path, resp.status_code)
        return resp

    # Protect all data routes
    protected_prefixes = (
        '/accounts', '/transactions', '/payments', '/debts', '/budgets',
        '/discounts', '/receipts', '/profile', '/goals', '/reports', '/recurring', '/tools', '/categories', '/calendar', '/assets', '/automation', '/asistan', '/assistant', '/aile',
    )
    protected_rules = ['/']

    def _is_protected(path):
        if path in protected_rules:
            return True
        for p in protected_prefixes:
            if path.startswith(p):
                return True
        return False

    @app.before_request
    def _before_request():
        # CSRF check for state-changing requests (disabled when WTF_CSRF_ENABLED is False).
        # Token-authenticated /api/* calls and stateless mobile login are exempt from session CSRF.
        is_token_api = (
            request.path.startswith('/api/')
            and (
                bool(request.headers.get('Authorization'))
                or bool(request.headers.get('X-API-Key'))
                or (
                    request.path in (
                        '/api/auth/token',
                        '/api/auth/register',
                        '/api/auth/forgot-password',
                        '/api/auth/google',
                        '/api/demo/assistant',
                    )
                    and not session.get('user_id')
                )
            )
        )
        if (request.method in ('POST', 'PUT', 'PATCH', 'DELETE')
                and current_app.config.get('WTF_CSRF_ENABLED', True)
                and not is_token_api):
            expected = session.get('_csrf_token')
            supplied = (
                request.form.get('csrf_token')
                or request.headers.get('X-CSRFToken')
                or request.headers.get('X-CSRF-Token')
            )
            if not expected or not supplied or not hmac.compare_digest(str(expected), str(supplied)):
                if request.path.startswith('/api') or request.is_json:
                    return jsonify(error='invalid or missing CSRF token'), 400
                abort(400, description='Invalid or missing CSRF token')

        # The JSON API exposes its own clean 401/403 errors — skip the blanket
        # HTML redirect for /api/* so clients get machine-readable responses.
        if request.path.startswith('/api'):
            return None
        if not _is_protected(request.path):
            return None
        if not session.get('user_id'):
            next_target = request.full_path.rstrip('?') or '/'
            return redirect(url_for('auth.login', next=next_target))

    # Inject current_user and csrf_token into every template context
    @app.context_processor
    def inject_user():
        user = None
        uid = session.get('user_id')
        if uid:
            try:
                user = db.session.get(User, uid)
            except Exception:
                db.session.rollback()
                user = None
        return {
            'current_user': user,
            'is_logged_in': bool(user),
            'csrf_token': _get_csrf_token,
        }

    # Register custom Jinja filters (consistent Turkish formatting & labels)
    _ACCOUNT_TYPE_TR = {
        'bank': 'Banka',
        'banka': 'Banka',
        'cash': 'Nakit',
        'nakit': 'Nakit',
        'creditcard': 'Kredi Kartı',
        'credit_card': 'Kredi Kartı',
        'credit card': 'Kredi Kartı',
        'kredi kartı': 'Kredi Kartı',
        'kredi karti': 'Kredi Kartı',
        'other': 'Diğer',
        'diğer': 'Diğer',
        'diger': 'Diğer',
    }
    _TXN_TYPE_TR = {
        'income': 'Gelir',
        'expense': 'Gider',
    }
    _ASSET_TYPE_TR = {
        'gold': 'Altın',
        'fx': 'Döviz',
        'stock': 'Hisse',
        'fund': 'Fon / BES',
        'crypto': 'Kripto',
        'other': 'Diğer',
    }

    def _format_tl(value):
        try:
            num = float(value if value is not None else 0)
        except (TypeError, ValueError):
            num = 0.0
        formatted = f"{num:,.2f}".replace(',', '_').replace('.', ',').replace('_', '.')
        return f"{formatted} ₺"

    def _format_tr_date(value):
        if value is None:
            return '-'
        if hasattr(value, 'strftime'):
            return value.strftime('%d.%m.%Y')
        return str(value)

    def _format_pct(value, decimals=1):
        try:
            num = float(value if value is not None else 0)
        except (TypeError, ValueError):
            num = 0.0
        return f"%{num:.{decimals}f}".replace('.', ',')

    app.jinja_env.filters['decode_uri'] = urllib.parse.unquote
    app.jinja_env.filters['tl'] = _format_tl
    app.jinja_env.filters['pct'] = _format_pct
    app.jinja_env.filters['tr_date'] = _format_tr_date
    app.jinja_env.filters['account_type_tr'] = lambda v: _ACCOUNT_TYPE_TR.get(str(v or '').strip().lower(), v or '-')
    app.jinja_env.filters['txn_type_tr'] = lambda v: _TXN_TYPE_TR.get(v, v or '-')
    app.jinja_env.filters['asset_type_tr'] = lambda v: _ASSET_TYPE_TR.get(str(v or '').strip().lower(), v or '-')

    @app.context_processor
    def inject_globals():
        from services.google_auth import get_google_client_id
        tr_today = (datetime.now(timezone.utc) + timedelta(hours=3)).date()
        return {
            'today': tr_today,
            'google_client_id': get_google_client_id(),
            'app_brand': 'ARMA Kasam',
        }

    # PWA & browser root assets (eliminates 404 noise in Render logs)
    @app.route('/manifest.json')
    def manifest_json():
        return send_from_directory(os.path.dirname(__file__), 'manifest.json')

    @app.route('/sw.js')
    def service_worker():
        return send_from_directory(os.path.dirname(__file__), 'sw.js')

    @app.route('/favicon.ico')
    def favicon_ico():
        return send_from_directory(os.path.join(os.path.dirname(__file__), 'static'), 'favicon.ico')

    @app.route('/apple-touch-icon.png')
    @app.route('/apple-touch-icon-precomposed.png')
    def apple_touch_icon_root():
        return send_from_directory(os.path.join(os.path.dirname(__file__), 'static'), 'apple-touch-icon.png')

    @app.route('/robots.txt')
    def robots_txt():
        return Response(
            "User-agent: *\nAllow: /indir\nAllow: /download\nAllow: /login\nAllow: /register\nAllow: /privacy\nAllow: /account-deletion\nDisallow: /api/\n",
            mimetype='text/plain; charset=utf-8',
        )

    with app.app_context():
        db.create_all()
        _ensure_v140_columns()

    return app


# Module-level app instance so Gunicorn can use "personal_finance_tracker.app:app".
app = create_app()


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 5000)), debug=True)


