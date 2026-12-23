# Changelog

## 0.1.1 - Documentation rewritten, no code changes

- README rewritten to be shorter and easier to read; fine points moved to `docs/details.md`.

## 0.1.0 - 2026-12-23

- First release: every current method of Trengy API v1 (energy info, order by TRX transfer hash,
  purchase, batch purchase, quote, order status, order list, account info, balance, top-up address).
- `buy_and_wait` / `wait_for_order`: poll until `ResourcesDelegated` or `Refunded`, with a time limit.
- Safe automatic repeats of purchases (same body, same `client_order_id`) after a connection failure, 429 and 503.
- Typed errors with HTTP status, `code` and `X-Request-Id`.
- Typed (`py.typed`, TypedDict answers), Python 3.10+, no dependencies.
- `PurchaseOutcomeUnknownError` whenever a purchase may have reached the API and no answer proved the
  outcome; a 200 without a readable confirmation counts. `OrderCheckFailedError` when the status check of an
  accepted order fails.
- The wait time limit covers all status requests and pauses, counted from acceptance.
- The key is removed from every string value of errors and log events (names of fields are kept); `TRENGY_API_KEY` is used only with
  `https://trengy.io`; documented argument bounds are checked before sending.
