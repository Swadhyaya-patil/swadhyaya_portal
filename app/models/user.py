"""
User Model
"""
from app import db, login_manager
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime
import enum


class UserRole(enum.Enum):
    USER = 'user'
    ADMIN = 'admin'
    SUPERADMIN = 'superadmin'


class User(UserMixin, db.Model):
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    username = db.Column(db.String(100), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    full_name = db.Column(db.String(200), nullable=True)
    phone = db.Column(db.String(20), nullable=True)
    role = db.Column(db.Enum(UserRole), default=UserRole.USER, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    is_verified = db.Column(db.Boolean, default=False, nullable=False)
    auto_trading_enabled = db.Column(db.Boolean, default=False, nullable=False)
    
    # Position sizing, set by an admin. Until both are set, trades are for 1 share.
    trading_capital = db.Column(db.Numeric(14, 2), nullable=True)
    max_trade_pct = db.Column(db.Numeric(5, 2), nullable=True)  # % of capital per recommendation

    # Notification preferences
    notify_telegram = db.Column(db.Boolean, default=True)
    notify_email = db.Column(db.Boolean, default=True)
    telegram_chat_id = db.Column(db.String(100), nullable=True)

    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    last_login = db.Column(db.DateTime, nullable=True)

    # Relationships
    broker_accounts = db.relationship('BrokerAccount', backref='user', lazy='dynamic', cascade='all, delete-orphan')
    orders = db.relationship('Order', backref='user', lazy='dynamic')
    trades = db.relationship('Trade', backref='user', lazy='dynamic')
    notifications = db.relationship('Notification', backref='user', lazy='dynamic')
    positions = db.relationship('UserPosition', backref='user', lazy='dynamic')

    def set_password(self, password):
        self.password_hash = generate_password_hash(password, method='pbkdf2:sha256:260000')

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def is_admin(self):
        return self.role in [UserRole.ADMIN, UserRole.SUPERADMIN]

    @property
    def max_trade_amount(self):
        """Most this user may spend on one recommendation, or None if not configured."""
        if self.trading_capital is None or self.max_trade_pct is None:
            return None
        return self.trading_capital * self.max_trade_pct / 100

    def __repr__(self):
        return f'<User {self.email}>'
