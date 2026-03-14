"""
Broker Account Model
"""
from app import db
from datetime import datetime
import enum


class BrokerName(enum.Enum):
    ANGELONE = 'angelone'
    ZERODHA = 'zerodha'
    UPSTOX = 'upstox'


class BrokerAccount(db.Model):
    __tablename__ = 'broker_accounts'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    broker_name = db.Column(db.Enum(BrokerName), nullable=False)
    client_id = db.Column(db.String(100), nullable=False)
    
    # Encrypted credentials (stored using Fernet symmetric encryption)
    encrypted_api_key = db.Column(db.Text, nullable=True)
    encrypted_password = db.Column(db.Text, nullable=True)
    encrypted_totp_secret = db.Column(db.Text, nullable=True)
    encrypted_access_token = db.Column(db.Text, nullable=True)
    
    token_expiry = db.Column(db.DateTime, nullable=True)
    is_active = db.Column(db.Boolean, default=True)
    is_verified = db.Column(db.Boolean, default=False)
    
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint('user_id', 'broker_name', name='uq_user_broker'),
        db.Index('idx_broker_user_active', 'user_id', 'is_active'),
    )

    def __repr__(self):
        return f'<BrokerAccount {self.broker_name.value} for user {self.user_id}>'
