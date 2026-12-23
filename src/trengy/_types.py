"""Types of the Trengy API v1 (https://trengy.io/api/v1/openapi.json).

Answers are plain dicts exactly as the API sends them. The API only adds fields in v1, so a dict
may carry keys that are not listed here: a new field is never an error.
"""

from __future__ import annotations

from typing import List, Optional, TypedDict

__all__ = [
    "EnergyInfo",
    "DepositOrder",
    "CreateOrderResponse",
    "ApiOrder",
    "RechargeAddress",
    "AccountInfo",
    "AccountBalance",
    "BatchItem",
    "OrdersResponse",
    "OrdersPage",
    "QuoteItem",
    "QuoteResponse",
    "BusinessError",
]


class EnergyInfo(TypedDict):
    """GET /energy/info"""

    isSystemActive: bool
    maximumEnergyAvailable: int
    energyUnitPriceInSun: int
    minEnergyOrderAmount: int
    depositAddress: Optional[str]
    serverTime: str


class DepositOrder(TypedDict):
    """GET /energy/order/{depositHash}"""

    depositHash: str
    delegationHash: Optional[str]
    refundHash: None
    status: str
    created: str
    executed: str
    targetAddress: Optional[str]
    depositAmount: float
    energyAmount: int


class CreateOrderResponse(TypedDict):
    """POST /energy/order"""

    id: int
    status: str
    chargedInSun: int
    priceInSun: int
    balance: float


class ApiOrder(TypedDict):
    """GET /energy/order/api/{id}; also an item of batch answers and of the order list."""

    id: int
    clientOrderId: Optional[str]
    status: str
    receiveAddress: str
    resourceValue: int
    rentDurationInHours: int
    chargedInSun: int
    delegationHash: Optional[str]
    created: str
    updated: str


class RechargeAddress(TypedDict):
    """GET /account/recharge-address"""

    address: Optional[str]
    ready: bool
    nextChangeAllowedAt: str


class AccountInfo(TypedDict):
    """GET /account/info"""

    balance: float
    energyUnitPriceInSun: int
    rechargeAddress: RechargeAddress


class AccountBalance(TypedDict):
    """GET /account/balance"""

    balance: float


class _BatchItemRequired(TypedDict):
    receiveAddress: str


class BatchItem(_BatchItemRequired, total=False):
    """One recipient of a batch or a quote: give ``resourceValue`` or ``transfers``."""

    resourceValue: int
    transfers: int


class OrdersResponse(TypedDict):
    """POST /energy/orders"""

    orders: List[ApiOrder]
    chargedInSun: int
    priceInSun: int
    balance: float
    balanceSun: str
    replayed: bool


class OrdersPage(TypedDict):
    """GET /energy/orders"""

    orders: List[ApiOrder]
    page: int
    limit: int
    hasMore: bool


class QuoteItem(TypedDict):
    """One item of a quote answer."""

    receiveAddress: str
    resourceValue: int
    transfers: Optional[int]
    chargedInSun: int


class QuoteResponse(TypedDict):
    """POST /energy/quote"""

    items: List[QuoteItem]
    chargedInSun: int
    priceInSun: int


class BusinessError(TypedDict):
    """Body of a refusal."""

    code: str
    message: str
