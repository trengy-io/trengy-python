# Trengy for Python

Python client for [Trengy](https://trengy.io): rent TRON Energy for your USDT TRC-20 transfers.
API guide: https://trengy.io/developers

- Every method of API v1, with types (`py.typed`).
- Buy Energy and wait for delivery in one call: `buy_and_wait`.
- Safe repeats: the same order is never charged twice.
- No dependencies. Python 3.10 or newer.

## Install

```bash
pip install trengy
```

## Quick start

Get the current price. No key is needed:

```python
from trengy import Trengy

trengy = Trengy()
info = trengy.get_energy_info()
print(info["isSystemActive"], info["energyUnitPriceInSun"], info["minEnergyOrderAmount"])
```

Example output. The price is in SUN per unit of Energy (1 TRX = 1 000 000 SUN):

```text
True 38 32000
```

## Buy Energy

1. Create an API key at https://trengy.io/account/api-keys.
2. Top up your balance: `get_recharge_address()` gives the address, `get_balance()` shows the balance.
3. Buy with `buy_and_wait`. It sends the order and waits until the Energy is delivered.

```python
import os

from trengy import OrderCheckFailedError, PurchaseOutcomeUnknownError, Trengy, WaitTimeoutError

trengy = Trengy(os.environ["TRENGY_API_KEY"])
request = dict(
    receive_address="<recipient address>",  # TRON address that gets the Energy
    resource_value=65000,  # Energy units
    client_order_id="order-2026-001",  # your own unique order number
    expected_price=trengy.get_account_info()["energyUnitPriceInSun"],  # refuse if the price changed
)
# Save the request now, before it is sent.

try:
    order = trengy.buy_and_wait(**request)
    # ResourcesDelegated: delivered. Refunded: not delivered, the money is back on the balance.
    print("Final status:", order["status"])
except (WaitTimeoutError, OrderCheckFailedError) as error:
    # Accepted and paid. Do not buy again: check it later with get_order(error.order_id).
    print("Accepted, check later:", error.order_id)
except PurchaseOutcomeUnknownError as error:
    # Maybe paid. Send the same request again, with the same client_order_id.
    print("Outcome unknown, repeat the same request:", error.client_order_id)
# Any other error is a refusal or a wrong argument: this call charged nothing.
```

> **Rule:** save the request before you send it. If the outcome is unknown, send the **same request
> with the same `client_order_id`** again: you get the same order, never a second charge.
> A new `client_order_id` is a new purchase.

## Safe purchases in production

This example keeps the request and the order state in a file (use your database in production).
Run it again after any crash: it never buys twice.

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

- Write the state `unknown` before every send. Write `accepted` and the order number after it.
- `accepted`: never buy again. Check the order by its number with `get_order` or `wait_for_order`.
- `unknown`: repeat the same saved request, or find the order with `list_orders()`.
- `ApiError` is a proven refusal of this call only. An earlier unknown outcome stays unknown.

## Methods

| Method | What it does | Key |
|---|---|---|
| `get_energy_info(extended=False)` | Price and limits | no |
| `get_deposit_order(deposit_hash)` | Order paid by a TRX transfer | no |
| `create_order(receive_address=, resource_value=, client_order_id=, expected_price=None)` | Buy Energy for one address | can buy |
| `create_orders(items=, client_order_id=, expected_price=None)` | Buy for up to 20 addresses | can buy |
| `buy_and_wait(..., timeout=300, poll_interval=3)` | `create_order`, then wait for the final status | can buy |
| `quote(items=)` | Price of a purchase | yes |
| `get_order(order_id)` | Order status | yes |
| `wait_for_order(order_id, timeout=300, poll_interval=3, client_order_id=None)` | Wait for the final status | yes |
| `list_orders(page=None, limit=None)` | Order history (`limit` up to 100) | yes |
| `get_account_info()` | Balance, price, top-up address | yes |
| `get_balance()` | Balance in TRX | yes |
| `get_recharge_address()` | Your top-up address | yes |

Answers are dicts exactly as the API sends them, with camelCase field names.

## Client options

`Trengy(api_key=None, **options)`:

| Option | Default | Meaning |
|---|---|---|
| `api_key` | `TRENGY_API_KEY` | Your key. The variable is read only with the default `base_url`. |
| `base_url` | `https://trengy.io/api/v1` | API address. `https` only (plain `http` only for `localhost`). |
| `timeout` | `20` | Seconds for one request, including reading the answer. |
| `max_retries` | `2` | Automatic repeats (0 to 10). |
| `max_retry_delay` | `60` | Longest pause between repeats, seconds. |
| `log` | `None` | A callback that gets a dict for each answer, repeat and connection failure. |

Events also go to the `trengy` logger at DEBUG level.

## Errors

Every error from the API or the network extends `TrengyError`:

| Class | When | Charged? |
|---|---|---|
| `BadRequestError` (400) | `insufficient_balance`, `invalid_address`, ... | no |
| `AuthenticationError` (401) | no key, a wrong or revoked key | no |
| `PermissionDeniedError` (403) | read-only key, recipient not allowed | no |
| `NotFoundError` (404) | no such order | no |
| `ConflictError` (409) | `price_changed`, `idempotency_conflict` | no |
| `RateLimitError` (429) | too many requests | no |
| `ServiceUnavailableError` (5xx) | sales are off, or a server failure | no |
| `ApiConnectionError` | a read got no answer | no |
| `PurchaseOutcomeUnknownError` | a purchase may have reached the API | maybe |
| `WaitTimeoutError` | accepted, no final status in time | yes |
| `OrderCheckFailedError` | accepted, the status check failed | yes |

- "No" holds only for a documented refusal, and only for this call. Otherwise you get `PurchaseOutcomeUnknownError`.
- `ApiError` has `status`, `code`, `request_id` (for support), `retry_after` and `details`.
- Wrong arguments raise `ValueError` or `TypeError` before anything is sent.

## Key safety

- Keep the key on your server only.
- The key goes only in the `X-Api-Key` header. Redirects are not followed.
- The key is removed from error messages and logs.
- One key per program: "read only" where it does not buy, a 24-hour limit, allowed recipients.
- Revoke a leaked key at https://trengy.io/account/api-keys.

## Details

Exact refusal rules, time limits, DNS, key cleaning and other fine points:
https://github.com/trengy-io/trengy-python/blob/main/docs/details.md

## Links

- Trengy: https://trengy.io
- API guide: https://trengy.io/developers
- Source and issues: https://github.com/trengy-io/trengy-python
- OpenAPI: https://trengy.io/api/v1/openapi.json

## License

MIT
