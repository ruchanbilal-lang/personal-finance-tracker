from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()

MONEY_QUANT = Decimal('0.01')
QTY_QUANT = Decimal('0.0001')


def to_money(value) -> Decimal:
    """Convert any numeric/string value to a 2-decimal-place Decimal."""
    if value is None:
        return Decimal('0.00')
    if isinstance(value, Decimal):
        return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return Decimal(str(value)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def to_quantity(value) -> Decimal:
    """Convert any numeric/string quantity to a 4-decimal-place Decimal."""
    if value is None:
        return Decimal('0.0000')
    if isinstance(value, Decimal):
        return value.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
    return Decimal(str(value)).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)


class MoneyType(db.TypeDecorator):
    """Stores monetary values as NUMERIC(12, 2) and exposes exact Decimal in Python."""
    impl = db.Numeric(12, 2, asdecimal=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return to_money(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return to_money(value)


class QuantityType(db.TypeDecorator):
    """Stores asset quantities as NUMERIC(16, 4) and exposes exact Decimal in Python."""
    impl = db.Numeric(16, 4, asdecimal=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return to_quantity(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return to_quantity(value)


def _utcnow_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), nullable=False, unique=True)
    email = db.Column(db.String(120), nullable=False, unique=True)
    password_hash = db.Column(db.String(256), nullable=False)
    created_at = db.Column(db.DateTime, default=_utcnow_naive)
    password_reset_token = db.Column(db.String(64), nullable=True)
    password_reset_sent_at = db.Column(db.DateTime, nullable=True)
    google_sub = db.Column(db.String(64), nullable=True, unique=True)

    # Relationships
    accounts = db.relationship('Account', backref='owner', lazy=True, cascade='all, delete-orphan')
    transactions = db.relationship('Transaction', backref='owner', lazy=True, cascade='all, delete-orphan')
    upcoming_payments = db.relationship('UpcomingPayment', backref='owner', lazy=True, cascade='all, delete-orphan')
    budgets = db.relationship('Budget', backref='owner', lazy=True, cascade='all, delete-orphan')
    savings_goals = db.relationship('SavingsGoal', backref='owner', lazy=True, cascade='all, delete-orphan')
    recurring_transactions = db.relationship('RecurringTransaction', backref='owner', lazy=True, cascade='all, delete-orphan')
    assets = db.relationship('Asset', backref='owner', lazy=True, cascade='all, delete-orphan')
    api_tokens = db.relationship('ApiToken', backref='owner', lazy=True, cascade='all, delete-orphan')
    sms_inbox = db.relationship('SmsInbox', backref='owner', lazy=True, cascade='all, delete-orphan')
    shared_vault_memberships = db.relationship('SharedVaultMember', backref='user', lazy=True, cascade='all, delete-orphan')
    shared_vault_transactions = db.relationship('SharedVaultTransaction', backref='author', lazy=True, cascade='all, delete-orphan')

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Account(db.Model):
    __tablename__ = 'accounts'
    __table_args__ = (
        db.Index('ix_accounts_user_id', 'user_id'),
    )
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    type = db.Column(db.String(50), nullable=False)
    is_default = db.Column(db.Boolean, default=False, nullable=False)
    initial_balance = db.Column(MoneyType, default=Decimal('0.00'), nullable=False)
    current_balance = db.Column(MoneyType, default=Decimal('0.00'), nullable=False)
    credit_limit = db.Column(MoneyType, nullable=True)
    statement_day = db.Column(db.Integer, nullable=True)     # 1-31 credit card statement cut-off day
    due_day = db.Column(db.Integer, nullable=True)           # 1-31 credit card payment due day
    min_payment_rate = db.Column(db.Integer, nullable=True)  # Optional 1-100% override; None = Turkish BDDK rule (20%/40%)
    transactions = db.relationship('Transaction', backref='account', lazy=True, cascade='all, delete-orphan')
    recurring_transactions = db.relationship('RecurringTransaction', backref='account', lazy=True, cascade='all, delete-orphan')


class Transaction(db.Model):
    __tablename__ = 'transactions'
    __table_args__ = (
        db.Index('ix_transactions_user_date', 'user_id', 'date'),
        db.Index('ix_transactions_user_category', 'user_id', 'category'),
    )
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    account_id = db.Column(db.Integer, db.ForeignKey('accounts.id', ondelete='CASCADE'), nullable=False)
    type = db.Column(db.String(10), nullable=False)  # 'income' or 'expense'
    amount = db.Column(MoneyType, nullable=False)
    category = db.Column(db.String(50), nullable=False)
    description = db.Column(db.String(200))
    person_name = db.Column(db.String(100))
    scope = db.Column(db.String(16), default='personal', nullable=False)  # 'personal' | 'business'
    date = db.Column(db.Date, nullable=False)


class UpcomingPayment(db.Model):
    __tablename__ = 'upcoming_payments'
    __table_args__ = (
        db.Index('ix_upcoming_payments_user_status_due', 'user_id', 'status', 'due_date'),
    )
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    title = db.Column(db.String(100), nullable=False)
    amount = db.Column(MoneyType, nullable=False)
    paid_amount = db.Column(MoneyType, default=Decimal('0.00'), nullable=False)
    due_date = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(10), default='pending')  # 'pending' or 'paid'
    category = db.Column(db.String(50), nullable=False)
    direction = db.Column(db.String(12), default='payable', nullable=False)  # 'payable' | 'receivable'
    counterparty = db.Column(db.String(100), nullable=True)
    is_recurring = db.Column(db.Boolean, default=False, nullable=False)

    @property
    def remaining_amount(self) -> Decimal:
        rem = to_money(self.amount) - to_money(self.paid_amount or 0)
        return rem if rem > Decimal('0.00') else Decimal('0.00')


class Budget(db.Model):
    __tablename__ = 'budgets'
    __table_args__ = (
        db.Index('ix_budgets_user_month', 'user_id', 'month'),
    )
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    category = db.Column(db.String(50), nullable=False)
    limit_amount = db.Column(MoneyType, nullable=False)
    month = db.Column(db.Date, nullable=False)


class SavingsGoal(db.Model):
    __tablename__ = 'savings_goals'
    __table_args__ = (
        db.Index('ix_savings_goals_user_id', 'user_id'),
    )
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    target_amount = db.Column(MoneyType, nullable=False)
    current_amount = db.Column(MoneyType, default=Decimal('0.00'), nullable=False)
    target_date = db.Column(db.Date, nullable=True)
    category = db.Column(db.String(50), default='Birikim', nullable=False)
    created_at = db.Column(db.DateTime, default=_utcnow_naive)


class RecurringTransaction(db.Model):
    __tablename__ = 'recurring_transactions'
    __table_args__ = (
        db.Index('ix_recurring_txns_user_active_next', 'user_id', 'active', 'next_run_date'),
    )
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    account_id = db.Column(db.Integer, db.ForeignKey('accounts.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    type = db.Column(db.String(10), nullable=False)  # 'income' or 'expense'
    amount = db.Column(MoneyType, nullable=False)
    category = db.Column(db.String(50), nullable=False)
    description = db.Column(db.String(200), nullable=True)
    day_of_month = db.Column(db.Integer, default=1, nullable=False)
    next_run_date = db.Column(db.Date, nullable=False)
    active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=_utcnow_naive)


class Asset(db.Model):
    """Non-cash portfolio holding (Gold, FX, Stocks, Funds, Crypto, BES)."""
    __tablename__ = 'assets'
    __table_args__ = (
        db.Index('ix_assets_user_id', 'user_id'),
    )
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    asset_type = db.Column(db.String(40), default='gold', nullable=False)  # gold|fx|stock|fund|crypto|other
    symbol = db.Column(db.String(20), nullable=True)
    quantity = db.Column(QuantityType, default=Decimal('0.0000'), nullable=False)
    unit_cost = db.Column(MoneyType, default=Decimal('0.00'), nullable=False)
    current_price = db.Column(MoneyType, default=Decimal('0.00'), nullable=False)
    storage_type = db.Column(db.String(20), default='bank', nullable=False)  # 'bank' | 'physical'
    notes = db.Column(db.String(240), nullable=True)
    updated_at = db.Column(db.DateTime, default=_utcnow_naive, onupdate=_utcnow_naive)

    @property
    def total_cost(self) -> Decimal:
        return to_money(to_quantity(self.quantity) * to_money(self.unit_cost))

    @property
    def current_value(self) -> Decimal:
        return to_money(to_quantity(self.quantity) * to_money(self.current_price))

    @property
    def profit_loss(self) -> Decimal:
        return self.current_value - self.total_cost

    @property
    def profit_loss_pct(self):
        cost = self.total_cost
        if cost <= 0:
            return None
        return float((self.profit_loss / cost) * 100)


class ApiToken(db.Model):
    """Personal automation key (iPhone Shortcuts / Android MacroDroid / future mobile app).

    Only the SHA-256 hash is stored; the plain token is shown to the user exactly once.
    """
    __tablename__ = 'api_tokens'
    __table_args__ = (
        db.Index('ix_api_tokens_user_id', 'user_id'),
    )
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    name = db.Column(db.String(80), nullable=False)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    prefix = db.Column(db.String(16), nullable=False)
    created_at = db.Column(db.DateTime, default=_utcnow_naive)
    last_used_at = db.Column(db.DateTime, nullable=True)
    revoked = db.Column(db.Boolean, default=False, nullable=False)


class SmsInbox(db.Model):
    """Bank SMS forwarded automatically by the user's phone, waiting for 1-click review."""
    __tablename__ = 'sms_inbox'
    __table_args__ = (
        db.Index('ix_sms_inbox_user_status', 'user_id', 'status'),
    )
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    raw_text = db.Column(db.String(2000), nullable=False)
    source = db.Column(db.String(40), default='api', nullable=False)
    status = db.Column(db.String(12), default='pending', nullable=False)  # pending|imported|ignored
    received_at = db.Column(db.DateTime, default=_utcnow_naive, nullable=False)


class SharedVault(db.Model):
    """Family / Couple Shared Household Budget Vault (Aile & Ortak Kasa)."""
    __tablename__ = 'shared_vaults'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    invite_code = db.Column(db.String(16), nullable=False, unique=True, index=True)
    owner_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=_utcnow_naive, nullable=False)

    members = db.relationship(
        'SharedVaultMember', backref='vault', lazy=True, cascade='all, delete-orphan'
    )
    transactions = db.relationship(
        'SharedVaultTransaction', backref='vault', lazy=True, cascade='all, delete-orphan'
    )


class SharedVaultMember(db.Model):
    """Membership join table between User and SharedVault."""
    __tablename__ = 'shared_vault_members'
    __table_args__ = (
        db.UniqueConstraint('vault_id', 'user_id', name='uq_shared_vault_member'),
        db.Index('ix_shared_vault_members_user', 'user_id'),
    )
    id = db.Column(db.Integer, primary_key=True)
    vault_id = db.Column(db.Integer, db.ForeignKey('shared_vaults.id', ondelete='CASCADE'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    role = db.Column(db.String(16), default='member', nullable=False)  # 'owner' | 'member'
    joined_at = db.Column(db.DateTime, default=_utcnow_naive, nullable=False)


class SharedVaultTransaction(db.Model):
    """Income/expense entry inside a SharedVault, attributed to the contributing member."""
    __tablename__ = 'shared_vault_transactions'
    __table_args__ = (
        db.Index('ix_shared_vault_txns_vault_date', 'vault_id', 'date'),
    )
    id = db.Column(db.Integer, primary_key=True)
    vault_id = db.Column(db.Integer, db.ForeignKey('shared_vaults.id', ondelete='CASCADE'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    type = db.Column(db.String(10), nullable=False)  # 'income' | 'expense'
    amount = db.Column(MoneyType, nullable=False)
    category = db.Column(db.String(50), nullable=False)
    description = db.Column(db.String(200), default='', nullable=False)
    date = db.Column(db.Date, nullable=False)
    created_at = db.Column(db.DateTime, default=_utcnow_naive, nullable=False)


class PromoDeal(db.Model):
    """Market catalog item scraped by the background scheduler.

    Fields:
        market        – 'BIM', 'A101', 'SOK', 'MIGROS'
        product       – product name (from OCR or structured HTML)
        price         – parsed numeric price in TL (nullable if not found)
        discount_pct  – parsed discount percentage (nullable)
        image_url     – source image URL (brochure thumbnail)
        ocr_text      – raw OCR output (for audit / fallback display)
        source_page   – URL the deal was scraped from
        scraped_at    – ISO timestamp of the last scrape
        user_id       – NULL = global/system deal; set = user-submitted deal

    All writes go through a guarded helper that rolls back on error
    to keep the catalogue consistent with the main database.
    """
    __tablename__ = 'promo_deals'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    market = db.Column(db.String(20), nullable=False, index=True)
    product = db.Column(db.String(200), nullable=False, index=True)
    price = db.Column(MoneyType, nullable=True)
    discount_pct = db.Column(db.Float, nullable=True)
    image_url = db.Column(db.Text, nullable=True)
    ocr_text = db.Column(db.Text, nullable=True)
    source_page = db.Column(db.Text, nullable=True)
    scraped_at = db.Column(db.DateTime, default=_utcnow_naive, nullable=False, index=True)

    def __repr__(self):
        return f"<PromoDeal {self.market}:{self.product} @ {self.price}>"


def save_promo_deals(deals, session=None):
    """Persist a batch of promo deals atomically.

    deals: list of dicts with keys matching PromoDeal fields.
    Returns a list of created PromoDeal instances; rolls back the whole
    transaction on any DB error so the catalogue stays consistent.
    """
    target_session = session or db.session
    try:
        created = []
        for d in deals:
            deal = PromoDeal(
                market=(d.get('market') or '').upper() or 'UNKNOWN',
                product=d.get('product') or 'Bilinmeyen Ürün',
                price=d.get('price'),
                discount_pct=d.get('discount_pct'),
                image_url=d.get('image_url'),
                ocr_text=d.get('ocr_text'),
                source_page=d.get('source_page'),
                user_id=d.get('user_id'),
            )
            target_session.add(deal)
            created.append(deal)
        target_session.commit()
        return created
    except Exception:
        target_session.rollback()
        raise


