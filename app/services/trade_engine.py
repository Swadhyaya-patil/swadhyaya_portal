"""
Production Trading Engine
Components: TradeExecutor, RiskManager, OrderManager, MarketDataHandler
"""
from app import db
from app.models import (
    Order, Trade, Recommendation, BrokerAccount, Notification, AuditLog,
    OrderStatus, OrderType, TradeStatus, ACTIVE_TRADE_STATUSES,
    NotificationChannel, NotificationStatus
)
from app.brokers.factory import get_broker
from app.brokers.base import OrderRequest, OrderResponse
from app.notifications.telegram import send_telegram_message
from sqlalchemy.exc import IntegrityError
from datetime import datetime, time as clock, timedelta, timezone
from decimal import Decimal, ROUND_FLOOR
import os
import uuid
import time
import logging

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
MARKET_OPEN, MARKET_CLOSE = clock(9, 15), clock(15, 30)
DAY_ORDERS_EXPIRED = clock(15, 45)  # allows for fills reported just after the close

# Orders that may still execute. PENDING without a broker ID means the outcome is unconfirmed.
LIVE_ORDER_STATUSES = (OrderStatus.PENDING, OrderStatus.PLACED)


DEFAULT_TICK = 0.05


def floor_to_tick(price: float, tick: float) -> float:
    """Round a price down to a multiple of the tick (Decimal, so 219.7 stays 219.7)."""
    step = Decimal(str(tick))
    return float((Decimal(str(price)) / step).to_integral_value(rounding=ROUND_FLOOR) * step)


def broker_error(broker):
    """The broker's reason for its last refused data call, if it keeps one."""
    error = getattr(broker, 'last_error', None)
    return error if isinstance(error, str) else None


def ist_now() -> datetime:
    return datetime.now(IST)


def market_is_open() -> bool:
    now = ist_now()
    return now.weekday() < 5 and MARKET_OPEN <= now.time() < MARKET_CLOSE


def created_today(row) -> bool:
    created = row.created_at.replace(tzinfo=timezone.utc).astimezone(IST)
    return created.date() == ist_now().date()


class MarketDataHandler:
    """Handles LTP fetching with caching."""

    ATTEMPTS = 3
    RETRY_DELAY = 2  # seconds

    def __init__(self, broker):
        self.broker = broker
        self._cache = {}
        self._cache_ttl = 30  # seconds

    def get_ltp(self, symbol: str, exchange: str = 'NSE') -> float:
        cache_key = f"{exchange}:{symbol}"
        cached = self._cache.get(cache_key)
        if cached and (time.time() - cached['ts']) < self._cache_ttl:
            return cached['price']

        price = None
        for attempt in range(self.ATTEMPTS):  # one bad reply shouldn't skip a whole day
            if attempt:
                time.sleep(self.RETRY_DELAY)
            price = self.broker.get_ltp(symbol, exchange)
            if price:
                break
        if price:
            self._cache[cache_key] = {'price': price, 'ts': time.time()}
        return price or 0.0


class RiskManager:
    """Validates trades against risk rules before execution."""

    @staticmethod
    def min_funds_buffer() -> float:
        """Rupees to keep free after an order: MIN_FUNDS_BUFFER in .env, default 0."""
        try:
            return max(0.0, float(os.environ.get('MIN_FUNDS_BUFFER') or 0))
        except ValueError:
            logger.warning("MIN_FUNDS_BUFFER is not a number; using 0")
            return 0.0

    @staticmethod
    def max_entry_premium_pct() -> float:
        """How far above the entry price a buy may still go ahead: MAX_ENTRY_PREMIUM_PCT, default 2."""
        try:
            return max(0.0, float(os.environ.get('MAX_ENTRY_PREMIUM_PCT') or 2))
        except ValueError:
            logger.warning("MAX_ENTRY_PREMIUM_PCT is not a number; using 2")
            return 2.0

    @classmethod
    def entry_check(cls, rec, ltp) -> tuple[bool, str]:
        """
        Is the live price still a sensible entry for this recommendation? Returns (ok, reason).
        A skipped recommendation is tried again at the next morning run until it expires.
        """
        if not ltp:
            return False, f"{rec.symbol}: no live price, so the entry can't be checked"
        entry, stop, target = float(rec.entry_price), float(rec.stop_loss), float(rec.target_price)
        if ltp <= stop:
            return False, f"{rec.symbol} at ₹{ltp:.2f} is at or below the stop-loss ₹{stop:.2f}"
        if ltp >= target:
            return False, f"{rec.symbol} at ₹{ltp:.2f} is at or above the target ₹{target:.2f}"
        max_pct = cls.max_entry_premium_pct()
        if ltp > entry * (1 + max_pct / 100):
            return False, (f"{rec.symbol} at ₹{ltp:.2f} is {(ltp / entry - 1) * 100:.1f}% above the "
                           f"entry ₹{entry:.2f} (limit {max_pct:g}%)")
        return True, "OK"

    @staticmethod
    def initial_stop(rec, buy_price: float) -> float:
        """
        First stop-loss for an actual buy price: the recommendation's risk percentage, applied to
        the price paid, and never below the recommendation's own stop-loss.
        """
        entry, stop = float(rec.entry_price), float(rec.stop_loss)
        risk = (entry - stop) / entry if entry > stop else 0
        return max(stop, float(buy_price) * (1 - risk))

    def __init__(self, broker):
        self.broker = broker

    @staticmethod
    def position_size(user, price: float) -> int:
        """Whole shares to buy: 1 by default, else what fits the user's per-trade limit."""
        limit = user.max_trade_amount
        if limit is None:
            return 1
        return int(limit // Decimal(str(price)))

    def can_place_order(self, symbol: str, quantity: int, price: float) -> tuple[bool, str]:
        """Returns (can_place, reason)."""
        try:
            funds = self.broker.get_funds()
            if not funds:
                why = broker_error(self.broker) or 'no reply'
                return False, f"Could not read funds from the broker: {why}"
            # 'net' is what the broker shows as tradable. 'available_cash' leaves out
            # same-day pay-ins, so a fresh top-up reads as ₹0 there.
            available = funds.get('net') or funds.get('available_cash', 0)
            order_value = quantity * price
            buffer = self.min_funds_buffer()
            required = order_value + buffer

            if available < required:
                return False, (f"Insufficient funds. Available: ₹{available:.2f}, "
                               f"Required: ₹{required:.2f} (order ₹{order_value:.2f} "
                               f"+ buffer ₹{buffer:.2f})")

            return True, "OK"
        except Exception as e:
            logger.exception(f"RiskManager error: {e}")
            return False, f"Risk check failed: {str(e)}"

    def tick_size(self, symbol: str, exchange: str) -> float:
        """The stock's price step; falls back to ₹0.05 if the broker can't say."""
        try:
            tick = float(self.broker.tick_size(symbol, exchange))
            if tick > 0:
                return tick
        except Exception as e:
            logger.warning(f"Tick size unknown for {exchange}:{symbol} ({e}); using {DEFAULT_TICK}")
        return DEFAULT_TICK

    def calculate_tsl_price(self, current_price: float, tsl_pct: float, tick: float = DEFAULT_TICK) -> float:
        """Trailing stop-loss price, rounded down to the tick."""
        return floor_to_tick(current_price * (1 - tsl_pct / 100), tick)

    def should_update_tsl(self, trade: Trade, current_price: float) -> tuple[bool, float]:
        """
        Returns (should_update, new_tsl_price).
        TSL only moves UP, never down.
        """
        if not trade.current_tsl or not trade.tsl_percentage:
            return False, 0.0

        tick = self.tick_size(trade.symbol, trade.exchange)
        new_tsl = self.calculate_tsl_price(current_price, float(trade.tsl_percentage), tick)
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
        """Place an order, retrying with backoff only if the broker refused it.

        If the outcome is unknown the order stays PENDING: retrying could place it twice.
        """
        for attempt in range(self.MAX_RETRIES):
            try:
                response = self.broker.place_order(order_request)
            except Exception as e:
                logger.exception(f"Order {db_order.id}: outcome unknown: {e}")
                response = OrderResponse(False, None, 'ERROR', str(e))

            if response.success:
                db_order.broker_order_id = response.broker_order_id
                db_order.status = OrderStatus.PLACED
                db_order.placed_at = datetime.utcnow()
                db.session.commit()
                logger.info(f"Order placed: {db_order.id} -> broker:{response.broker_order_id}")
                return db_order

            db_order.retry_count += 1
            db_order.error_message = response.message
            if response.status != 'FAILED':
                db.session.add(AuditLog(
                    user_id=db_order.user_id, action='ORDER_UNCONFIRMED', entity_type='Order',
                    entity_id=db_order.id,
                    details={'message': f'Check the broker account for this order: {response.message}'}))
                db.session.commit()
                logger.error(f"Order {db_order.id} unconfirmed, not retrying: {response.message}")
                return db_order

            db.session.commit()
            logger.warning(f"Order attempt {attempt+1} refused: {response.message}")
            if not response.retryable:
                break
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

    STATUS_CHECKS = 3         # how often to ask whether a new or cancelled order has settled
    STATUS_CHECK_DELAY = 1    # seconds
    MAX_SL_FAILURES = 3       # refused stop-losses per trade per day before giving up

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
            Order.status.in_([OrderStatus.PLACED, OrderStatus.PARTIAL, OrderStatus.COMPLETE,
                              OrderStatus.PENDING])
        ).first()

        if existing:
            logger.info(f"Order already exists for user {user.id}, rec {recommendation.id}")
            return existing

        # A market order fills near the live price, so check, size and protect it at that price
        ltp = self.market_data.get_ltp(recommendation.symbol, recommendation.exchange)
        ok, reason = self.risk_manager.entry_check(recommendation, ltp)
        if not ok and not ltp and broker_error(self.broker):
            reason += f" (AngelOne: {broker_error(self.broker)})"
        if not ok:
            logger.warning(f"Entry skipped for user {user.id}: {reason}")
            self._log_audit(user.id, 'ENTRY_SKIPPED', reason)
            return None
        price = ltp

        quantity = self.risk_manager.position_size(user, price)
        if quantity < 1:
            reason = (f"{recommendation.symbol} at ₹{price:.2f} is above the per-trade limit "
                      f"of ₹{user.max_trade_amount:.2f}")
            logger.warning(f"Skipped for user {user.id}: {reason}")
            self._log_audit(user.id, 'RISK_REJECTED', reason)
            return None

        # Risk check
        can_place, reason = self.risk_manager.can_place_order(
            recommendation.symbol, quantity, price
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
            quantity=quantity,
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

        if db_order.status == OrderStatus.FAILED:
            self._notify(user, f"⚠️ *Buy refused*\nStock: `{recommendation.symbol}`\n"
                               f"Reason: {db_order.error_message}\n"
                               f"It will be tried again at the next 9:15 run while the "
                               f"recommendation is published.")
        elif db_order.status == OrderStatus.PENDING:
            self._notify(user, f"⚠️ *Buy not confirmed*\nStock: `{recommendation.symbol}`\n"
                               f"Check your broker's order book: {db_order.error_message}")

        if db_order.status == OrderStatus.PLACED:
            # Create trade record
            trade = Trade(
                user_id=user.id,
                recommendation_id=recommendation.id,
                buy_order_id=db_order.id,
                symbol=recommendation.symbol,
                exchange=recommendation.exchange,
                quantity=db_order.quantity,
                buy_price=price,
                # Reset to the actual fill price when the first stop-loss is placed
                current_tsl=self.risk_manager.initial_stop(recommendation, price),
                tsl_percentage=float(recommendation.trailing_stop_pct),
                highest_price_seen=price,
                status=TradeStatus.OPEN
            )
            db.session.add(trade)
            db.session.commit()

            # Protect the shares once the buy has filled. If that can't be confirmed yet, the
            # trailing stop job does it on its next run.
            try:
                self._wait_until_settled(db_order)
                if self.sync_trade(trade):
                    self._place_stoploss(trade)
            except Exception as e:
                db.session.rollback()
                logger.exception(f"Stop-loss not placed yet for trade {trade.id}: {e}")

            if trade.status in ACTIVE_TRADE_STATUSES:
                self._notify_trade_executed(user, trade)

        return db_order

    # -- Order and trade state -------------------------------------------------

    def _sync_order(self, order: Order) -> bool:
        """Copy an order's state from the broker. Returns True once it can no longer execute."""
        if order.status not in LIVE_ORDER_STATUSES:
            return True
        if not order.broker_order_id:
            return False
        state = self.broker.get_order_status(order.broker_order_id)
        if state is None:
            return False

        status = state.status
        if status == 'OPEN' and ist_now().time() >= DAY_ORDERS_EXPIRED:
            status = 'CANCELLED'  # all our orders are valid for the day only

        order.executed_quantity = state.filled_quantity
        if state.average_price:
            order.executed_price = state.average_price
        if status == 'COMPLETE':
            order.executed_quantity = state.filled_quantity or order.quantity
            order.status = OrderStatus.COMPLETE
        elif status in ('CANCELLED', 'REJECTED'):
            order.status = OrderStatus.PARTIAL if state.filled_quantity else OrderStatus[status]
            order.error_message = state.message or order.error_message
        if order.executed_quantity and not order.executed_at:
            order.executed_at = datetime.utcnow()
        db.session.commit()
        return order.status not in LIVE_ORDER_STATUSES

    def _wait_until_settled(self, order: Order) -> bool:
        for attempt in range(self.STATUS_CHECKS):
            if attempt:
                time.sleep(self.STATUS_CHECK_DELAY)
            if self._sync_order(order):
                return True
        return False

    def _exit_orders(self, trade: Trade) -> list:
        """The trade's stop-loss orders, oldest first."""
        return Order.query.filter(
            Order.user_id == trade.user_id,
            Order.recommendation_id == trade.recommendation_id,
            Order.symbol == trade.symbol,
            Order.is_stoploss.is_(True),
            Order.id > trade.buy_order_id
        ).order_by(Order.id).all()

    def _still_holds(self, trade: Trade, quantity: int) -> bool:
        def base(symbol):
            return symbol.upper().removesuffix('-EQ')
        held = sum(h.quantity for h in self.broker.get_holdings() if base(h.symbol) == base(trade.symbol))
        return held >= quantity

    def sync_trade(self, trade: Trade) -> bool:
        """
        Bring a trade up to date with the broker, closing it if its shares were sold.
        Returns True only if the trade is known to still hold shares. Raises if the broker
        can't be reached.
        """
        if trade.status not in ACTIVE_TRADE_STATUSES:
            return False

        buy = db.session.get(Order, trade.buy_order_id)
        if not self._sync_order(buy):
            if created_today(buy):
                return False
            # Too old for the broker's order book: fall back to what the account holds
            if not self._still_holds(trade, trade.quantity):
                self._flag(trade, 'TRADE_NEEDS_REVIEW', 'could not confirm that the buy order was filled')
                return False
            buy.status = OrderStatus.COMPLETE
            buy.executed_quantity = trade.quantity
            buy.executed_price = trade.buy_price

        if not buy.executed_quantity:
            trade.status = TradeStatus.CLOSED
            trade.closed_at = datetime.utcnow()
            db.session.commit()
            self._flag(trade, 'BUY_NOT_FILLED', f'the buy order was not filled. {buy.error_message or ""}'.strip())
            return False
        trade.quantity = buy.executed_quantity
        trade.buy_price = buy.executed_price or trade.buy_price

        exits = self._exit_orders(trade)
        unknown = [o for o in exits if not self._sync_order(o) and not created_today(o)]
        sold = sum(o.executed_quantity or 0 for o in exits)
        if unknown and sold < trade.quantity:
            if not self._still_holds(trade, trade.quantity - sold):
                self._flag(trade, 'TRADE_NEEDS_REVIEW',
                           'could not confirm whether an earlier stop-loss sold the shares')
                return False
            for order in unknown:
                order.status = OrderStatus.CANCELLED

        if sold:
            fills = [o for o in exits if o.executed_quantity]
            value = sum(o.executed_quantity * (o.executed_price or o.price) for o in fills)
            trade.sell_price = round(value / sold, 2)
            trade.sell_order_id = fills[-1].id
            trade.pnl = value - sold * trade.buy_price
            trade.pnl_pct = (value / sold - trade.buy_price) / trade.buy_price * 100
            trade.status = TradeStatus.CLOSED if sold >= trade.quantity else TradeStatus.PARTIALLY_CLOSED
        if trade.status == TradeStatus.CLOSED:
            trade.closed_at = datetime.utcnow()
            db.session.commit()
            logger.info(f"Trade {trade.id} closed at {trade.sell_price}")
            self._notify(trade.user,
                         f"🔔 *Trade Closed*\nStock: `{trade.symbol}`\nQuantity: {trade.quantity}\n"
                         f"Sell price: ₹{trade.sell_price}\nP&L: ₹{trade.pnl:.2f} ({trade.pnl_pct:.2f}%)")
            return False
        db.session.commit()
        return True

    # -- Stop-loss -------------------------------------------------------------

    def _place_stoploss(self, trade: Trade) -> Order:
        """Place a stop-loss for the unsold shares, unless one is already live."""
        db.session.commit()  # start a new transaction, to see orders other workers just placed
        exits = self._exit_orders(trade)
        if any(o.status in LIVE_ORDER_STATUSES for o in exits):
            return None
        failures = [o for o in exits if created_today(o)
                    and o.status in (OrderStatus.FAILED, OrderStatus.REJECTED)]
        if len(failures) >= self.MAX_SL_FAILURES:
            self._flag(trade, 'STOPLOSS_FAILED',
                       f'NO STOP-LOSS is active. The broker refused it: {failures[-1].error_message}')
            return None
        quantity = trade.quantity - sum(o.executed_quantity or 0 for o in exits)
        if quantity < 1:
            return None

        # First stop-loss, before any trailing: base it on the price actually paid
        rec = db.session.get(Recommendation, trade.recommendation_id) if trade.recommendation_id else None
        if not exits and trade.last_tsl_update is None and rec is not None:
            trade.current_tsl = round(self.risk_manager.initial_stop(rec, float(trade.buy_price)), 2)
            db.session.commit()

        # The exchange refuses prices that aren't a multiple of the stock's tick
        tick = self.risk_manager.tick_size(trade.symbol, trade.exchange)
        tsl_price = floor_to_tick(float(trade.current_tsl), tick)
        limit_price = floor_to_tick(tsl_price * 0.99, tick)  # 1% buffer below trigger
        if limit_price >= tsl_price:  # very low prices: keep the limit a tick below
            limit_price = round(tsl_price - tick, 2)

        sl_order = Order(
            user_id=trade.user_id,
            recommendation_id=trade.recommendation_id,
            broker_account_id=self.broker_account.id,
            symbol=trade.symbol,
            exchange=trade.exchange,
            order_type=OrderType.SELL,
            quantity=quantity,
            price=limit_price,
            trigger_price=tsl_price,
            status=OrderStatus.PENDING,
            is_stoploss=True,
            is_trailing=True,
            # Unique in the DB: if two workers get here together, only one can place the order
            idempotency_key=f"sl_{trade.id}_{len(exits)}"
        )
        trade_id = trade.id
        db.session.add(sl_order)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            logger.info(f"Stop-loss for trade {trade_id} is already being placed by another worker")
            return None

        order_request = OrderRequest(
            symbol=trade.symbol,
            exchange=trade.exchange,
            order_type='SELL',
            quantity=quantity,
            price=limit_price,
            trigger_price=tsl_price,
            product_type='DELIVERY',
            order_variety='STOPLOSS'
        )

        sl_order = self.order_manager.place_with_retry(order_request, sl_order)
        logger.info(f"Stop-loss for trade {trade.id}: trigger={tsl_price}, status={sl_order.status.value}")
        return sl_order

    def _cancel_stoploss(self, order: Order) -> bool:
        """Cancel a stop-loss. Returns True only when the broker confirms it can't execute."""
        if not order.broker_order_id:
            return False
        response = self.broker.cancel_order(order.broker_order_id, order_variety='STOPLOSS')
        if not response.success:
            logger.warning(f"Could not cancel stop-loss {order.id}: {response.message}")
            return False
        return self._wait_until_settled(order)

    def update_trailing_stoploss(self, trade: Trade) -> bool:
        """
        Close the trade if its shares were sold. Otherwise keep a stop-loss in place and raise it
        if the price has moved up. Called by the scheduler hourly (09:20 to 15:20).
        """
        trade_id = trade.id
        try:
            if not self.sync_trade(trade) or not market_is_open():
                return False

            current_price = self.market_data.get_ltp(trade.symbol, trade.exchange)
            if current_price and current_price > float(trade.highest_price_seen or 0):
                trade.highest_price_seen = current_price
                db.session.commit()

            should_update, new_tsl = self.risk_manager.should_update_tsl(
                trade, float(trade.highest_price_seen or 0))
            # A sell trigger has to be below the market price
            should_update = should_update and bool(current_price) and new_tsl < current_price

            live = [o for o in self._exit_orders(trade) if o.status in LIVE_ORDER_STATUSES]
            if live:
                if not should_update:
                    return False
                # Never place a new stop-loss until the old one is confirmed dead, and re-check
                # for shares it sold in the meantime
                if not all([self._cancel_stoploss(o) for o in live]) or not self.sync_trade(trade):
                    return False

            if should_update:
                trade.current_tsl = new_tsl
                trade.last_tsl_update = datetime.utcnow()
                db.session.commit()
            elif current_price and current_price <= float(trade.current_tsl):
                self._flag(trade, 'STOPLOSS_BREACHED',
                           f'price ₹{current_price} is already at or below the stop-loss '
                           f'₹{trade.current_tsl}, and NO STOP-LOSS is active. Please sell manually.')
                return False

            self._place_stoploss(trade)
            return should_update

        except Exception as e:
            db.session.rollback()
            logger.exception(f"TSL update error for trade {trade_id}: {e}")
            return False

    # -- Notifications and audit -----------------------------------------------

    def _notify(self, user, msg: str):
        try:
            notif = Notification(
                user_id=user.id,
                channel=NotificationChannel.TELEGRAM,
                message=msg,
                recipient=user.telegram_chat_id
            )
            db.session.add(notif)
            db.session.commit()

            if user.telegram_chat_id and user.notify_telegram:
                if send_telegram_message(user.telegram_chat_id, msg):
                    notif.status = NotificationStatus.SENT
                    notif.sent_at = datetime.utcnow()
                else:
                    notif.status = NotificationStatus.FAILED
                db.session.commit()

        except Exception as e:
            db.session.rollback()
            logger.exception(f"Notification error: {e}")

    def _notify_trade_executed(self, user, trade: Trade):
        """Send trade execution notification to user."""
        self._notify(user, (
            f"✅ *Trade Executed*\n"
            f"Stock: `{trade.symbol}`\n"
            f"Quantity: {trade.quantity}\n"
            f"Price: ₹{trade.buy_price}\n"
            f"TSL: ₹{trade.current_tsl}\n"
            f"Time: {ist_now().strftime('%d-%m-%Y %H:%M')}"
        ))

    def _flag(self, trade: Trade, action: str, message: str):
        """Record a problem that needs a person, and tell the user. At most once a day per trade."""
        logger.warning(f"Trade {trade.id} {action}: {message}")
        last = AuditLog.query.filter_by(
            action=action, entity_type='Trade', entity_id=trade.id
        ).order_by(AuditLog.id.desc()).first()
        if last and created_today(last):
            return
        db.session.add(AuditLog(user_id=trade.user_id, action=action, entity_type='Trade',
                                entity_id=trade.id, details={'message': message}))
        db.session.commit()
        self._notify(trade.user, f"⚠️ Trade {trade.symbol}: {message}")

    def _log_audit(self, user_id: int, action: str, details: str):
        log = AuditLog(user_id=user_id, action=action, details={'message': details})
        db.session.add(log)
        db.session.commit()
