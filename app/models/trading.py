"""
Trading Models: Recommendation, Order, Trade, Position
"""
from app import db
from datetime import datetime
import enum


class RiskCategory(enum.Enum):
    LOW = 'low'
    MEDIUM = 'medium'
    HIGH = 'high'


class RecommendationStatus(enum.Enum):
    DRAFT = 'draft'
    PUBLISHED = 'published'
    EXPIRED = 'expired'
    CANCELLED = 'cancelled'


class Recommendation(db.Model):
    __tablename__ = 'recommendations'

    id = db.Column(db.Integer, primary_key=True)
    symbol = db.Column(db.String(50), nullable=False, index=True)
    exchange = db.Column(db.String(20), default='NSE', nullable=False)
    entry_price = db.Column(db.Numeric(12, 2), nullable=False)
    target_price = db.Column(db.Numeric(12, 2), nullable=False)
    stop_loss = db.Column(db.Numeric(12, 2), nullable=False)
    trailing_stop_pct = db.Column(db.Numeric(5, 2), default=5.00)  # percentage
    quantity_suggested = db.Column(db.Integer, nullable=True)  # unused: see RiskManager.position_size
    external_id = db.Column(db.String(100), nullable=True)  # sender's ID, for recommendations from the API
    risk_category = db.Column(db.Enum(RiskCategory), default=RiskCategory.MEDIUM)
    reasoning = db.Column(db.Text, nullable=True)
    ai_analysis = db.Column(db.Text, nullable=True)
    status = db.Column(db.Enum(RecommendationStatus), default=RecommendationStatus.DRAFT, index=True)
    publish_date = db.Column(db.DateTime, nullable=True)
    expiry_date = db.Column(db.DateTime, nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    notification_sent = db.Column(db.Boolean, default=False)

    orders = db.relationship('Order', backref='recommendation', lazy='dynamic')

    __table_args__ = (
        db.Index('idx_rec_status_date', 'status', 'publish_date'),
        db.Index('uq_rec_external_id', 'external_id', unique=True),
    )

    def __repr__(self):
        return f'<Recommendation {self.symbol} @ {self.entry_price}>'


class OrderStatus(enum.Enum):
    PENDING = 'pending'
    PLACED = 'placed'
    PARTIAL = 'partial'
    COMPLETE = 'complete'
    CANCELLED = 'cancelled'
    REJECTED = 'rejected'
    FAILED = 'failed'


class OrderType(enum.Enum):
    BUY = 'BUY'
    SELL = 'SELL'


class Order(db.Model):
    __tablename__ = 'orders'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    recommendation_id = db.Column(db.Integer, db.ForeignKey('recommendations.id'), nullable=True, index=True)
    broker_account_id = db.Column(db.Integer, db.ForeignKey('broker_accounts.id'), nullable=False)
    
    broker_order_id = db.Column(db.String(100), nullable=True, index=True)  # ID from broker
    symbol = db.Column(db.String(50), nullable=False, index=True)
    exchange = db.Column(db.String(20), default='NSE')
    order_type = db.Column(db.Enum(OrderType), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    price = db.Column(db.Numeric(12, 2), nullable=True)  # None = market order
    trigger_price = db.Column(db.Numeric(12, 2), nullable=True)
    executed_price = db.Column(db.Numeric(12, 2), nullable=True)
    executed_quantity = db.Column(db.Integer, default=0)
    status = db.Column(db.Enum(OrderStatus), default=OrderStatus.PENDING, index=True)
    
    is_stoploss = db.Column(db.Boolean, default=False)
    is_trailing = db.Column(db.Boolean, default=False)
    idempotency_key = db.Column(db.String(100), unique=True, nullable=True)
    
    retry_count = db.Column(db.Integer, default=0)
    error_message = db.Column(db.Text, nullable=True)
    
    placed_at = db.Column(db.DateTime, nullable=True)
    executed_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        db.Index('idx_order_user_status', 'user_id', 'status'),
        db.Index('idx_order_symbol', 'symbol', 'created_at'),
    )

    def __repr__(self):
        return f'<Order {self.order_type.value} {self.symbol} qty={self.quantity}>'


class TradeStatus(enum.Enum):
    OPEN = 'open'
    CLOSED = 'closed'
    PARTIALLY_CLOSED = 'partially_closed'


# Trades that still hold shares
ACTIVE_TRADE_STATUSES = (TradeStatus.OPEN, TradeStatus.PARTIALLY_CLOSED)


class Trade(db.Model):
    __tablename__ = 'trades'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    recommendation_id = db.Column(db.Integer, db.ForeignKey('recommendations.id'), nullable=True)
    buy_order_id = db.Column(db.Integer, db.ForeignKey('orders.id'), nullable=False)
    sell_order_id = db.Column(db.Integer, db.ForeignKey('orders.id'), nullable=True)
    
    symbol = db.Column(db.String(50), nullable=False, index=True)
    exchange = db.Column(db.String(20), default='NSE')
    quantity = db.Column(db.Integer, nullable=False)
    buy_price = db.Column(db.Numeric(12, 2), nullable=False)
    sell_price = db.Column(db.Numeric(12, 2), nullable=True)
    
    current_tsl = db.Column(db.Numeric(12, 2), nullable=True)  # current trailing stop loss price
    tsl_percentage = db.Column(db.Numeric(5, 2), nullable=True)
    highest_price_seen = db.Column(db.Numeric(12, 2), nullable=True)
    
    pnl = db.Column(db.Numeric(12, 2), nullable=True)
    pnl_pct = db.Column(db.Numeric(8, 4), nullable=True)
    status = db.Column(db.Enum(TradeStatus), default=TradeStatus.OPEN, index=True)
    
    opened_at = db.Column(db.DateTime, default=datetime.utcnow)
    closed_at = db.Column(db.DateTime, nullable=True)
    last_tsl_update = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.Index('idx_trade_user_status', 'user_id', 'status'),
        db.Index('idx_trade_symbol', 'symbol'),
    )

    def __repr__(self):
        return f'<Trade {self.symbol} qty={self.quantity} status={self.status.value}>'


class UserPosition(db.Model):
    __tablename__ = 'user_positions'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    broker_account_id = db.Column(db.Integer, db.ForeignKey('broker_accounts.id'), nullable=False)
    symbol = db.Column(db.String(50), nullable=False)
    exchange = db.Column(db.String(20), default='NSE')
    quantity = db.Column(db.Integer, nullable=False)
    average_price = db.Column(db.Numeric(12, 2), nullable=False)
    current_price = db.Column(db.Numeric(12, 2), nullable=True)
    pnl = db.Column(db.Numeric(12, 2), nullable=True)
    last_updated = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint('user_id', 'broker_account_id', 'symbol', name='uq_position'),
    )


class NotificationChannel(enum.Enum):
    TELEGRAM = 'telegram'
    EMAIL = 'email'
    SMS = 'sms'
    WHATSAPP = 'whatsapp'


class NotificationStatus(enum.Enum):
    PENDING = 'pending'
    SENT = 'sent'
    FAILED = 'failed'


class Notification(db.Model):
    __tablename__ = 'notifications'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, index=True)
    channel = db.Column(db.Enum(NotificationChannel), nullable=False)
    message = db.Column(db.Text, nullable=False)
    subject = db.Column(db.String(255), nullable=True)
    recipient = db.Column(db.String(255), nullable=True)  # chat_id, email, phone
    status = db.Column(db.Enum(NotificationStatus), default=NotificationStatus.PENDING)
    error_message = db.Column(db.Text, nullable=True)
    sent_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.Index('idx_notif_user_status', 'user_id', 'status'),
    )


class AuditLog(db.Model):
    __tablename__ = 'audit_logs'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True, index=True)
    action = db.Column(db.String(100), nullable=False, index=True)
    entity_type = db.Column(db.String(50), nullable=True)
    entity_id = db.Column(db.Integer, nullable=True)
    details = db.Column(db.JSON, nullable=True)
    ip_address = db.Column(db.String(45), nullable=True)
    user_agent = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    __table_args__ = (
        db.Index('idx_audit_action_date', 'action', 'created_at'),
    )


class PortfolioSnapshot(db.Model):
    __tablename__ = 'portfolio_snapshots'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False, index=True)
    snapshot_date = db.Column(db.Date, nullable=False)
    total_value = db.Column(db.Numeric(15, 2), nullable=True)
    invested_value = db.Column(db.Numeric(15, 2), nullable=True)
    pnl = db.Column(db.Numeric(12, 2), nullable=True)
    pnl_pct = db.Column(db.Numeric(8, 4), nullable=True)
    holdings_json = db.Column(db.JSON, nullable=True)
    analysis_json = db.Column(db.JSON, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint('user_id', 'snapshot_date', name='uq_user_snapshot_date'),
    )


class SchedulerJob(db.Model):
    __tablename__ = 'scheduler_jobs'

    id = db.Column(db.Integer, primary_key=True)
    job_name = db.Column(db.String(100), nullable=False, index=True)
    job_type = db.Column(db.String(50), nullable=False)
    status = db.Column(db.String(20), default='pending', index=True)
    started_at = db.Column(db.DateTime, nullable=True)
    completed_at = db.Column(db.DateTime, nullable=True)
    result = db.Column(db.JSON, nullable=True)
    error_message = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
