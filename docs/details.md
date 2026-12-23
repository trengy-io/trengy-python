# Trengy for Python: details

Fine points that the [README](https://github.com/trengy-io/trengy-python/blob/main/README.md) leaves out.

## `client_order_id`

- Required for `create_order`, `create_orders` and `buy_and_wait`.
- Up to 64 characters, counted in UTF-16 code units, as the API counts them.
- Unique in your account.
- A `client_order_id` that contains the API key is refused before sending, also by `wait_for_order`.

## Automatic repeats

- The library repeats a purchase by itself only after a connection failure, 429 (it waits for `Retry-After`) and 503.
- Every repeat has the same body and the same `client_order_id`, so the API returns the same order instead of charging again.
- `max_retries` (0 to 10, default 2) and `max_retry_delay` (default 60 s) limit the repeats.

## When "nothing was charged" is proven

The outcome of a purchase is known only when the API confirmed the order, or when every attempt got a
refusal that the API contract describes for its status, in its documented form:

| Status | Counts as a refusal when |
|---|---|
| 401 | always, by the status alone, even when the body is cut |
| 400 | `application/json` with code `insufficient_balance`, `invalid_address`, `receiver_not_activated`, `invalid_resource_value`, `invalid_rent_duration`, `invalid_client_order_id`, `key_daily_limit` or `invalid_request` |
| 400 | `application/problem+json` (a validation problem) whose `errors` is a non-empty object of string arrays |
| 403 | `application/json` with code `forbidden` or `recipient_not_allowed` |
| 409 | `application/json` with code `idempotency_conflict` or `price_changed` |
| 429 | `application/json` with code `rate_limited` |
| 503 | `application/json` with code `system_inactive` or `check_unavailable` |

If any attempt may have reached the API, the call raises `PurchaseOutcomeUnknownError`, even when a later
attempt was refused. Such attempts are:

- no answer, or a cut answer (other than 401);
- 500, 502, 504;
- an HTML page;
- a code of another status, such as 409 `rate_limited`;
- a 200 without a readable confirmation.

A refusal speaks only about that call. If an earlier call with the same `client_order_id` had an unknown
outcome, that outcome stays unknown. Repeat the purchase with the same `client_order_id` and the same
parameters, or find it with `list_orders()`. A new `client_order_id` would be a second purchase.

The "no" rows of the README error table follow the same rule.

## `buy_and_wait` and `wait_for_order`

- They ask for the status every `poll_interval` seconds (default 3) until `ResourcesDelegated` (delivered)
  or `Refunded` (not delivered, the money is back on the balance). `Refunded` is a normal result, not an error.
- `timeout` (default 300 s) and `poll_interval` are checked before the purchase is sent.
- `timeout` is one limit for all status requests and pauses, counted from the moment the order was accepted.
- Sending the purchase is not part of `timeout`. It is bounded by the client `timeout` and `max_retries`.
- An answer that comes after the limit is not used.
- When the time runs out, `WaitTimeoutError` is raised with `order_id`. It does not mean "not bought".
- A status answer that names another order is not taken: it raises `OrderCheckFailedError`.
- When the purchase answer already has a final status (a repeat of a finished order), `buy_and_wait`
  returns that answer at once, without `delegationHash`. `get_order(id)` has it.

### DNS and the time limit

The limit cuts a status request once its connection is open. The system resolver finds the address of the
server (DNS), and the library does not cut it. Opening the connection is bounded by the client `timeout`
for each address tried. So with a slow resolver, the wait can last longer than `timeout`.

## Answers and units

- Answers are dicts exactly as the API sends them (camelCase field names), new fields included.
- 1 TRX = 1 000 000 SUN. Prices are in SUN per unit of Energy, balances in TRX.
- An unknown status is not final. `is_final_status(status)` follows that rule.
- Of the optional query parameters, only `extended` of `GET /energy/info` is offered. Other API options,
  such as the server-side `wait=1`, are not: `wait_for_order` polls instead.

## Batch and quote items

Items of `create_orders` and `quote` are dicts:

- `{"receiveAddress": "...", "resourceValue": 65000}`, or
- `{"receiveAddress": "...", "transfers": 1}`.

Use `transfers` (1 to 30) for every item, or `resourceValue` (at least 32000) for every item.
`create_orders` takes up to 20 items.

## Methods and API paths

| Method | API |
|---|---|
| `get_energy_info` | `GET /energy/info` |
| `get_deposit_order` | `GET /energy/order/{depositHash}` |
| `create_order` | `POST /energy/order` |
| `create_orders` | `POST /energy/orders` |
| `quote` | `POST /energy/quote` |
| `get_order` | `GET /energy/order/api/{id}` |
| `list_orders` | `GET /energy/orders` |
| `get_account_info` | `GET /account/info` |
| `get_balance` | `GET /account/balance` |
| `get_recharge_address` | `GET /account/recharge-address` |
| `wait_for_order` | polls `GET /energy/order/api/{id}` |
| `buy_and_wait` | `create_order` + `wait_for_order` |

## Errors

- Wrong arguments or options (a missing `client_order_id`, a bad address, an amount out of range) raise a
  standard `ValueError` (or `TypeError`) before anything is sent. They are not `TrengyError`.
- `ApiError` is the base of the HTTP errors. It has `status`, `code` (`None` when the body has none),
  `request_id` (the `X-Request-Id` header), `retry_after` and `details` (the parsed body).
- `PurchaseOutcomeUnknownError` has `client_order_id`, `status`, `code` and `request_id`.
- `OrderCheckFailedError` has `order_id`, `client_order_id` and `last_status`. Its `__cause__` is the error of the check.
- `WaitTimeoutError` has `order_id` and `last_status`.
- `ServiceUnavailableError` covers `system_inactive`, `check_unavailable` and server failures of a read.
- `PermissionDeniedError` covers `forbidden` (a read-only key) and `recipient_not_allowed`.
- `NotFoundError` means no such order, or a TRX transfer that the API has not seen yet.
- `RateLimitError` has the pause the API asks for in `retry_after`.
- Branch on the class, `status` and `code`, never on the message text. New codes may appear.

## Key handling

- Without `api_key`, the client takes the `TRENGY_API_KEY` environment variable, but only with the default
  address `https://trengy.io`. With another `base_url`, pass the key yourself.
- Only `https` base URLs are accepted (plain `http` only for `localhost`).
- The key is sent only in the `X-Api-Key` header, never in a URL. Redirects are not followed, so the key
  never goes to another address.
- The key is removed from every string value of error messages, error fields and logs, even when an answer
  repeats it. Names of fields and numbers are kept as they are, so a key that an answer puts into a field
  name stays there.
- `repr(client)` does not show the key. The client cannot be pickled.
- A key must be printable ASCII, at least 16 characters.

## Logging

- `log` is a callback that receives a dict for each answer, repeat and connection failure.
- The same events go to the `trengy` logger at DEBUG level.
- The client `timeout` covers one request, including reading the whole answer.
