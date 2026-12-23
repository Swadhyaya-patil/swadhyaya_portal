"""
Broker Integration Framework
Pluggable interface-based architecture
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional, List, Dict
from datetime import datetime
import logging

logger = logging.getLogger(__name__)


@dataclass
class OrderRequest:
    symbol: str
    exchange: str
    order_type: str          # BUY / SELL
    quantity: int
    price: Optional[float]   # None = MARKET order
    trigger_price: Optional[float] = None
    product_type: str = 'DELIVERY'   # DELIVERY / INTRADAY / MARGIN
    order_variety: str = 'NORMAL'    # NORMAL / STOPLOSS / AMO


@dataclass
class OrderResponse:
    success: bool
    broker_order_id: Optional[str]
    status: str
    message: str
    raw_response: Dict = None
    retryable: bool = True   # False: refused for a reason that won't change within seconds


@dataclass
class OrderState:
    """What the broker says has happened to an order."""
    status: str              # OPEN / COMPLETE / CANCELLED / REJECTED
    filled_quantity: int
    average_price: Optional[float]
    message: str = ''


@dataclass
class Position:
    symbol: str
    exchange: str
    quantity: int
    average_price: float
    current_price: float
    pnl: float
    product_type: str


@dataclass
class Holding:
    symbol: str
    exchange: str
    quantity: int
    average_price: float
    current_value: float
    pnl: float


class BrokerInterface(ABC):
    """
    Abstract base class for all broker integrations.
    To add a new broker, implement this interface.
    """

    @abstractmethod
    def authenticate(self) -> bool:
        """Authenticate with broker API. Returns True on success."""
        pass

    @abstractmethod
    def place_order(self, order: OrderRequest) -> OrderResponse:
        """Place a buy or sell order.

        On failure, status must be 'FAILED' only if the broker refused the order. Use 'ERROR' when
        the outcome is unknown (e.g. a timeout): the order may be live, so it is not retried.
        """
        pass

    @abstractmethod
    def cancel_order(self, broker_order_id: str, order_variety: str = 'NORMAL') -> OrderResponse:
        """Cancel an existing order."""
        pass

    @abstractmethod
    def modify_order(self, broker_order_id: str, quantity: int,
                     price: float, trigger_price: Optional[float] = None) -> OrderResponse:
        """Modify an existing order."""
        pass

    @abstractmethod
    def place_stoploss(self, symbol: str, exchange: str, quantity: int,
                       trigger_price: float, limit_price: float) -> OrderResponse:
        """Place a stop-loss order."""
        pass

    @abstractmethod
    def get_order_status(self, broker_order_id: str) -> Optional[OrderState]:
        """Get an order's state, or None if the broker doesn't list it (e.g. from an earlier day).

        Raises if the broker can't be reached, so that 'unknown' is never mistaken for 'gone'.
        """
        pass

    @abstractmethod
    def get_positions(self) -> List[Position]:
        """Get current open positions."""
        pass

    @abstractmethod
    def get_holdings(self) -> List[Holding]:
        """Get all demat holdings."""
        pass

    @abstractmethod
    def get_ltp(self, symbol: str, exchange: str) -> Optional[float]:
        """Get Last Traded Price for a symbol."""
        pass

    @abstractmethod
    def get_funds(self) -> Dict[str, float]:
        """Get available funds/margins."""
        pass

    def tick_size(self, symbol: str, exchange: str) -> float:
        """Smallest price step the exchange accepts for this stock, in rupees."""
        return 0.05
