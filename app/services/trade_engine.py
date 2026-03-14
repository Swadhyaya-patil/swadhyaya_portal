"""
Production Trading Engine
Components: TradeExecutor, RiskManager, OrderManager, MarketDataHandler
"""
from app import db
from app.models import (
    Order, Trade, Recommendation, BrokerAccount, Notification,
    OrderStatus, OrderType, TradeStatus, RecommendationStatus,
    NotificationChannel
)
from app.brokers.factory import get_broker
from app.brokers.base import OrderRequest
from app.notifications.telegram import send_telegram_message
from datetime import datetime, timedelta
from decimal import Decimal
import uuid
import time
import logging

logger = logging.getLogger(__name__)


class MarketDataHandler:
    """Handles LTP fetching with caching."""

    def __init__(self, broker):
        self.broker = broker
        self._cache = {}
        self._cache_ttl = 30  # seconds

    def get_ltp(self, symbol: str, exchange: str = 'NSE') -> float:
        cache_key = f"{exchange}:{symbol}"
        cached = self._cache.get(cache_key)
        if cached and (time.time() - cached['ts']) < self._cache_ttl:
            return cached['price']

        price = self.broker.get_ltp(symbol, exchange)
        if price:
            self._cache[cache_key] = {'price': price, 'ts': time.time()}
        return price or 0.0


class RiskManager:
    """Validates trades against risk rules before execution."""

    MAX_POSITION_PCT = 0.20   # max 20% of portfolio in one stock
    MIN_FUNDS_BUFFER = 5000   # keep at least ₹5000 free

    def __init__(self, broker):
        self.broker = broker

    def can_place_order(self, symbol: str, quantity: int, price: float) -> tuple[bool, str]:
        """Returns (can_place, reason)."""
        try:
            funds = self.broker.get_funds()
            available = funds.get('available_cash', 0)
            order_value = quantity * price

            if available < order_value + self.MIN_FUNDS_BUFFER:
                return False, f"Insufficient funds. Available: ₹{available:.2f}, Required: ₹{order_value:.2f}"

            return True, "OK"
        except Exception as e:
            logger.exception(f"RiskManager error: {e}")
            return False, f"Risk check failed: {str(e)}"

    def calculate_tsl_price(self, current_price: float, tsl_pct: float) -> float:
        """Calculate trailing stop loss price."""
        return round(current_price * (1 - tsl_pct / 100), 2)

    def should_update_tsl(self, trade: Trade, current_price: float) -> tuple[bool, float]:
        """
        Returns (should_update, new_tsl_price).
        TSL only moves UP, never down.
        """
        if not trade.current_tsl or not trade.tsl_percentage:
            return False, 0.0

        new_tsl = self.calculate_tsl_price(current_price, float(trade.tsl_percentage))
        if new_tsl > float(trade.current_tsl):
            return True, new_tsl
        return False, float(trade.current_tsl)


class OrderManager:
    """Manages order lifecycle with idempotency and retry logic."""

    MAX_RETRIES = 3
    RETRY_DELAY = 5  # seconds

    def __init__(self, broker, db_session):
        self.broker = broker
        self.db = db_session

    def create_idempotency_key(self, user_id: int, symbol: str, order_type: str) -> str:
        date_str = datetime.utcnow().strftime('%Y%m%d')
        return f"{user_id}_{symbol}_{order_type}_{date_str}_{uuid.uuid4().hex[:8]}"

    def place_with_retry(self, order_request: OrderRequest, db_order: Order) -> Order:
        """Place order with exponential backoff retry."""
        for attempt in range(self.MAX_RETRIES):
            try:
                response = self.broker.place_order(order_request)
                if response.success:
                    db_order.broker_order_id = response.broker_order_id
                    db_order.status = OrderStatus.PLACED
                    db_order.placed_at = datetime.utcnow()
                    db.session.commit()
                    logger.info(f"Order placed: {db_order.id} -> broker:{response.broker_order_id}")
                    return db_order
                else:
                    db_order.retry_count += 1
                    db_order.error_message = response.message
                    db.session.commit()
                    logger.warning(f"Order attempt {attempt+1} failed: {response.message}")
                    if attempt < self.MAX_RETRIES - 1:
                        time.sleep(self.RETRY_DELAY * (2 ** attempt))
            except Exception as e:
                logger.exception(f"Order attempt {attempt+1} exception: {e}")
                db_order.retry_count += 1
                db_order.error_message = str(e)
                db.session.commit()
                if attempt < self.MAX_RETRIES - 1:
                    time.sleep(self.RETRY_DELAY * (2 ** attempt))

        db_order.status = OrderStatus.FAILED
        db.session.commit()
        return db_order


class TradeExecutor:
    """
    Main trading engine. Coordinates all components.
    Event-driven, idempotent execution.
    """

    def __init__(self, broker_account: BrokerAccount):
        self.broker_account = broker_account
        self.broker = get_broker(broker_account)
        self.market_data = MarketDataHandler(self.broker)
        self.risk_manager = RiskManager(self.broker)
        self.order_manager = OrderManager(self.broker, db.session)

    def execute_recommendation(self, recommendation: Recommendation, user) -> Order:
        """
        Full trade execution for a recommendation.
        Creates DB order, runs risk check, places with retry, triggers TSL.
        """
        logger.info(f"Executing recommendation {recommendation.id} for user {user.id}")

        # Idempotency: check if order already exists for this user+recommendation today
        existing = Order.query.filter_by(
            user_id=user.id,
            recommendation_id=recommendation.id,
            order_type=OrderType.BUY
        ).filter(
            Order.status.in_([OrderStatus.PLACED, OrderStatus.COMPLETE, OrderStatus.PENDING])
        ).first()

        if existing:
            logger.info(f"Order already exists for user {user.id}, rec {recommendation.id}")
            return existing

        # Get current LTP for market order validation
        ltp = self.market_data.get_ltp(recommendation.symbol, recommendation.exchange)
        price = float(recommendation.entry_price)

        # Risk check
        can_place, reason = self.risk_manager.can_place_order(
            recommendation.symbol, recommendation.quantity_suggested or 1, price
        )
        if not can_place:
            logger.warning(f"Risk check failed for user {user.id}: {reason}")
            self._log_audit(user.id, 'RISK_REJECTED', reason)
            return None

        # Create DB order record
        db_order = Order(
            user_id=user.id,
            recommendation_id=recommendation.id,
            broker_account_id=self.broker_account.id,
            symbol=recommendation.symbol,
            exchange=recommendation.exchange,
            order_type=OrderType.BUY,
            quantity=recommendation.quantity_suggested or 1,
            price=None,  # Market order
            status=OrderStatus.PENDING,
            idempotency_key=self.order_manager.create_idempotency_key(
                user.id, recommendation.symbol, 'BUY'
            )
        )
        db.session.add(db_order)
        db.session.commit()

        # Build order request
        order_request = OrderRequest(
            symbol=recommendation.symbol,
            exchange=recommendation.exchange,
            order_type='BUY',
            quantity=db_order.quantity,
            price=None,  # Market order
            product_type='DELIVERY'
        )

        # Execute with retry
        db_order = self.order_manager.place_with_retry(order_request, db_order)

        if db_order.status == OrderStatus.PLACED:
            # Create trade record
            trade = Trade(
                user_id=user.id,
                recommendation_id=recommendation.id,
                buy_order_id=db_order.id,
                symbol=recommendation.symbol,
                exchange=recommendation.exchange,
                quantity=db_order.quantity,
                buy_price=ltp or price,
                current_tsl=float(recommendation.stop_loss),
                tsl_percentage=float(recommendation.trailing_stop_pct),
                highest_price_seen=ltp or price,
                status=TradeStatus.OPEN
            )
            db.session.add(trade)
            db.session.commit()

            # Place initial stop loss
            self._place_stoploss(trade, db_order)

            # Send notification
            self._notify_trade_executed(user, trade, db_order)

        return db_order

    def _place_stoploss(self, trade: Trade, buy_order: Order) -> Order:
        """Place initial stop-loss order after buy execution."""
        tsl_price = float(trade.current_tsl)
        limit_price = round(tsl_price * 0.99, 2)  # 1% buffer below trigger

        sl_order = Order(
            user_id=trade.user_id,
            recommendation_id=trade.recommendation_id,
            broker_account_id=self.broker_account.id,
            symbol=trade.symbol,
            exchange=trade.exchange,
            order_type=OrderType.SELL,
            quantity=trade.quantity,
            price=limit_price,
            trigger_price=tsl_price,
            status=OrderStatus.PENDING,
            is_stoploss=True,
            is_trailing=True,
            idempotency_key=self.order_manager.create_idempotency_key(
                trade.user_id, trade.symbol, 'STOPLOSS'
            )
        )
        db.session.add(sl_order)
        db.session.commit()

        order_request = OrderRequest(
            symbol=trade.symbol,
            exchange=trade.exchange,
            order_type='SELL',
            quantity=trade.quantity,
            price=limit_price,
            trigger_price=tsl_price,
            product_type='DELIVERY',
            order_variety='STOPLOSS'
        )

        sl_order = self.order_manager.place_with_retry(order_request, sl_order)
        logger.info(f"Stop-loss placed for trade {trade.id}: trigger={tsl_price}")
        return sl_order

    def update_trailing_stoploss(self, trade: Trade) -> bool:
        """
        Update trailing stop loss if price has moved up.
        Called by scheduler every 5 minutes.
        """
        try:
            current_price = self.market_data.get_ltp(trade.symbol, trade.exchange)
            if not current_price:
                return False

            # Update highest price seen
            if current_price > float(trade.highest_price_seen or 0):
                trade.highest_price_seen = current_price

            should_update, new_tsl = self.risk_manager.should_update_tsl(trade, float(trade.highest_price_seen))

            if should_update:
                # Cancel old stop loss order
                old_sl = Order.query.filter_by(
                    user_id=trade.user_id,
                    recommendation_id=trade.recommendation_id,
                    is_stoploss=True,
                    status=OrderStatus.PLACED
                ).first()

                if old_sl and old_sl.broker_order_id:
                    self.broker.cancel_order(old_sl.broker_order_id)
                    old_sl.status = OrderStatus.CANCELLED
                    db.session.commit()

                # Update trade TSL
                trade.current_tsl = new_tsl
                trade.last_tsl_update = datetime.utcnow()
                db.session.commit()

                # Place new stop loss
                self._place_stoploss(trade, None)

                logger.info(f"TSL updated for trade {trade.id}: {new_tsl}")
                return True

            return False

        except Exception as e:
            logger.exception(f"TSL update error for trade {trade.id}: {e}")
            return False

    def _notify_trade_executed(self, user, trade: Trade, order: Order):
        """Send trade execution notification to user."""
        try:
            msg = (
                f"✅ *Trade Executed*\n"
                f"Stock: `{trade.symbol}`\n"
                f"Quantity: {trade.quantity}\n"
                f"Price: ₹{trade.buy_price}\n"
                f"TSL: ₹{trade.current_tsl}\n"
                f"Time: {datetime.now().strftime('%d-%m-%Y %H:%M')}"
            )

            notif = Notification(
                user_id=user.id,
                channel=NotificationChannel.TELEGRAM,
                message=msg,
                recipient=user.telegram_chat_id
            )
            db.session.add(notif)
            db.session.commit()

            if user.telegram_chat_id and user.notify_telegram:
                send_telegram_message(user.telegram_chat_id, msg)
                notif.status = 'sent'
                notif.sent_at = datetime.utcnow()
                db.session.commit()

        except Exception as e:
            logger.exception(f"Notification error for user {user.id}: {e}")

    def _log_audit(self, user_id: int, action: str, details: str):
        from app.models import AuditLog
        log = AuditLog(user_id=user_id, action=action, details={'message': details})
        db.session.add(log)
        db.session.commit()
