"""Google One-Tap / Sign-In with Google ID-token verification & user provisioning.

Activated automatically once `GOOGLE_CLIENT_ID` (and optionally `GOOGLE_CLIENT_IDS`
for multiple Web/Android OAuth client IDs) is set in the environment.
"""
import os
import secrets
import time
from decimal import Decimal
import requests
from models import Account, User, db

_VALID_ISSUERS = {'accounts.google.com', 'https://accounts.google.com'}


def get_google_client_id() -> str:
    """Return the primary Web Google OAuth Client ID, or empty string if unconfigured."""
    return os.environ.get('GOOGLE_CLIENT_ID', '').strip()


def get_allowed_google_client_ids() -> set[str]:
    """Return all accepted Google OAuth audience IDs (Web + Android)."""
    ids = set()
    primary = get_google_client_id()
    if primary:
        ids.add(primary)
    extra = os.environ.get('GOOGLE_CLIENT_IDS', '').strip()
    if extra:
        for part in extra.split(','):
            p = part.strip()
            if p:
                ids.add(p)
    return ids


def is_google_auth_configured() -> bool:
    return bool(get_allowed_google_client_ids())


def _fetch_google_tokeninfo(id_token: str) -> dict:
    """Verify a Google ID token via Google's official tokeninfo endpoint."""
    resp = requests.get(
        'https://oauth2.googleapis.com/tokeninfo',
        params={'id_token': id_token},
        timeout=10,
    )
    if resp.status_code != 200:
        raise ValueError('Google oturum doğrulaması başarısız oldu.')
    return resp.json()


def verify_google_id_token(id_token: str) -> dict:
    """Validate audience, issuer, expiry, and verified email on a Google ID token."""
    allowed = get_allowed_google_client_ids()
    if not allowed:
        raise ValueError('Google ile giriş bu sunucuda henüz yapılandırılmadı.')
    token = (id_token or '').strip()
    if not token or len(token) < 20:
        raise ValueError('Geçersiz Google kimlik belirteci.')

    payload = _fetch_google_tokeninfo(token)
    aud = str(payload.get('aud') or '').strip()
    iss = str(payload.get('iss') or '').strip()
    sub = str(payload.get('sub') or '').strip()
    email = str(payload.get('email') or '').strip().lower()
    email_verified = str(payload.get('email_verified') or '').strip().lower() in ('true', '1')
    try:
        exp = int(payload.get('exp') or 0)
    except (TypeError, ValueError):
        exp = 0

    if aud not in allowed:
        raise ValueError('Google istemci kimliği (aud) eşleşmiyor.')
    if iss and iss not in _VALID_ISSUERS:
        raise ValueError('Geçersiz Google token yayıncısı.')
    if exp and exp < int(time.time()) - 30:
        raise ValueError('Google oturum belirtecinin süresi dolmuş.')
    if not sub or not email or not email_verified:
        raise ValueError('Doğrulanmış bir Google e-posta adresi gerekli.')

    return {
        'sub': sub,
        'email': email,
        'name': str(payload.get('name') or '').strip(),
    }


def find_or_create_google_user(info: dict) -> tuple[User, bool]:
    """Find existing user by `google_sub` or verified email, or create a fresh user.

    Returns `(user, created)`.
    """
    from app import generate_username_from_email

    sub = info['sub']
    email = info['email'].lower()

    user = User.query.filter_by(google_sub=sub).first()
    if user is not None:
        return user, False

    user = User.query.filter(db.func.lower(User.email) == email).first()
    if user is not None:
        user.google_sub = sub
        db.session.commit()
        return user, False

    username = generate_username_from_email(email)
    user = User(username=username, email=email, google_sub=sub)
    # Unguessable random password hash (user can later set/reset password anytime via email).
    user.set_password(secrets.token_urlsafe(32))
    db.session.add(user)
    db.session.flush()
    db.session.add(Account(
        user_id=user.id,
        name='Nakit Cüzdan',
        type='cash',
        is_default=True,
        initial_balance=Decimal('0.00'),
        current_balance=Decimal('0.00'),
    ))
    db.session.commit()
    return user, True
