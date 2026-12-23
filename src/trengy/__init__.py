"""Official Python client for the Trengy API: TRON Energy for USDT transfers.

API guide: https://trengy.io/developers
"""

from ._client import (
    API_ORDER_FINAL_STATUSES,
    DEFAULT_BASE_URL,
    DEPOSIT_ORDER_FINAL_STATUSES,
    VERSION,
    BuyAndWaitResult,
    Trengy,
    is_final_status,
)
from ._errors import (
    ERROR_CODES,
    ApiConnectionError,
    ApiError,
    AuthenticationError,
    BadRequestError,
    ConflictError,
    NotFoundError,
    OrderCheckFailedError,
    PermissionDeniedError,
    PurchaseOutcomeUnknownError,
    RateLimitError,
    ServiceUnavailableError,
    TrengyError,
    WaitTimeoutError,
)
from ._types import (
    AccountBalance,
    AccountInfo,
    ApiOrder,
    BatchItem,
    BusinessError,
    CreateOrderResponse,
    DepositOrder,
    EnergyInfo,
    OrdersPage,
    OrdersResponse,
    QuoteItem,
    QuoteResponse,
    RechargeAddress,
)

__version__ = VERSION

__all__ = [
    "Trengy",
    "VERSION",
    "DEFAULT_BASE_URL",
    "API_ORDER_FINAL_STATUSES",
    "DEPOSIT_ORDER_FINAL_STATUSES",
    "is_final_status",
    "BuyAndWaitResult",
    "ERROR_CODES",
    "TrengyError",
    "ApiError",
    "BadRequestError",
    "AuthenticationError",
    "PermissionDeniedError",
    "NotFoundError",
    "ConflictError",
    "RateLimitError",
    "ServiceUnavailableError",
    "ApiConnectionError",
    "PurchaseOutcomeUnknownError",
    "WaitTimeoutError",
    "OrderCheckFailedError",
    "AccountBalance",
    "AccountInfo",
    "ApiOrder",
    "BatchItem",
    "BusinessError",
    "CreateOrderResponse",
    "DepositOrder",
    "EnergyInfo",
    "OrdersPage",
    "OrdersResponse",
    "QuoteItem",
    "QuoteResponse",
    "RechargeAddress",
]
