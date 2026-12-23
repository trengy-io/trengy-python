from __future__ import annotations

import email.message
import email.utils
import http.client
import json
import logging
import math
import os
import random
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union, cast

from ._errors import (
    ApiConnectionError,
    ApiError,
    OrderCheckFailedError,
    PurchaseOutcomeUnknownError,
    TrengyError,
    WaitTimeoutError,
    error_class_for,
)
from ._types import (
    AccountBalance,
    AccountInfo,
    ApiOrder,
    BatchItem,
    CreateOrderResponse,
    DepositOrder,
    EnergyInfo,
    OrdersPage,
    OrdersResponse,
    QuoteResponse,
    RechargeAddress,
)

__all__ = [
    "Trengy",
    "VERSION",
    "DEFAULT_BASE_URL",
    "API_ORDER_FINAL_STATUSES",
    "DEPOSIT_ORDER_FINAL_STATUSES",
    "is_final_status",
    "BuyAndWaitResult",
]

VERSION = "0.1.1"
DEFAULT_BASE_URL = "https://trengy.io/api/v1"

#: Final statuses of an order bought from the balance.
API_ORDER_FINAL_STATUSES = ("ResourcesDelegated", "Refunded")
#: Final statuses of an order bought by a TRX transfer.
DEPOSIT_ORDER_FINAL_STATUSES = (
    "ResourcesDelegated",
    "Refunded",
    "AmountNotMatched",
    "RecipientNotActivated",
    "Failed",
)

_DEPOSIT_HASH = re.compile(r"^[0-9a-fA-F]{64}$")
_API_KEY = re.compile(r"[\x21-\x7e]+")
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
#: Refusals of a purchase (POST /energy/order and /energy/orders) the contract documents, so the attempt charged
#: nothing: "status" - by the HTTP status alone; a tuple - only an application/json body with one of these codes for
#: this status. 400 is also a validation problem: application/problem+json with no code, whose ``errors`` is a
#: non-empty object of string arrays. Anything else may have been charged. The same table is in trengy-js and trengy-php.
_PURCHASE_REFUSALS: Dict[int, Union[str, Tuple[str, ...]]] = {
    400: ("insufficient_balance", "invalid_address", "receiver_not_activated", "invalid_resource_value", "invalid_rent_duration", "invalid_client_order_id", "key_daily_limit", "invalid_request"),
    401: "status",
    403: ("forbidden", "recipient_not_allowed"),
    409: ("idempotency_conflict", "price_changed"),
    429: ("rate_limited",),
    503: ("system_inactive", "check_unavailable"),
}
_MIN_RESOURCE_VALUE = 32_000
_MIN_KEY_LENGTH = 16
#: The largest whole number every SDK reads exactly (2**53 - 1, as in JavaScript).
_MAX_SAFE_INT = 2**53 - 1

#: What ``buy_and_wait`` returns: the order in ``ResourcesDelegated`` or ``Refunded``; when the purchase answer
#: already had a final status (a repeat of a finished order), that answer as it is, without ``delegationHash``.
BuyAndWaitResult = Union[ApiOrder, CreateOrderResponse]

logger = logging.getLogger("trengy")

LogCallback = Callable[[Dict[str, Any]], None]
Confirms = Callable[[Any], Optional[Any]]


def is_final_status(status: str, kind: str = "api") -> bool:
    """Whether a status is final. Unknown statuses are never final.

    ``kind`` is ``"api"`` for orders bought from the balance, ``"deposit"`` for TRX transfers.
    """
    return status in (API_ORDER_FINAL_STATUSES if kind == "api" else DEPOSIT_ORDER_FINAL_STATUSES)


# ---- Transport pieces ----


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the key must not go to another address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


class _Deadline:
    """Ends an HTTP exchange at a fixed moment: the socket timeout alone bounds each read, not the whole answer."""

    def __init__(self, seconds: float) -> None:
        self.at = time.monotonic() + seconds
        self.fired = False
        self._armed: List[Tuple[threading.Timer, socket.socket]] = []

    def arm(self, sock: socket.socket) -> None:
        # A duplicate keeps the connection reachable for the timer even after http.client closed its own descriptor.
        dup = sock.dup()

        def fire() -> None:
            self.fired = True
            try:
                dup.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(max(0.0, self.at - time.monotonic()), fire)
        timer.daemon = True
        self._armed.append((timer, dup))
        timer.start()

    def close(self) -> None:
        for timer, dup in self._armed:
            timer.cancel()
            timer.join()
            dup.close()
        self._armed = []


_local = threading.local()


def _guard(connection: http.client.HTTPConnection) -> None:
    create = connection._create_connection  # type: ignore[attr-defined]

    def guarded(*args: Any, **kwargs: Any) -> socket.socket:
        sock = cast(socket.socket, create(*args, **kwargs))
        deadline: Optional[_Deadline] = getattr(_local, "deadline", None)
        if deadline is not None:
            deadline.arm(sock)
        return sock

    connection._create_connection = guarded  # type: ignore[attr-defined]


class _HTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        _guard(self)


class _HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        _guard(self)


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_HTTPConnection, req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def do_open(self, http_class: Any, req: urllib.request.Request, **kwargs: Any) -> http.client.HTTPResponse:
        return super().do_open(_HTTPSConnection, req, **kwargs)


class _NoAnswer(Exception):
    """No whole answer. ``status`` and ``headers`` are set when the headers came and the body was cut."""

    def __init__(
        self, reason: str, status: Optional[int] = None, headers: Optional[email.message.Message] = None
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status
        self.headers = headers


# ---- Argument checks ----


def _is_int(value: object, minimum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


def _whole(value: object, minimum: int) -> Optional[int]:
    """A whole number of an answer within the safe range: 17 and 17.0 are 17; anything else is None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        value = int(value)
    if isinstance(value, int) and minimum <= value <= _MAX_SAFE_INT:
        return value
    return None


def _media_type(header: Optional[str]) -> str:
    """The media type of a Content-Type header, lower case and without parameters."""
    return (header or "").split(";")[0].strip().lower()


def _is_validation_errors(value: object) -> bool:
    """``errors`` of a validation problem: a non-empty object whose every value is an array of strings."""
    return (
        isinstance(value, dict)
        and len(value) > 0
        and all(isinstance(items, list) and all(isinstance(item, str) for item in items) for items in value.values())
    )


def _is_documented_refusal(status: int, media_type: str, obj: Optional[Dict[str, Any]], code: Optional[str]) -> bool:
    """Whether an answer to a purchase is a refusal the contract documents, by status, code and form together.

    See ``_PURCHASE_REFUSALS``: then the attempt charged nothing. Anything else may have been charged.
    """
    allowed = _PURCHASE_REFUSALS.get(status)
    if allowed is None:
        return False
    if allowed == "status":
        return True
    if obj is None:
        return False
    if media_type == "application/json":
        return code is not None and code in allowed
    return (
        status == 400
        and media_type == "application/problem+json"
        and "code" not in obj
        and _is_validation_errors(obj.get("errors"))
    )


def _utf16_length(value: str) -> int:
    return len(value.encode("utf-16-le", errors="surrogatepass")) // 2


def _require_client_order_id(value: object) -> str:
    # Length in UTF-16 code units: never less than the number of characters, so it fits either way of counting.
    if not isinstance(value, str) or not (1 <= _utf16_length(value) <= 64):
        raise ValueError(
            "client_order_id is required: a string of 1 to 64 characters (UTF-16 code units), unique in your "
            "account. A repeat with the same client_order_id returns the same order and does not charge again."
        )
    return value


def _require_int(name: str, value: object, minimum: int = 1, maximum: Optional[int] = None) -> int:
    if not _is_int(value, minimum) or (maximum is not None and cast(int, value) > maximum):
        upto = f" to {maximum}" if maximum is not None else ""
        raise ValueError(f"{name} must be a whole number from {minimum}{upto}")
    return cast(int, value)


def _require_address(name: str, value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} is required: a TRON address")
    return value


def _require_seconds(name: str, value: object, minimum: float, strict: bool) -> float:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if not ok or (cast(float, value) <= minimum if strict else cast(float, value) < minimum):
        raise ValueError(f"{name} must be a finite number of seconds, {'more than' if strict else 'at least'} {minimum:g}")
    return float(cast(float, value))


def _require_items(items: object) -> List[BatchItem]:
    """1 to 20 items, each with an address and exactly one of resourceValue and transfers, the same one for all."""
    if not isinstance(items, (list, tuple)) or not (1 <= len(items) <= 20):
        raise ValueError("items must be a list of 1 to 20 recipients")
    result: List[BatchItem] = []
    for index, item in enumerate(items):
        if not isinstance(item, Mapping):
            raise ValueError(f"items[{index}] must be a dict")
        _require_address(f"items[{index}].receiveAddress", item.get("receiveAddress"))
        value, transfers = item.get("resourceValue"), item.get("transfers")
        if (value is None) == (transfers is None):
            raise ValueError(f"items[{index}] needs exactly one of resourceValue and transfers")
        if value is not None:
            _require_int(f"items[{index}].resourceValue", value, _MIN_RESOURCE_VALUE)
        if transfers is not None:
            _require_int(f"items[{index}].transfers", transfers, 1, 30)
        # None is "not given", the same as a missing field: it is not sent.
        copy = {k: v for k, v in item.items() if not (k in ("resourceValue", "transfers") and v is None)}
        result.append(cast(BatchItem, copy))
    if len({"transfers" in item for item in result}) > 1:
        raise ValueError("use transfers for every item or resourceValue for every item")
    return result


def _order_summary(value: Any) -> Optional[Dict[str, Any]]:
    """An order of an answer with its whole ``id``, or None when it has no valid ``id`` and ``status``."""
    if not isinstance(value, dict) or not isinstance(value.get("status"), str):
        return None
    order_id = _whole(value.get("id"), 1)
    return None if order_id is None else {**value, "id": order_id}


def _confirms_order(data: Any) -> Optional[Dict[str, Any]]:
    """The answer of POST /energy/order when it is a readable confirmation of an accepted order, otherwise None."""
    order = _order_summary(data)
    charged = _whole(data.get("chargedInSun"), 0) if order is not None else None
    return None if order is None or charged is None else {**order, "chargedInSun": charged}


def _confirms_batch(count: int) -> Confirms:
    """The answer of POST /energy/orders when it confirms one accepted order per item: ``orders`` is a JSON array."""

    def check(data: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(data, dict) or not isinstance(data.get("orders"), list) or len(data["orders"]) != count:
            return None
        orders = [_order_summary(order) for order in data["orders"]]
        charged = _whole(data.get("chargedInSun"), 0)
        if charged is None or any(order is None for order in orders):
            return None
        return {**data, "orders": orders, "chargedInSun": charged}

    return check


def _require_wait(timeout: object, poll_interval: object) -> Tuple[float, float]:
    return (
        _require_seconds("timeout", timeout, 0, strict=False),
        _require_seconds("poll_interval", poll_interval, 0, strict=False),
    )


def _parse_retry_after(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    try:
        moment = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0, int(moment.timestamp() - time.time() + 0.999))


def _backoff(attempt: int) -> float:
    base: float = min(8.0, 0.5 * (2**attempt))
    return float(base * (0.5 + random.random() / 2))


def _is_default_origin(parsed: urllib.parse.SplitResult) -> bool:
    default = urllib.parse.urlsplit(DEFAULT_BASE_URL)
    return parsed.scheme == default.scheme and parsed.hostname == default.hostname and parsed.port in (None, 443)


class Trengy:
    """Client of the Trengy API.

    :param api_key: API key. Without it the ``TRENGY_API_KEY`` environment variable is used, but only with
        the default ``https://trengy.io`` address: for another ``base_url`` pass the key here.
        Open methods work without a key.
    :param base_url: Defaults to ``https://trengy.io/api/v1``. Only https, except for localhost.
    :param timeout: The longest time of one HTTP request, answer included, seconds.
    :param max_retries: Automatic repeats after a connection failure, 429 or 503: 0 to 10.
    :param max_retry_delay: The longest pause before a repeat, seconds; a longer ``Retry-After`` is raised as an error.
    :param log: Called with a dict for every answer, repeat and connection failure. Never contains the key.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 20.0,
        max_retries: int = 2,
        max_retry_delay: float = 60.0,
        log: Optional[LogCallback] = None,
    ) -> None:
        if not isinstance(base_url, str):
            raise ValueError("base_url must be a string")
        base_url = base_url.rstrip("/")
        parsed = urllib.parse.urlsplit(base_url)
        loopback = parsed.hostname in _LOOPBACK
        if not (parsed.scheme == "https" or (parsed.scheme == "http" and loopback)):
            raise ValueError("base_url must use https (plain http is allowed only for localhost)")
        if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("base_url must not contain credentials, a query or a fragment")

        # The key from the environment belongs to trengy.io: it is never sent to another address.
        self._key_ignored = False
        if api_key is None:
            from_env = os.environ.get("TRENGY_API_KEY") or None
            if from_env is not None and not _is_default_origin(parsed):
                self._key_ignored, from_env = True, None
            api_key = from_env
        if api_key is not None and (not isinstance(api_key, str) or (api_key and not _API_KEY.fullmatch(api_key))):
            raise ValueError("api_key must be a single line of visible ASCII characters (the key is not shown here)")
        if api_key and len(api_key) < _MIN_KEY_LENGTH:
            raise ValueError(
                f"api_key is too short: a Trengy key has at least {_MIN_KEY_LENGTH} characters (the key is not shown here)"
            )
        self.__api_key: Optional[str] = api_key or None

        self._base_url = base_url
        self._timeout = _require_seconds("timeout", timeout, 0, strict=True)
        if not _is_int(max_retries, 0) or max_retries > 10:
            raise ValueError("max_retries must be a whole number from 0 to 10")
        self._max_retries = max_retries
        self._max_retry_delay = _require_seconds("max_retry_delay", max_retry_delay, 0, strict=False)
        self._log_callback = log
        handlers: List[urllib.request.BaseHandler] = [_NoRedirect(), _HTTPHandler(), _HTTPSHandler()]
        if loopback:
            handlers.append(urllib.request.ProxyHandler({}))
        self._opener = urllib.request.build_opener(*handlers)

    def __repr__(self) -> str:
        return f"Trengy(base_url={self._base_url!r}, has_api_key={self.has_api_key})"

    def __getstate__(self) -> None:
        raise TypeError("Trengy clients cannot be pickled: they hold an API key")

    @property
    def has_api_key(self) -> bool:
        """Whether the client has an API key. The key itself is never exposed."""
        return self.__api_key is not None

    @property
    def base_url(self) -> str:
        return self._base_url

    # ---- Open methods ----

    def get_energy_info(self, *, extended: bool = False) -> EnergyInfo:
        """GET /energy/info: price, minimum, available Energy, address for buying by a TRX transfer."""
        query = {"extended": "1"} if extended else None
        return cast(EnergyInfo, self._request("GET", "/energy/info", auth=False, query=query))

    def get_deposit_order(self, deposit_hash: str) -> DepositOrder:
        """GET /energy/order/{depositHash}: status of a purchase made by a TRX transfer."""
        if not isinstance(deposit_hash, str) or not _DEPOSIT_HASH.match(deposit_hash):
            raise ValueError("deposit_hash must be 64 hexadecimal characters")
        return cast(DepositOrder, self._request("GET", f"/energy/order/{deposit_hash.lower()}", auth=False))

    # ---- Keyed methods ----

    def create_order(
        self,
        *,
        receive_address: str,
        resource_value: int,
        client_order_id: str,
        expected_price: Optional[int] = None,
    ) -> CreateOrderResponse:
        """POST /energy/order: buys Energy from the balance. Spends money.

        Repeats after a connection failure, 429 or 503 send the same body with the same
        ``client_order_id``, so the order is never charged twice. Raises
        :class:`PurchaseOutcomeUnknownError` when the outcome is not known.
        """
        client_order_id = self._client_order_id(client_order_id)
        body: Dict[str, Any] = {
            "receiveAddress": _require_address("receive_address", receive_address),
            "resourceValue": _require_int("resource_value", resource_value, _MIN_RESOURCE_VALUE),
            "rentDurationInHours": 1,
            "clientOrderId": client_order_id,
        }
        if expected_price is not None:
            body["expectedPrice"] = _require_int("expected_price", expected_price)
        return cast(
            CreateOrderResponse,
            self._request(
                "POST", "/energy/order", body=body, purchase=True, client_order_id=client_order_id, confirms=_confirms_order
            ),
        )

    def create_orders(
        self,
        *,
        items: Sequence[BatchItem],
        client_order_id: str,
        expected_price: Optional[int] = None,
    ) -> OrdersResponse:
        """POST /energy/orders: up to 20 recipients in one purchase, all or none. Spends money."""
        client_order_id = self._client_order_id(client_order_id)
        checked = _require_items(items)
        body: Dict[str, Any] = {"items": checked, "rentDurationInHours": 1, "clientOrderId": client_order_id}
        if expected_price is not None:
            body["expectedPrice"] = _require_int("expected_price", expected_price)
        return cast(
            OrdersResponse,
            self._request(
                "POST",
                "/energy/orders",
                body=body,
                purchase=True,
                client_order_id=client_order_id,
                confirms=_confirms_batch(len(checked)),
            ),
        )

    def quote(self, *, items: Sequence[BatchItem]) -> QuoteResponse:
        """POST /energy/quote: price of a purchase without buying."""
        body = {"items": _require_items(items), "rentDurationInHours": 1}
        return cast(QuoteResponse, self._request("POST", "/energy/quote", body=body))

    def get_order(self, order_id: int) -> ApiOrder:
        """GET /energy/order/api/{id}: status of an order bought from the balance."""
        _require_int("order_id", order_id)
        return cast(ApiOrder, self._request("GET", f"/energy/order/api/{order_id}"))

    def list_orders(self, *, page: Optional[int] = None, limit: Optional[int] = None) -> OrdersPage:
        """GET /energy/orders: history of API orders, newest first. ``limit`` is 1 to 100."""
        query: Dict[str, str] = {}
        if page is not None:
            query["page"] = str(_require_int("page", page))
        if limit is not None:
            query["limit"] = str(_require_int("limit", limit, 1, 100))
        return cast(OrdersPage, self._request("GET", "/energy/orders", query=query or None))

    def get_account_info(self) -> AccountInfo:
        """GET /account/info: balance, price and top-up address."""
        return cast(AccountInfo, self._request("GET", "/account/info"))

    def get_balance(self) -> AccountBalance:
        """GET /account/balance: balance, TRX."""
        return cast(AccountBalance, self._request("GET", "/account/balance"))

    def get_recharge_address(self) -> RechargeAddress:
        """GET /account/recharge-address: your permanent top-up address."""
        return cast(RechargeAddress, self._request("GET", "/account/recharge-address"))

    def wait_for_order(
        self,
        order_id: int,
        *,
        timeout: float = 300.0,
        poll_interval: float = 3.0,
        client_order_id: Optional[str] = None,
    ) -> ApiOrder:
        """Polls GET /energy/order/api/{id} until ``ResourcesDelegated`` or ``Refunded``.

        ``timeout`` bounds the whole waiting: every status request and every pause; an answer that comes after the
        deadline is not used. When it runs out: :class:`WaitTimeoutError` (with the order number), which is not
        "not bought". When a status request fails with an error that waiting does not fix, or answers about
        another order: :class:`OrderCheckFailedError` (with the order number).
        """
        _require_int("order_id", order_id)
        key = self.__api_key
        if key is not None and isinstance(client_order_id, str) and key in client_order_id:
            raise ValueError("client_order_id must not contain the API key")
        return self._wait(order_id, _require_wait(timeout, poll_interval), client_order_id)

    def buy_and_wait(
        self,
        *,
        receive_address: str,
        resource_value: int,
        client_order_id: str,
        expected_price: Optional[int] = None,
        timeout: float = 300.0,
        poll_interval: float = 3.0,
    ) -> BuyAndWaitResult:
        """Buys from the balance and waits for the final status.

        Returns the order in ``ResourcesDelegated`` (delivered) or ``Refunded`` (not delivered, money back
        on the balance): check ``order["status"]``. When the purchase answer already has a final status (a repeat
        of a finished order), it is returned without a status request. ``timeout`` counts from the moment the
        purchase is accepted; the purchase request itself is bounded by the client ``timeout`` and
        ``max_retries``. ``timeout`` and ``poll_interval`` are checked before the purchase is sent.
        """
        wait = _require_wait(timeout, poll_interval)
        accepted = self.create_order(
            receive_address=receive_address,
            resource_value=resource_value,
            client_order_id=client_order_id,
            expected_price=expected_price,
        )
        if is_final_status(accepted["status"], "api"):
            return accepted
        return self._wait(accepted["id"], wait, client_order_id)

    def _wait(self, order_id: int, wait: Tuple[float, float], client_order_id: Optional[str]) -> ApiOrder:
        timeout, poll_interval = wait
        deadline = time.monotonic() + timeout
        last_status: Optional[str] = None

        def timed_out() -> WaitTimeoutError:
            return WaitTimeoutError(
                f"Order {order_id} was accepted but has no final status after {round(timeout)} s "
                f"(last status: {last_status or 'unknown'}). It is not \"not bought\": check it later with "
                f"get_order({order_id}) and do not buy again with a new client_order_id.",
                order_id=order_id,
                client_order_id=client_order_id,
                last_status=last_status,
            )

        def check_failed(reason: str) -> OrderCheckFailedError:
            return OrderCheckFailedError(
                f"Order {order_id} was accepted, but checking its status failed: {reason} It is not "
                f"\"not bought\": check it with get_order({order_id}) or list_orders() and do not buy "
                "again with a new client_order_id.",
                order_id=order_id,
                client_order_id=client_order_id,
                last_status=last_status,
            )

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise timed_out()
            pause = poll_interval
            order: Any = None
            answered = False
            try:
                # One attempt per poll, cut at the deadline: the loop itself repeats and waits.
                order = self._request(
                    "GET", f"/energy/order/api/{order_id}", max_retries=0, timeout=min(self._timeout, remaining)
                )
                answered = True
            except ApiConnectionError:
                pass
            except TrengyError as error:
                transient = isinstance(error, ApiError) and (
                    error.status == 429 or error.status >= 500 or error.status == 200
                )
                if not transient:
                    raise check_failed(str(error)) from error
                # Never ask again before the server allows it.
                if isinstance(error, ApiError) and error.retry_after is not None:
                    pause = max(pause, float(error.retry_after))
            if answered:
                # An answer that came after the deadline is not used.
                if time.monotonic() >= deadline:
                    raise timed_out()
                # The status belongs to this order only when the answer names this order.
                if not isinstance(order, dict) or _whole(order.get("id"), 1) != order_id:
                    raise check_failed(f"the status answer is not about order {order_id}.")
                status = order.get("status")
                if isinstance(status, str):
                    last_status = self._redact(status)
                    if is_final_status(status, "api"):
                        return cast(ApiOrder, {**order, "id": order_id})
            if pause >= deadline - time.monotonic():
                raise timed_out()
            time.sleep(pause)

    def _client_order_id(self, value: object) -> str:
        client_order_id = _require_client_order_id(value)
        key = self.__api_key
        if key is not None and key in client_order_id:
            raise ValueError("client_order_id must not contain the API key")
        return client_order_id

    # ---- Transport ----

    def _redact(self, text: str) -> str:
        key = self.__api_key
        return text.replace(key, "[REDACTED]") if key else text

    def _clean(self, value: Any) -> Any:
        """A deep copy with the key removed from every string value; names of fields and numbers stay as they are."""
        if isinstance(value, str):
            return self._redact(value)
        if isinstance(value, dict):
            return {k: self._clean(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._clean(v) for v in value]
        return value

    def _emit(self, event: Dict[str, Any]) -> None:
        event = cast(Dict[str, Any], self._clean(event))
        logger.debug("trengy %s", event)
        if self._log_callback is not None:
            try:
                self._log_callback(event)
            except Exception:  # noqa: BLE001 - a broken logger must not break a purchase
                pass

    def _unknown_outcome(
        self, client_order_id: str, why: str, last: Dict[str, Any], last_text: str
    ) -> PurchaseOutcomeUnknownError:
        return PurchaseOutcomeUnknownError(
            self._redact(
                f'Purchase with client_order_id "{client_order_id}": the outcome is unknown, it may have been '
                f"charged. An attempt may have reached Trengy ({why}); the last answer: {last_text}. Repeat the "
                "same purchase with the same client_order_id and the same parameters (it never charges twice), "
                "or find it with list_orders(). Do not buy again with a new client_order_id."
            ),
            client_order_id=client_order_id,
            status=last.get("status"),
            code=last.get("code"),
            request_id=last.get("request_id"),
        )

    def _exchange(
        self, request: urllib.request.Request, timeout: float
    ) -> Tuple[int, Optional[email.message.Message], bytes]:
        """One HTTP exchange, all of it within ``timeout``. Raises :class:`_NoAnswer` when no whole answer came."""
        deadline = _Deadline(timeout)
        _local.deadline = deadline
        try:
            try:
                with self._opener.open(request, timeout=timeout) as response:
                    return response.status, response.headers, self._body(response.status, response.headers, response.read)
            except urllib.error.HTTPError as error:
                try:
                    return error.code, error.headers, self._body(error.code, error.headers, error.read)
                finally:
                    error.close()
        except (urllib.error.URLError, OSError, http.client.HTTPException) as error:
            if deadline.fired:
                raise _NoAnswer("timed out") from None
            reason = getattr(error, "reason", None) or error
            raise _NoAnswer(str(reason) or type(error).__name__) from None
        finally:
            _local.deadline = None
            deadline.close()
            if deadline.fired:
                raise _NoAnswer("timed out")

    @staticmethod
    def _body(status: int, headers: email.message.Message, read: Callable[[], bytes]) -> bytes:
        """Reads the body. When it is cut, the status and headers that did come are kept with the failure."""
        try:
            return read()
        except (OSError, http.client.HTTPException, ValueError) as error:
            # 401 is a refusal by the status alone: a body cut after it changes nothing. Any other cut body has no code read.
            if _PURCHASE_REFUSALS.get(status) == "status":
                return b""
            raise _NoAnswer(f"HTTP {status}, the body was cut: {error or type(error).__name__}", status, headers) from None

    def _request(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        query: Optional[Mapping[str, str]] = None,
        body: Optional[Mapping[str, Any]] = None,
        purchase: bool = False,
        client_order_id: Optional[str] = None,
        confirms: Optional[Confirms] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
    ) -> Any:
        url = self._base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        log_path = urllib.parse.urlsplit(url).path + (("?" + urllib.parse.urlencode(query)) if query else "")
        headers = {"Accept": "application/json", "User-Agent": f"trengy-python/{VERSION}"}
        if auth:
            if self.__api_key is None:
                hint = (
                    " (TRENGY_API_KEY is used only with https://trengy.io, not with another base_url)."
                    if self._key_ignored
                    else " or set TRENGY_API_KEY."
                )
                raise TrengyError(
                    f"{method} {path} needs an API key: pass api_key{hint} Create one at https://trengy.io/account/api-keys"
                )
            headers["X-Api-Key"] = self.__api_key
        # The body is serialized once: every repeat sends exactly the same bytes.
        data = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
        if data is not None:
            headers["Content-Type"] = "application/json"
        retries = self._max_retries if max_retries is None else max_retries
        limit = self._timeout if timeout is None else timeout
        cid = client_order_id or ""
        # Purchases: why an earlier attempt may have reached Trengy; None while every answer was a refusal.
        may_have_reached: Optional[str] = None

        attempt = 0
        while True:
            request = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                status, response_headers, raw = self._exchange(request, limit)
            except _NoAnswer as error:
                reason = self._redact(error.reason)
                # The headers that did come are kept: the status and X-Request-Id of a cut answer.
                cut_id = error.headers.get("X-Request-Id") if error.headers is not None else None
                last: Dict[str, Any] = self._clean({"status": error.status, "code": None, "request_id": cut_id})
                self._emit({"event": "connection_error", "method": method, "path": log_path, "attempt": attempt, "status": error.status, "message": reason})
                if purchase and may_have_reached is None:
                    may_have_reached = reason if error.status is not None else f"connection failed: {reason}"
                if attempt < retries:
                    delay = min(_backoff(attempt), self._max_retry_delay)
                    self._emit({"event": "retry", "method": method, "path": log_path, "attempt": attempt, "delay": delay})
                    time.sleep(delay)
                    attempt += 1
                    continue
                if purchase:
                    last_text = reason if error.status is not None else f"no answer ({reason})"
                    raise self._unknown_outcome(cid, may_have_reached or reason, last, last_text) from None
                raise ApiConnectionError(f"{method} {path}: connection failed ({reason}).") from None

            text = raw.decode("utf-8", errors="replace")
            try:
                parsed: Any = json.loads(text) if text else None
                is_json = text != ""
            except ValueError:
                parsed, is_json = None, False
            obj: Optional[Dict[str, Any]] = parsed if isinstance(parsed, dict) else None
            code = obj.get("code") if obj is not None and isinstance(obj.get("code"), str) else None
            header_id = response_headers.get("X-Request-Id") if response_headers is not None else None
            body_id = obj.get("requestId") if obj is not None and isinstance(obj.get("requestId"), str) else None
            answer: Dict[str, Any] = self._clean(
                {"status": status, "code": code, "request_id": header_id if header_id is not None else body_id}
            )
            self._emit(
                {"event": "response", "method": method, "path": log_path, "attempt": attempt, "status": status, "code": answer["code"], "request_id": answer["request_id"]}
            )

            if 200 <= status < 300:
                if purchase:
                    confirmed = confirms(parsed if is_json else None) if confirms is not None else None
                    if confirmed is not None:
                        return confirmed
                    raise self._unknown_outcome(
                        cid,
                        f"HTTP {status} without a readable confirmation",
                        answer,
                        f"HTTP {status}, not a confirmation of an accepted order",
                    )
                if not is_json:
                    raise ApiError(f"{method} {path}: the answer is not JSON.", status=status, request_id=answer["request_id"])
                return parsed

            retry_after = _parse_retry_after(response_headers.get("Retry-After") if response_headers is not None else None)
            content_type = response_headers.get("Content-Type") if response_headers is not None else None
            if purchase and not _is_documented_refusal(status, _media_type(content_type), obj, code) and may_have_reached is None:
                may_have_reached = f"HTTP {status}" + (f" {answer['code']}" if answer["code"] else "")
            retryable = status in (429, 503) or (not purchase and status in (502, 504))
            if retryable and attempt < retries:
                delay = float(retry_after) if retry_after is not None else min(_backoff(attempt), self._max_retry_delay)
                if delay <= self._max_retry_delay:
                    self._emit(
                        {"event": "retry", "method": method, "path": log_path, "attempt": attempt, "status": status, "code": answer["code"], "request_id": answer["request_id"], "delay": delay}
                    )
                    time.sleep(delay)
                    attempt += 1
                    continue

            if 300 <= status < 400:
                message = f"{method} {path}: HTTP {status}, redirect refused (the API key is never sent to another address)."
            else:
                describe: Optional[str] = None
                if obj is not None and isinstance(obj.get("message"), str):
                    describe = obj["message"]
                elif obj is not None and isinstance(obj.get("title"), str):
                    describe = obj["title"]
                elif obj is None and text:
                    describe = text[:200]
                message = f"{method} {path}: HTTP {status}"
                if code:
                    message += f" {code}"
                if describe:
                    message += f": {describe}"
                if header_id:
                    message += f" (X-Request-Id {header_id})"
            message = self._redact(message)
            if purchase and may_have_reached is not None:
                raise self._unknown_outcome(cid, may_have_reached, answer, message)
            error_class = ApiError if 300 <= status < 400 else error_class_for(status)
            raise error_class(
                message,
                status=status,
                code=answer["code"],
                request_id=answer["request_id"],
                retry_after=retry_after,
                details=self._clean(obj) if obj is not None else None,
            )
