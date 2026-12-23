"""
AngelOne Broker Implementation
Uses SmartAPI (Angel Broking API)
"""
from app.brokers.base import (
    BrokerInterface, OrderRequest, OrderResponse, OrderState, Position, Holding
)
from app.brokers import instruments
from app.brokers.instruments import Instrument
from typing import Optional, List, Dict
import logging
import pyotp
import time

logger = logging.getLogger(__name__)


class AngelOneBroker(BrokerInterface):
    """
    AngelOne (Angel Broking) broker integration using SmartAPI.
    Install: pip install smartapi-python
    """

    BASE_URL = 'https://apiconnect.angelbroking.com'

    # Refusals that retrying a few seconds later can't fix
    PERMANENT_REFUSALS = {
        'AB4036',  # stock is on the exchange's cautionary list
        'AG7002',  # the server's IP isn't registered with AngelOne
        'AG8004',  # invalid API key
    }

    def __init__(self, api_key: str, client_id: str, password: str, totp_secret: str):
        self.api_key = api_key
        self.client_id = client_id
        self.password = password
        self.totp_secret = totp_secret
        self.smart_api = None
        self.access_token = None
        self.feed_token = None
        self._authenticated = False
        self.last_error = None  # AngelOne's reason for the last refused data call

    def authenticate(self) -> bool:
        """Authenticate with AngelOne SmartAPI."""
        try:
            from SmartApi import SmartConnect
            self.smart_api = SmartConnect(api_key=self.api_key)
            totp = pyotp.TOTP(self.totp_secret).now()
            data = self.smart_api.generateSession(
                clientCode=self.client_id,
                password=self.password,
                totp=totp
            )
            if data.get('status') and data.get('data'):
                self.access_token = data['data']['jwtToken']
                self.feed_token = data['data']['feedToken']
                self._authenticated = True
                logger.info(f"AngelOne authenticated for client {self.client_id}")
                return True
            else:
                logger.error(f"AngelOne auth failed: {data.get('message')}")
                return False
        except Exception as e:
            logger.exception(f"AngelOne authentication error: {e}")
            return False

    def _ensure_authenticated(self):
        if not self._authenticated:
            if not self.authenticate():
                raise Exception("AngelOne authentication failed")

    def place_order(self, order: OrderRequest) -> OrderResponse:
        """Place an order via AngelOne SmartAPI."""
        self._ensure_authenticated()
        # Resolved before sending anything, so a failure here is a definite non-placement
        try:
            instrument = self._instrument(order.symbol, order.exchange)
        except Exception as e:
            logger.error(f"AngelOne place_order not sent: {e}")
            return OrderResponse(False, None, 'FAILED', str(e), retryable=False)
        try:
            # Map product types
            product_map = {
                'DELIVERY': 'DELIVERY',
                'INTRADAY': 'INTRADAY',
                'MARGIN': 'MARGIN'
            }
            variety_map = {
                'NORMAL': 'NORMAL',
                'STOPLOSS': 'STOPLOSS',
                'AMO': 'AMO'
            }

            if order.order_variety == 'STOPLOSS':
                order_type = 'STOPLOSS_MARKET' if order.price is None else 'STOPLOSS_LIMIT'
            else:
                order_type = 'MARKET' if order.price is None else 'LIMIT'

            order_params = {
                'variety': variety_map.get(order.order_variety, 'NORMAL'),
                'tradingsymbol': instrument.tradingsymbol,
                'symboltoken': instrument.token,
                'transactiontype': order.order_type,
                'exchange': order.exchange,
                'ordertype': order_type,
                'producttype': product_map.get(order.product_type, 'DELIVERY'),
                'duration': 'DAY',
                'price': str(order.price) if order.price else '0',
                'squareoff': '0',
                'stoploss': '0',
                'quantity': str(order.quantity),
            }

            if order.trigger_price:
                order_params['triggerprice'] = str(order.trigger_price)

            # Not placeOrder(): it returns only the order ID, and raises on a rejection, which
            # would hide the reason and look the same as a timeout.
            response = self.smart_api._postRequest('api.order.place', order_params)
            logger.info(f"AngelOne place_order response: {response}")

            if response.get('status'):
                return OrderResponse(
                    success=True,
                    broker_order_id=response['data']['orderid'],
                    status='PLACED',
                    message='Order placed successfully',
                    raw_response=response
                )
            else:
                code = response.get('errorCode') or response.get('errorcode') or ''
                message = response.get('message') or 'Unknown error'
                return OrderResponse(
                    success=False,
                    broker_order_id=None,
                    status='FAILED',
                    message=f"{message} ({code})" if code else message,
                    raw_response=response,
                    retryable=code not in self.PERMANENT_REFUSALS
                )
        except Exception as e:
            logger.exception(f"AngelOne place_order error: {e}")
            return OrderResponse(
                success=False,
                broker_order_id=None,
                status='ERROR',
                message=str(e)
            )

    def cancel_order(self, broker_order_id: str, order_variety: str = 'NORMAL') -> OrderResponse:
        self._ensure_authenticated()
        try:
            response = self.smart_api.cancelOrder(
                order_id=broker_order_id,
                variety=order_variety
            )
            if response.get('status'):
                return OrderResponse(True, broker_order_id, 'CANCELLED', 'Order cancelled', response)
            return OrderResponse(False, broker_order_id, 'FAILED', response.get('message', ''), response)
        except Exception as e:
            logger.exception(f"AngelOne cancel_order error: {e}")
            return OrderResponse(False, broker_order_id, 'ERROR', str(e))

    def modify_order(self, broker_order_id: str, quantity: int,
                     price: float, trigger_price: Optional[float] = None) -> OrderResponse:
        self._ensure_authenticated()
        try:
            params = {
                'variety': 'NORMAL',
                'orderid': broker_order_id,
                'ordertype': 'LIMIT',
                'producttype': 'DELIVERY',
                'duration': 'DAY',
                'price': str(price),
                'quantity': str(quantity),
                'tradingsymbol': '',
                'symboltoken': '',
                'exchange': 'NSE',
            }
            if trigger_price:
                params['triggerprice'] = str(trigger_price)
            response = self.smart_api.modifyOrder(params)
            if response.get('status'):
                return OrderResponse(True, broker_order_id, 'MODIFIED', 'Modified', response)
            return OrderResponse(False, broker_order_id, 'FAILED', response.get('message', ''), response)
        except Exception as e:
            logger.exception(f"AngelOne modify_order error: {e}")
            return OrderResponse(False, broker_order_id, 'ERROR', str(e))

    def place_stoploss(self, symbol: str, exchange: str, quantity: int,
                       trigger_price: float, limit_price: float) -> OrderResponse:
        """Place a stoploss-limit sell order."""
        order = OrderRequest(
            symbol=symbol,
            exchange=exchange,
            order_type='SELL',
            quantity=quantity,
            price=limit_price,
            trigger_price=trigger_price,
            product_type='DELIVERY',
            order_variety='STOPLOSS'
        )
        return self.place_order(order)

    def get_order_status(self, broker_order_id: str) -> Optional[OrderState]:
        self._ensure_authenticated()
        response = self.smart_api.orderBook()  # today's orders only
        if not response.get('status'):
            raise RuntimeError(f"AngelOne order book unavailable: {response.get('message')}")
        for row in response.get('data') or []:
            if str(row.get('orderid')) != str(broker_order_id):
                continue
            status = str(row.get('orderstatus') or row.get('status') or '').strip().upper()
            return OrderState(
                # Everything else ('open', 'trigger pending', ...) can still execute
                status=status if status in ('COMPLETE', 'CANCELLED', 'REJECTED') else 'OPEN',
                filled_quantity=int(row.get('filledshares') or 0),
                average_price=float(row.get('averageprice') or 0) or None,
                message=row.get('text') or ''
            )
        return None

    def get_positions(self) -> List[Position]:
        self._ensure_authenticated()
        try:
            response = self.smart_api.position()
            positions = []
            if response.get('status') and response.get('data'):
                for p in response['data']:
                    positions.append(Position(
                        symbol=p.get('tradingsymbol', ''),
                        exchange=p.get('exchange', 'NSE'),
                        quantity=int(p.get('netqty', 0)),
                        average_price=float(p.get('netprice', 0)),
                        current_price=float(p.get('ltp', 0)),
                        pnl=float(p.get('pnl', 0)),
                        product_type=p.get('producttype', 'DELIVERY')
                    ))
            return positions
        except Exception as e:
            logger.exception(f"AngelOne get_positions error: {e}")
            return []

    def get_holdings(self) -> List[Holding]:
        self._ensure_authenticated()
        try:
            response = self.smart_api.holding()
            holdings = []
            if response.get('status') and response.get('data'):
                for h in response['data']:
                    qty = int(h.get('quantity', 0))
                    avg = float(h.get('averageprice', 0))
                    ltp = float(h.get('ltp', 0))
                    holdings.append(Holding(
                        symbol=h.get('tradingsymbol', ''),
                        exchange=h.get('exchange', 'NSE'),
                        quantity=qty,
                        average_price=avg,
                        current_value=qty * ltp,
                        pnl=(ltp - avg) * qty
                    ))
            return holdings
        except Exception as e:
            logger.exception(f"AngelOne get_holdings error: {e}")
            return []

    def get_ltp(self, symbol: str, exchange: str) -> Optional[float]:
        self._ensure_authenticated()
        try:
            instrument = self._instrument(symbol, exchange)
            data = self.smart_api.ltpData(exchange, instrument.tradingsymbol, instrument.token)
            if data.get('status') and data.get('data'):
                self.last_error = None
                return float(data['data'].get('ltp', 0))
            self._refused('get_ltp', data)
            return None
        except Exception as e:
            self.last_error = str(e)
            logger.exception(f"AngelOne get_ltp error: {e}")
            return None

    def get_funds(self) -> Dict[str, float]:
        self._ensure_authenticated()
        try:
            response = self.smart_api.rmsLimit()
            if response.get('status') and response.get('data'):
                self.last_error = None
                d = response['data']
                return {
                    'available_cash': float(d.get('availablecash', 0)),
                    'used_margin': float(d.get('utilisedmargin', 0)),
                    'net': float(d.get('net', 0))
                }
            self._refused('get_funds', response)
            return {}
        except Exception as e:
            self.last_error = str(e)
            logger.exception(f"AngelOne get_funds error: {e}")
            return {}

    def _refused(self, call: str, response) -> None:
        """Keep and log AngelOne's reason. Error replies may say success: false instead of status."""
        response = response if isinstance(response, dict) else {}
        message = response.get('message') or 'no data'
        code = response.get('errorCode') or response.get('errorcode')
        self.last_error = f"{message} ({code})" if code else message
        logger.warning(f"AngelOne {call} refused: {self.last_error}")

    def tick_size(self, symbol: str, exchange: str) -> float:
        """The stock's price step from AngelOne's scrip master (e.g. 0.01, 0.10, 5.00)."""
        return self._instrument(symbol, exchange).tick_size

    @staticmethod
    def _instrument(symbol: str, exchange: str) -> Instrument:
        """AngelOne's trading symbol and token, e.g. CROMPTON -> CROMPTON-EQ / 17094."""
        instrument = instruments.lookup(symbol, exchange)
        if instrument is None:
            raise ValueError(f"{symbol} is not an equity listed on {exchange} in AngelOne's scrip master")
        return instrument
