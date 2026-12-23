# trengy

Official Python client for the [Trengy](https://trengy.io) API: TRON Energy for USDT transfers.

- Every current method of API v1, with types (`py.typed`).
- Purchase with waiting for the result (`buy_and_wait`).
- Safe automatic repeats: a purchase is never charged twice.
- No dependencies. Python 3.10 or newer.

API guide: https://trengy.io/developers

## Install

```bash
pip install trengy
```

## Quick start

Open methods need no key:

```python
from trengy import Trengy

trengy = Trengy()
info = trengy.get_energy_info()
print(info["isSystemActive"], info["energyUnitPriceInSun"], info["minEnergyOrderAmount"])
```

## Buy Energy from your balance

Create an API key in your account (https://trengy.io/account/api-keys) and top up the balance
(`get_recharge_address()` gives the address). Then:

```python
import json
import os
from pathlib import Path

from trengy import ApiError, Trengy

trengy = Trengy(os.environ["TRENGY_API_KEY"])

# Keep the order outside the process (a file here, your database in production).
file = Path("order-2026-001.json")
saved = json.loads(file.read_text()) if file.exists() else {}
request = saved.get("request") or dict(
    receive_address="<recipient address>",  # TRON address that gets the Energy
    resource_value=65000,  # Energy units
    client_order_id="order-2026-001",  # your own unique order number: required
    expected_price=trengy.get_account_info()["energyUnitPriceInSun"],  # refuse if the price changed
)


def save(state, order_id=None):
    file.write_text(json.dumps({"request": request, "state": state, "order_id": order_id}))


order_id = saved.get("order_id") if saved.get("state") == "accepted" else None
if order_id is None:
    # Before every send: from here on it may be charged. Any error but ApiError leaves "unknown":
    # run again later, the same request never charges twice.
    save("unknown")
    try:
        order_id = trengy.create_order(**request)["id"]
        save("accepted", order_id)
    except ApiError:
        # A proven refusal of this call. After an earlier unknown outcome it proves nothing.
        if saved.get("state") != "unknown":
            save("refused")
        raise

# Accepted: never buy again, check the order by its number (wait_for_order(order_id) waits for the final status).
order = trengy.get_order(order_id)
if order["id"] != order_id:
    raise RuntimeError(f"Asked for order {order_id}, the answer is for {order['id']}")
print("Order", order["id"], order["status"])
```

`buy_and_wait(**request)` does both steps in one call: it sends the purchase and then asks for the status every 3 seconds until `ResourcesDelegated`
(delivered) or `Refunded` (not delivered, the money is back on the balance; this is a normal result,
not an error). Options: `timeout=300`, `poll_interval=3` (seconds), checked before the purchase is sent.
`timeout` is one limit for all status requests and pauses, counted from the moment the order was accepted;
sending the purchase is not included (it is bounded by the client `timeout` and `max_retries`), and an
answer that comes after the limit is not used. When the time runs out it raises `WaitTimeoutError` with
`order_id`: that does not mean "not bought". A status answer that names another order is not taken: it
raises `OrderCheckFailedError`. When the purchase answer itself already has a final status (a repeat of a
finished order), `buy_and_wait` returns that answer at once, without `delegationHash`: `get_order(id)` has it.

The limit cuts a status request once its connection is open. Finding the address of the server (DNS) is
done by the system resolver and is not cut by the library, and opening the connection is bounded by the
client `timeout` for each address tried, so with a slow resolver the waiting can last longer than `timeout`.

### `client_order_id` and repeats

`client_order_id` is required for `create_order`, `create_orders` and `buy_and_wait`: up to 64 characters
(counted in UTF-16 code units, as the API does), unique in your account. The library repeats a purchase
automatically only after a connection failure, 429 (waiting `Retry-After`) and 503, and always with the
same body and the same `client_order_id`, so the API returns the same order instead of charging again.

The outcome of a purchase is known only when the API confirmed the order or every attempt got a refusal
that the contract describes for its status: 401 (by the status, even when the body is cut); 400, 403, 409,
429 and 503 only as `application/json` with a code documented for that status (400 `insufficient_balance`,
`invalid_address`, `receiver_not_activated`, `invalid_resource_value`, `invalid_rent_duration`,
`invalid_client_order_id`, `key_daily_limit`, `invalid_request`; 403 `forbidden`, `recipient_not_allowed`;
409 `idempotency_conflict`, `price_changed`; 429 `rate_limited`; 503 `system_inactive`, `check_unavailable`);
or 400 as a validation problem: `application/problem+json` whose `errors` is a non-empty object of string
arrays. If any attempt may have reached the API (no answer, a cut answer other than 401, 500, 502, 504, an
HTML page, a code of another status such as 409 `rate_limited`, or a 200 without a readable confirmation),
the call throws `PurchaseOutcomeUnknownError`, even when a later attempt was refused.
A refusal speaks only about that call: if an earlier call with the same `client_order_id` had an unknown
outcome, that outcome stays unknown. Keep the state of each order outside the process, as in the example. Repeat the purchase with the same `client_order_id` and the same parameters, or find
it with `list_orders()`. A new `client_order_id` would be a second purchase.

## Methods

| Method | API | Key |
|---|---|---|
| `get_energy_info(extended=False)` | `GET /energy/info` | no |
| `get_deposit_order(deposit_hash)` | `GET /energy/order/{depositHash}` | no |
| `create_order(receive_address=, resource_value=, client_order_id=, expected_price=None)` | `POST /energy/order` | yes, can buy |
| `create_orders(items=, client_order_id=, expected_price=None)` | `POST /energy/orders` (up to 20 recipients) | yes, can buy |
| `quote(items=)` | `POST /energy/quote` | yes |
| `get_order(order_id)` | `GET /energy/order/api/{id}` | yes |
| `list_orders(page=None, limit=None)` | `GET /energy/orders` (`limit` up to 100) | yes |
| `get_account_info()` | `GET /account/info` | yes |
| `get_balance()` | `GET /account/balance` | yes |
| `get_recharge_address()` | `GET /account/recharge-address` | yes |
| `wait_for_order(order_id, timeout=300, poll_interval=3, client_order_id=None)` | polls `GET /energy/order/api/{id}` | yes |
| `buy_and_wait(...)` | `create_order` + `wait_for_order` | yes, can buy |

Batch and quote items are dicts: `{"receiveAddress": "...", "resourceValue": 65000}` or
`{"receiveAddress": "...", "transfers": 1}`: `transfers` (1 to 30) for every item or `resourceValue`
(at least 32000) for every item.

Answers are dicts exactly as the API sends them (field names in camelCase), new fields included.
Units: 1 TRX = 1 000 000 SUN. Prices are in SUN per unit of Energy, balances in TRX.
An unknown status is not final: `is_final_status(status)` follows that rule.

Of the optional query parameters, only `extended` of `GET /energy/info` is offered; other API options,
such as the server-side `wait=1`, are not (`wait_for_order` polls instead).

Client options: `api_key`, `base_url` (default `https://trengy.io/api/v1`), `timeout` (one request,
including reading the whole answer, default 20 s), `max_retries` (0 to 10, default 2), `max_retry_delay`
(the longest pause between repeats, default 60 s), `log` (a callback that receives a dict per answer,
repeat and connection failure). Events also go to the `trengy` logger at DEBUG level. Without `api_key`
the client takes the `TRENGY_API_KEY` environment variable, but only with the default address
`https://trengy.io`: with another `base_url` pass the key yourself.

## Errors

Wrong arguments or options (a missing `client_order_id`, a bad address, an amount out of range) raise a
standard `ValueError` (or `TypeError`) before anything is sent: they are not `TrengyError`. Everything the
API or the network causes extends `TrengyError`:

| Class | When | Charged? |
|---|---|---|
| `BadRequestError` (400) | `insufficient_balance`, `invalid_address`, `receiver_not_activated`, ... | no |
| `AuthenticationError` (401) | no key, a wrong or revoked key | no |
| `PermissionDeniedError` (403) | `forbidden` (read-only key), `recipient_not_allowed` | no |
| `NotFoundError` (404) | no such order, or a TRX transfer not seen yet | no |
| `ConflictError` (409) | `idempotency_conflict`, `price_changed` | no |
| `RateLimitError` (429) | `rate_limited`; see `retry_after` | no |
| `ServiceUnavailableError` (5xx) | `system_inactive`, `check_unavailable`, or a server failure of a read | no |
| `PurchaseOutcomeUnknownError` | a purchase may have reached the API and the outcome is unknown: has `client_order_id`, `status`, `code`, `request_id` | maybe: repeat with the same `client_order_id` and body |
| `OrderCheckFailedError` | the order was accepted, then checking its status failed: has `order_id`, `client_order_id`, `last_status`; `__cause__` is the error of the check | yes |
| `WaitTimeoutError` | the order was accepted, no final status in time: has `order_id`, `last_status` | yes |
| `ApiConnectionError` | a read got no answer after all repeats | no |

The "no" rows apply to a purchase only when every attempt of this call got that answer in a documented form
(see above); otherwise the purchase raises `PurchaseOutcomeUnknownError`. "No" is about this call only: an earlier call with the same
`clientOrderId` that had an unknown outcome stays unknown.

`ApiError` (the base of the HTTP errors) has `status`, `code` (or `None` when the body has none),
`request_id` (the `X-Request-Id` header: give it to support), `retry_after` and `details` (the parsed body).
Branch on the class, `status` and `code`, never on the message text. New codes may appear.

## Keep your key safe

- Use the key on your server only.
- The library sends the key only in the `X-Api-Key` header, never in a URL.
- It does not follow redirects, so the key never goes to another address.
- Only `https` base URLs are accepted (plain `http` only for `localhost`).
- The key is removed from every string value of error messages, error fields and logs, even when an
  answer repeats it; names of fields and numbers are kept as they are, so a key that an answer puts into a
  field name stays there. `repr(client)` does not show it; the client cannot be pickled. A key must be
  printable ASCII, at least 16 characters; a `client_order_id` that contains the key is refused before
  sending, also by `wait_for_order`.
- `TRENGY_API_KEY` from the environment is used only with `https://trengy.io`.
- Give each program its own key, with the "read only" right where it does not buy, a 24-hour limit and
  allowed recipients. Revoke a leaked key at https://trengy.io/account/api-keys.

## Links

- Trengy: https://trengy.io
- API guide: https://trengy.io/developers
- Source and issues: https://github.com/trengy-io/trengy-python
- OpenAPI: https://trengy.io/api/v1/openapi.json

## License

MIT
