from __future__ import annotations

from typing import Any, Dict, Optional, Type

__all__ = [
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
]

#: Refusal codes documented in API v1. New codes may appear: never treat this list as complete.
ERROR_CODES = (
    "insufficient_balance",
    "invalid_address",
    "receiver_not_activated",
    "invalid_resource_value",
    "invalid_rent_duration",
    "invalid_client_order_id",
    "invalid_request",
    "system_inactive",
    "address_change_too_soon",
    "forbidden",
    "recipient_not_allowed",
    "key_daily_limit",
    "idempotency_conflict",
    "price_changed",
    "rate_limited",
    "check_unavailable",
)


class TrengyError(Exception):
    """Base class of the errors this library raises about the API and the network.

    Wrong arguments raise ``ValueError`` (or ``TypeError``) before anything is sent.
    """


class ApiError(TrengyError):
    """The API answered with an error status (or a read method got something that is not JSON).

    For ``create_order``/``create_orders`` it means that every attempt of this call was refused, so this
    call charged nothing; an answer that does not prove it is a :class:`PurchaseOutcomeUnknownError` instead.
    Branch on ``status`` and ``code``; the message is for people and may change.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int,
        code: Optional[str] = None,
        request_id: Optional[str] = None,
        retry_after: Optional[int] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        #: HTTP status.
        self.status = status
        #: Refusal code such as ``insufficient_balance``; ``None`` when the body has none.
        self.code = code
        #: The ``X-Request-Id`` header: give it to support.
        self.request_id = request_id
        #: Seconds from ``Retry-After``, when the answer had it.
        self.retry_after = retry_after
        #: The parsed JSON body of the refusal, when it was a JSON object.
        self.details = details


class BadRequestError(ApiError):
    """400: refused, nothing charged."""


class AuthenticationError(ApiError):
    """401: no key, a wrong or revoked key."""


class PermissionDeniedError(ApiError):
    """403: ``forbidden`` (read-only key) or ``recipient_not_allowed``."""


class NotFoundError(ApiError):
    """404: no such order (or a TRX transfer that is not seen yet)."""


class ConflictError(ApiError):
    """409: ``idempotency_conflict`` or ``price_changed``, nothing charged."""


class RateLimitError(ApiError):
    """429: ``rate_limited``; see ``retry_after``."""


class ServiceUnavailableError(ApiError):
    """5xx: ``system_inactive``, ``check_unavailable`` or a server problem."""


class ApiConnectionError(TrengyError):
    """A read method got no answer: the connection failed or timed out on every attempt.

    Purchases never raise it: see :class:`PurchaseOutcomeUnknownError`.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class PurchaseOutcomeUnknownError(TrengyError):
    """A purchase may or may not have been charged.

    At least one attempt may have reached Trengy (a lost connection, a timeout, 500/502/504, a 503 without
    a documented code, an unreadable confirmation), and no later answer proved the outcome. A refusal after
    such an attempt does not prove "nothing charged" either. Repeat the same purchase with the same
    ``client_order_id`` and the same parameters (it never charges twice), or find the order with
    ``list_orders()``. Never buy again with a new ``client_order_id``.
    """

    def __init__(
        self,
        message: str,
        *,
        client_order_id: str,
        status: Optional[int],
        code: Optional[str],
        request_id: Optional[str],
    ) -> None:
        super().__init__(message)
        self.message = message
        #: The ``client_order_id`` of the purchase: repeat with it.
        self.client_order_id = client_order_id
        #: HTTP status of the last answer; ``None`` when the last attempt got no answer.
        self.status = status
        #: Refusal code of the last answer, or ``None``.
        self.code = code
        #: ``X-Request-Id`` of the last answer, or ``None``.
        self.request_id = request_id


class WaitTimeoutError(TrengyError):
    """The order was accepted but did not reach a final status in time.

    This is NOT "not bought": the order exists and may still be delivered.
    """

    def __init__(
        self, message: str, *, order_id: int, client_order_id: Optional[str], last_status: Optional[str]
    ) -> None:
        super().__init__(message)
        self.message = message
        self.order_id = order_id
        self.client_order_id = client_order_id
        self.last_status = last_status


class OrderCheckFailedError(TrengyError):
    """The order was accepted, then checking its status failed with an error that waiting does not fix
    (for example 401 after the key was revoked). This is NOT "not bought": the order exists.

    ``__cause__`` is the error of the status check.
    """

    def __init__(
        self, message: str, *, order_id: int, client_order_id: Optional[str], last_status: Optional[str]
    ) -> None:
        super().__init__(message)
        self.message = message
        self.order_id = order_id
        self.client_order_id = client_order_id
        self.last_status = last_status


def error_class_for(status: int) -> Type[ApiError]:
    if status == 400:
        return BadRequestError
    if status == 401:
        return AuthenticationError
    if status == 403:
        return PermissionDeniedError
    if status == 404:
        return NotFoundError
    if status == 409:
        return ConflictError
    if status == 429:
        return RateLimitError
    if status >= 500:
        return ServiceUnavailableError
    return ApiError
