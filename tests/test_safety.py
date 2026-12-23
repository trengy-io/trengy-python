"""Purchase outcome, waiting, key handling and argument checks (independent review of 0.1.0).

The package is used through ``T.<name>``, so against an older version every test fails on its own.
"""

from __future__ import annotations

import json
import os
import re
import time
import traceback
import unittest
from typing import Any, Dict, List, Optional
from unittest import mock

import trengy as T

from .fake_server import ADDRESS, TEST_KEY, FakeServer

ORDER = "/energy/order"
BATCH = "/energy/orders"
STATUS = re.compile(r"^/energy/order/api/")


class SafetyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeServer()
        self.logs: List[Dict[str, Any]] = []
        self.client = T.Trengy(TEST_KEY, base_url=self.fake.url, timeout=2, max_retry_delay=0.02, log=self.logs.append)

    def tearDown(self) -> None:
        self.fake.close()

    def plan(self, *steps: Dict[str, Any]) -> None:
        self.fake.state.plan.extend(steps)

    def order(self, client_order_id: str = "safe-1", **extra: Any) -> Dict[str, Any]:
        return {"receive_address": ADDRESS, "resource_value": 65000, "client_order_id": client_order_id, **extra}

    def batch(self, client_order_id: str = "safe-b") -> Dict[str, Any]:
        return {"client_order_id": client_order_id, "items": [{"receiveAddress": ADDRESS, "transfers": 1}, {"receiveAddress": ADDRESS, "transfers": 1}]}

    def posts(self, path: str = ORDER) -> List[Dict[str, Any]]:
        return [r for r in self.fake.state.requests if r["method"] == "POST" and r["url"].endswith(path)]

    def gets(self) -> List[Dict[str, Any]]:
        return [r for r in self.fake.state.requests if r["method"] == "GET"]

    def assert_unknown(self, error: BaseException, status: Optional[int], code: Any = "skip") -> None:
        cls = getattr(T, "PurchaseOutcomeUnknownError", None)
        self.assertIsNotNone(cls, "PurchaseOutcomeUnknownError is missing")
        self.assertIsInstance(error, cls, f"{type(error).__name__}: {error}")  # type: ignore[arg-type]
        self.assertEqual(getattr(error, "status"), status)
        if code != "skip":
            self.assertEqual(getattr(error, "code"), code)
        self.assertIsInstance(getattr(error, "client_order_id"), str)
        self.assertIn("outcome is unknown", str(error))

    def raised(self, call: Any) -> BaseException:
        try:
            call()
        except Exception as error:  # noqa: BLE001
            return error
        self.fail("nothing raised")

    # ---- MUST 1 ----

    def test_must1_batch_accepted_lost_429_503(self) -> None:
        self.plan(
            {"method": "POST", "path": BATCH, "drop_after_accept": True},
            {"method": "POST", "path": BATCH, "status": 429, "json": {"code": "rate_limited", "message": "x"}, "headers": {"Retry-After": "0"}},
            {"method": "POST", "path": BATCH, "status": 503, "json": {"code": "system_inactive", "message": "x"}, "headers": {"Retry-After": "0", "X-Request-Id": "last-req"}},
        )
        error = self.raised(lambda: self.client.create_orders(**self.batch("b-1")))
        self.assert_unknown(error, 503, "system_inactive")
        self.assertEqual(getattr(error, "client_order_id"), "b-1")
        self.assertEqual(getattr(error, "request_id"), "last-req")
        self.assertEqual(self.fake.state.charges, 2)
        self.assertEqual(len(self.posts(BATCH)), 3)

    def test_must1_mixed_sequences(self) -> None:
        rl = {"status": 429, "json": {"code": "rate_limited", "message": "x"}, "headers": {"Retry-After": "0"}}
        cu = {"status": 503, "json": {"code": "check_unavailable", "message": "x"}, "headers": {"Retry-After": "0"}}
        cases = [
            ("lost -> 429 -> 429", [rl, rl], 429, "rate_limited"),
            ("lost -> 503 -> 503", [cu, cu], 503, "check_unavailable"),
            ("lost -> 400", [{"status": 400, "json": {"code": "insufficient_balance", "message": "x"}}], 400, "insufficient_balance"),
            ("lost -> 400 without code", [{"status": 400, "json": {"title": "bad", "errors": {}}, "headers": {"Content-Type": "application/problem+json"}}], 400, None),
            ("lost -> 401", [{"status": 401, "json": {"title": "Unauthorized"}}], 401, None),
            ("lost -> 409", [{"status": 409, "json": {"code": "idempotency_conflict", "message": "x"}}], 409, "idempotency_conflict"),
        ]
        for index, (name, steps, status, code) in enumerate(cases):
            with self.subTest(name):
                before = len(self.posts())
                self.plan({"method": "POST", "path": ORDER, "drop_after_accept": True}, *({"method": "POST", "path": ORDER, **s} for s in steps))
                error = self.raised(lambda: self.client.create_order(**self.order(f"mix-{index}")))
                self.assert_unknown(error, status, code)
                sent = self.posts()[before:]
                self.assertTrue(all(r["body"] == sent[0]["body"] for r in sent))
        self.assertEqual(self.fake.state.charges, len(cases))

    def test_must1_5xx_and_redirect_on_purchase(self) -> None:
        steps: List[Dict[str, Any]] = [
            {"status": 500, "json": {"title": "x"}},
            {"status": 502, "text": "<html>bad gateway</html>"},
            {"status": 504, "text": "<html>timeout</html>"},
            {"status": 301, "json": {}, "headers": {"Location": "https://example.com/"}},
        ]
        for step in steps:
            with self.subTest(step["status"]):
                self.plan({"method": "POST", "path": ORDER, **step})
                self.assert_unknown(self.raised(lambda: self.client.create_order(**self.order())), step["status"])

    def test_must1_503_without_documented_code(self) -> None:
        for _ in range(3):
            self.plan({"method": "POST", "path": ORDER, "status": 503, "text": "<html>overloaded</html>", "headers": {"Retry-After": "0"}})
        self.assert_unknown(self.raised(lambda: self.client.create_order(**self.order())), 503, None)

    def test_must1_documented_refusals_stay_plain_errors(self) -> None:
        unknown = getattr(T, "PurchaseOutcomeUnknownError", None)
        self.assertIsNotNone(unknown)
        for _ in range(3):
            self.plan({"method": "POST", "path": ORDER, "status": 429, "json": {"code": "rate_limited", "message": "x"}, "headers": {"Retry-After": "0"}})
        error = self.raised(lambda: self.client.create_order(**self.order("r-1")))
        self.assertIsInstance(error, T.RateLimitError)
        self.assertNotIsInstance(error, unknown)  # type: ignore[arg-type]
        for _ in range(3):
            self.plan({"method": "POST", "path": ORDER, "status": 503, "json": {"code": "check_unavailable", "message": "x"}, "headers": {"Retry-After": "0"}})
        self.assertIsInstance(self.raised(lambda: self.client.create_order(**self.order("r-2"))), T.ServiceUnavailableError)
        self.plan({"method": "POST", "path": ORDER, "status": 403, "json": {"code": "forbidden", "message": "x"}})
        self.assertIsInstance(self.raised(lambda: self.client.create_order(**self.order("r-3"))), T.PermissionDeniedError)
        self.assertEqual(self.fake.state.charges, 0)

    # ---- MUST 5 ----

    def test_must5_unreadable_confirmation(self) -> None:
        for text in ("{}", "null", '{"id":"7","status":"Created","chargedInSun":1}', "<html>ok</html>"):
            with self.subTest(text):
                self.plan({"method": "POST", "path": ORDER, "status": 200, "text": text, "headers": {"Content-Type": "application/json"}})
                error = self.raised(lambda: self.client.buy_and_wait(**self.order("c-1"), poll_interval=0.01, timeout=1))
                self.assert_unknown(error, 200)
        self.assertEqual(self.gets(), [])

    def test_must5_batch_without_one_order_per_item(self) -> None:
        self.plan({"method": "POST", "path": BATCH, "status": 200, "json": {"chargedInSun": 1, "replayed": False}})
        self.assert_unknown(self.raised(lambda: self.client.create_orders(**self.batch("bb-1"))), 200)
        self.plan({"method": "POST", "path": BATCH, "status": 200, "json": {"orders": [{"id": 1, "status": "Created"}], "chargedInSun": 1}})
        self.assert_unknown(self.raised(lambda: self.client.create_orders(**self.batch("bb-2"))), 200)

    # ---- SHOULD 2 (same behaviour as JS) ----

    def test_should2_cut_body_is_a_lost_connection(self) -> None:
        self.plan({"method": "POST", "path": ORDER, "partial_body": True})
        self.assertEqual(self.client.create_order(**self.order("cut-1"))["id"], 1000)
        self.assertEqual(self.fake.state.charges, 1)
        self.assertEqual(len(self.posts()), 2)
        self.assertEqual(self.posts()[0]["body"], self.posts()[1]["body"])
        for _ in range(3):
            self.plan({"method": "POST", "path": BATCH, "partial_body": True})
        self.assert_unknown(self.raised(lambda: self.client.create_orders(**self.batch("cut-2"))), 200)

    # ---- MUST 3 ----

    def test_must3_slow_status_request_is_cut(self) -> None:
        self.fake.state.status_sequence = ["ResourcesDelegated"]
        accepted = self.client.create_order(**self.order("w-1"))
        self.plan({"method": "GET", "path": STATUS, "delay": 1.5})
        started = time.monotonic()
        with self.assertRaises(T.WaitTimeoutError) as caught:
            self.client.wait_for_order(accepted["id"], timeout=0.2, poll_interval=0.01)
        self.assertEqual(caught.exception.order_id, accepted["id"])
        self.assertLess(time.monotonic() - started, 0.8)

    def test_must3_slow_body_is_cut(self) -> None:
        # The answer starts in time, but its body would arrive after the limit.
        self.fake.state.status_sequence = ["ResourcesDelegated"]
        accepted = self.client.create_order(**self.order("w-1b"))
        self.plan({"method": "GET", "path": STATUS, "slow_body": 1.5})
        started = time.monotonic()
        with self.assertRaises(T.WaitTimeoutError):
            self.client.wait_for_order(accepted["id"], timeout=0.3, poll_interval=0.01)
        self.assertLess(time.monotonic() - started, 0.8)

    def test_must3_retry_after_longer_than_time_left(self) -> None:
        accepted = self.client.create_order(**self.order("w-2"))
        self.plan({"method": "GET", "path": STATUS, "status": 429, "json": {"code": "rate_limited", "message": "x"}, "headers": {"Retry-After": "5"}})
        started = time.monotonic()
        with self.assertRaises(T.WaitTimeoutError):
            self.client.wait_for_order(accepted["id"], timeout=1, poll_interval=0.01)
        self.assertLess(time.monotonic() - started, 0.6)
        self.assertEqual(len(self.gets()), 1)

    def test_must3_no_request_after_the_limit(self) -> None:
        self.fake.state.status_sequence = ["Created", "Pending"]
        accepted = self.client.create_order(**self.order("w-3"))
        started = time.monotonic()
        with self.assertRaises(T.WaitTimeoutError):
            self.client.wait_for_order(accepted["id"], timeout=0.25, poll_interval=0.1)
        self.assertTrue(all(r["at"] - started < 0.25 for r in self.gets()))
        self.assertLess(time.monotonic() - started, 0.3)

    # ---- MUST 4 ----

    def test_must4_check_fails_after_acceptance(self) -> None:
        self.plan({"method": "GET", "path": STATUS, "status": 401, "json": {"title": "Unauthorized"}})
        error = self.raised(lambda: self.client.buy_and_wait(**self.order("o-17"), poll_interval=0.01, timeout=1))
        cls = getattr(T, "OrderCheckFailedError", None)
        self.assertIsNotNone(cls)
        self.assertIsInstance(error, cls)  # type: ignore[arg-type]
        self.assertEqual(getattr(error, "order_id"), 1000)
        self.assertEqual(getattr(error, "client_order_id"), "o-17")
        self.assertIsNone(getattr(error, "last_status"))
        self.assertIsInstance(error.__cause__, T.AuthenticationError)
        self.assertIn("was accepted", str(error))
        self.assertEqual(self.fake.state.charges, 1)

    # ---- MUST 6 ----

    def test_must6_key_removed_from_every_field_and_log(self) -> None:
        self.fake.state.echo_key = True
        self.fake.state.balance_sun = 0
        errors: List[BaseException] = []
        with self.assertLogs("trengy", level="DEBUG") as captured:
            errors.append(self.raised(lambda: self.client.create_order(**self.order("k-1"))))
            self.plan({"method": "GET", "path": "/account/info", "status": 400, "json": {"code": "x"}, "headers": {"X-Request-Id": None}})
            errors.append(self.raised(self.client.get_account_info))
            self.plan({"method": "POST", "path": ORDER, "drop_after_accept": True}, {"method": "POST", "path": ORDER, "status": 400, "json": {"code": "insufficient_balance"}})
            errors.append(self.raised(lambda: self.client.create_order(**self.order("k-2"))))
        self.assert_unknown(errors[2], 400)
        for error in errors:
            texts = [str(error), repr(error), repr(vars(error)), "".join(traceback.format_exception(error))]
            for text in texts:
                self.assertNotIn(TEST_KEY, text)
        self.assertEqual(getattr(errors[1], "request_id"), "body-[REDACTED]")
        self.assertNotIn(TEST_KEY, json.dumps(self.logs, default=str))
        self.assertNotIn(TEST_KEY, "\n".join(captured.output))

    def test_must6_key_that_cannot_be_a_header(self) -> None:
        for bad in ("ключ-секрет-123", "key with space", "a\tb"):
            with self.subTest(bad):
                error = self.raised(lambda: T.Trengy(bad))
                self.assertIsInstance(error, ValueError)
                self.assertNotIn(bad, str(error))
                self.assertNotIn(bad, repr(error.args))

    # ---- MUST 7 ----

    def test_must7_env_key_only_with_trengy_io(self) -> None:
        with mock.patch.dict(os.environ, {"TRENGY_API_KEY": TEST_KEY}):
            other = T.Trengy(base_url=self.fake.url)
            self.assertFalse(other.has_api_key)
            with self.assertRaisesRegex(T.TrengyError, "only with https://trengy.io"):
                other.get_balance()
            self.assertEqual(self.fake.state.requests, [])
            self.assertFalse(T.Trengy(base_url="https://example.com/api/v1").has_api_key)
            self.assertTrue(T.Trengy().has_api_key)
            self.assertTrue(T.Trengy(base_url="https://trengy.io/api/v1/").has_api_key)
            self.assertTrue(T.Trengy(TEST_KEY, base_url=self.fake.url).has_api_key)

    # ---- SHOULD 5 ----

    def test_should5_documented_bounds(self) -> None:
        astral = "\U0001F600"
        bad_calls = [
            lambda: self.client.create_order(**self.order(astral * 40)),
            lambda: self.client.create_order(**self.order(resource_value=31_999)),
            lambda: self.client.create_orders(client_order_id="x", items=[{"transfers": 1}]),  # type: ignore[typeddict-item]
            lambda: self.client.create_orders(client_order_id="x", items=[{"receiveAddress": ADDRESS, "transfers": 31}]),
            lambda: self.client.create_orders(client_order_id="x", items=[{"receiveAddress": ADDRESS}]),
            lambda: self.client.create_orders(client_order_id="x", items=[{"receiveAddress": ADDRESS, "transfers": 1}, {"receiveAddress": ADDRESS, "resourceValue": 40000}]),
            lambda: self.client.quote(items=[{"receiveAddress": ADDRESS, "resourceValue": 100, "transfers": 1}]),
            lambda: self.client.list_orders(limit=101),
        ]
        for index, call in enumerate(bad_calls):
            with self.subTest(index):
                self.assertIsInstance(self.raised(call), ValueError)
        self.assertEqual(self.fake.state.requests, [])
        self.client.create_order(**self.order(astral * 32))
        self.client.list_orders(limit=100)
        self.assertEqual(len(self.fake.state.requests), 2)

    # ---- SHOULD 7 ----

    def test_should7_options_and_pause_limit(self) -> None:
        for options in ({"max_retries": -1}, {"max_retries": 11}, {"timeout": 0}, {"timeout": float("nan")}, {"max_retry_delay": -1}):
            with self.subTest(options):
                self.assertIsInstance(self.raised(lambda: T.Trengy(None, **options)), ValueError)
        quick = T.Trengy(TEST_KEY, base_url=self.fake.url, max_retry_delay=0)
        for _ in range(3):
            self.plan({"method": "GET", "path": "/account/balance", "drop": True})
        started = time.monotonic()
        with self.assertRaises(T.ApiConnectionError):
            quick.get_balance()
        self.assertLess(time.monotonic() - started, 0.3)


if __name__ == "__main__":
    unittest.main()
