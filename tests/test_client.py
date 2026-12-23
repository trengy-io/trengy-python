from __future__ import annotations

import json
import logging
import pickle
import re
import time
import traceback
import unittest
from typing import Any, Dict, List

from trengy import (
    ApiConnectionError,
    ApiError,
    AuthenticationError,
    BadRequestError,
    ConflictError,
    PurchaseOutcomeUnknownError,
    RateLimitError,
    ServiceUnavailableError,
    Trengy,
    TrengyError,
    WaitTimeoutError,
    is_final_status,
)

from .fake_server import ADDRESS, TEST_KEY, FakeServer


class ClientTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeServer()
        self.logs: List[Dict[str, Any]] = []
        self.client = Trengy(TEST_KEY, base_url=self.fake.url, timeout=2, log=self.logs.append)

    def tearDown(self) -> None:
        self.fake.close()

    def order(self, client_order_id: str = "order-1", **extra: Any) -> Dict[str, Any]:
        return {"receive_address": ADDRESS, "resource_value": 65000, "client_order_id": client_order_id, **extra}

    def purchases(self) -> List[Dict[str, Any]]:
        return [r for r in self.fake.state.requests if r["method"] == "POST" and r["url"].endswith("/energy/order")]

    def test_success_buy_and_wait(self) -> None:
        result = self.client.buy_and_wait(**self.order(), poll_interval=0.01, timeout=5)
        self.assertEqual(result["status"], "ResourcesDelegated")
        self.assertEqual(dict(result)["clientOrderId"], "order-1")
        self.assertEqual(self.fake.state.charges, 1)
        sent = json.loads(self.purchases()[0]["body"])
        self.assertEqual(sent, {"receiveAddress": ADDRESS, "resourceValue": 65000, "rentDurationInHours": 1, "clientOrderId": "order-1"})
        self.assertEqual(self.purchases()[0]["headers"]["x-api-key"], TEST_KEY)

    def test_refunded_is_returned(self) -> None:
        self.fake.state.status_sequence = ["Created", "Refunded"]
        result = self.client.buy_and_wait(**self.order(), poll_interval=0.01, timeout=5)
        self.assertEqual(result["status"], "Refunded")

    def test_wait_timeout_carries_order_number(self) -> None:
        self.fake.state.status_sequence = ["Created", "Pending"]
        with self.assertRaises(WaitTimeoutError) as caught:
            self.client.buy_and_wait(**self.order("slow-1"), poll_interval=0.02, timeout=0.2)
        error = caught.exception
        self.assertEqual(error.order_id, 1000)
        self.assertEqual(error.client_order_id, "slow-1")
        self.assertEqual(error.last_status, "Pending")
        self.assertIn("Order 1000 was accepted", str(error))
        self.assertIn('not "not bought"', str(error))
        self.assertEqual(self.fake.state.charges, 1)

    def test_drop_after_accepted_purchase_no_second_charge(self) -> None:
        self.fake.state.plan.append({"method": "POST", "path": "/energy/order", "drop_after_accept": True})
        result = self.client.create_order(**self.order("drop-1"))
        self.assertEqual(result["id"], 1000)
        self.assertEqual(self.fake.state.charges, 1)
        requests = self.purchases()
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]["body"], requests[1]["body"])
        self.assertEqual(json.loads(requests[1]["body"])["clientOrderId"], "drop-1")
        self.assertTrue(any(e["event"] == "connection_error" for e in self.logs))

    def test_drop_every_attempt_names_client_order_id(self) -> None:
        for _ in range(3):
            self.fake.state.plan.append({"method": "POST", "path": "/energy/order", "drop": True})
        with self.assertRaises(PurchaseOutcomeUnknownError) as caught:
            self.client.create_order(**self.order("drop-2"))
        self.assertEqual(caught.exception.client_order_id, "drop-2")
        self.assertIsNone(caught.exception.status)
        self.assertIn("same client_order_id and the same parameters", str(caught.exception))
        self.assertEqual(len(self.purchases()), 3)
        for _ in range(3):
            self.fake.state.plan.append({"method": "GET", "path": "/account/balance", "drop": True})
        with self.assertRaises(ApiConnectionError):
            self.client.get_balance()

    def test_400_with_code(self) -> None:
        self.fake.state.balance_sun = 0
        with self.assertRaises(BadRequestError) as caught:
            self.client.create_order(**self.order())
        error = caught.exception
        self.assertEqual((error.status, error.code, error.request_id), (400, "insufficient_balance", "req-1"))
        self.assertEqual(len(self.purchases()), 1)

    def test_400_without_code(self) -> None:
        self.fake.state.plan.append({
            "method": "POST", "path": "/energy/order", "status": 400,
            "json": {"title": "One or more validation errors occurred.", "status": 400, "errors": {"resourceValue": ["bad"]}},
            "headers": {"Content-Type": "application/problem+json"},
        })
        with self.assertRaises(BadRequestError) as caught:
            self.client.create_order(**self.order())
        self.assertIsNone(caught.exception.code)
        self.assertEqual(caught.exception.details["errors"], {"resourceValue": ["bad"]})  # type: ignore[index]
        self.fake.state.plan.append({"method": "GET", "path": re.compile(r"^/energy/order/"), "status": 400, "text": "Invalid deposit hash"})
        with self.assertRaises(BadRequestError) as caught:
            self.client.get_deposit_order("a" * 64)
        self.assertIsNone(caught.exception.code)
        self.assertIsNone(caught.exception.details)
        self.assertIn("Invalid deposit hash", str(caught.exception))

    def test_non_json_200(self) -> None:
        self.fake.state.plan.append({"method": "GET", "path": "/energy/info", "status": 200, "text": "<html>oops</html>"})
        with self.assertRaises(ApiError) as caught:
            self.client.get_energy_info()
        self.assertEqual((caught.exception.status, caught.exception.code), (200, None))

    def test_401(self) -> None:
        wrong = Trengy("TEST-WRONG-KEY-0123456789", base_url=self.fake.url)
        with self.assertRaises(AuthenticationError) as caught:
            wrong.get_balance()
        self.assertEqual((caught.exception.status, caught.exception.code), (401, None))

    def test_409(self) -> None:
        self.client.create_order(**self.order("same"))
        with self.assertRaises(ConflictError) as caught:
            self.client.create_order(**{**self.order("same"), "resource_value": 70000})
        self.assertEqual(caught.exception.code, "idempotency_conflict")
        with self.assertRaises(ConflictError) as caught:
            self.client.create_order(**self.order("p", expected_price=40))
        self.assertEqual(caught.exception.code, "price_changed")
        self.assertEqual(caught.exception.details["energyUnitPriceInSun"], 38)  # type: ignore[index]
        self.assertEqual(self.fake.state.charges, 1)

    def test_429_retry_after(self) -> None:
        self.fake.state.plan.append({"method": "POST", "path": "/energy/order", "status": 429,
                                     "json": {"code": "rate_limited", "message": "slow down"}, "headers": {"Retry-After": "1"}})
        started = time.monotonic()
        result = self.client.create_order(**self.order("rl-1"))
        self.assertGreaterEqual(time.monotonic() - started, 0.9)
        self.assertEqual(result["id"], 1000)
        requests = self.purchases()
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]["body"], requests[1]["body"])
        self.assertTrue(any(e["event"] == "retry" and e.get("status") == 429 and e["delay"] == 1 for e in self.logs))

    def test_429_too_long(self) -> None:
        strict = Trengy(TEST_KEY, base_url=self.fake.url, max_retry_delay=5)
        self.fake.state.plan.append({"method": "GET", "path": "/account/balance", "status": 429,
                                     "json": {"code": "rate_limited", "message": "x"}, "headers": {"Retry-After": "120"}})
        with self.assertRaises(RateLimitError) as caught:
            strict.get_balance()
        self.assertEqual((caught.exception.retry_after, caught.exception.code), (120, "rate_limited"))

    def test_503(self) -> None:
        self.fake.state.plan.append({"method": "POST", "path": "/energy/order", "status": 503,
                                     "json": {"code": "check_unavailable", "message": "x"}, "headers": {"Retry-After": "0"}})
        self.assertEqual(self.client.create_order(**self.order("u-1"))["id"], 1000)
        self.assertEqual(self.fake.state.charges, 1)
        for _ in range(3):
            self.fake.state.plan.append({"method": "POST", "path": "/energy/order", "status": 503,
                                         "json": {"code": "system_inactive", "message": "paused"}, "headers": {"Retry-After": "0"}})
        with self.assertRaises(ServiceUnavailableError) as caught:
            self.client.create_order(**self.order("u-2"))
        self.assertEqual(caught.exception.code, "system_inactive")
        self.assertEqual(self.fake.state.charges, 1)

    def test_500_purchase_not_repeated(self) -> None:
        self.fake.state.plan.append({"method": "POST", "path": "/energy/order", "status": 500, "json": {"title": "x"}})
        with self.assertRaises(PurchaseOutcomeUnknownError) as caught:
            self.client.create_order(**self.order())
        self.assertEqual(caught.exception.status, 500)
        self.assertEqual(len(self.purchases()), 1)

    def test_unknown_field_and_status(self) -> None:
        info = self.client.get_energy_info()
        self.assertEqual(info["brandNewField"], {"nested": True})  # type: ignore[typeddict-item]
        self.fake.state.status_sequence = ["Created", "QuantumQueued", "ResourcesDelegated"]
        result = self.client.buy_and_wait(**self.order(), poll_interval=0.01, timeout=5)
        self.assertEqual(result["status"], "ResourcesDelegated")
        self.assertEqual(result["someFutureField"], "ignored by clients")  # type: ignore[typeddict-item]
        self.assertFalse(is_final_status("QuantumQueued"))
        self.assertTrue(is_final_status("Failed", "deposit"))
        self.assertFalse(is_final_status("Failed", "api"))

    def test_unknown_error_code(self) -> None:
        self.fake.state.plan.append({"method": "GET", "path": "/account/info", "status": 418, "json": {"code": "brand_new_code", "message": "x"}})
        with self.assertRaises(ApiError) as caught:
            self.client.get_account_info()
        self.assertEqual((caught.exception.status, caught.exception.code), (418, "brand_new_code"))

    def test_key_never_leaks(self) -> None:
        self.fake.state.leak_key_in_errors = True
        self.fake.state.balance_sun = 0
        errors: List[BaseException] = []
        with self.assertLogs("trengy", level="DEBUG") as captured:
            try:
                self.client.create_order(**self.order())
            except TrengyError as error:
                errors.append(error)
            offline = Trengy(TEST_KEY, base_url="http://127.0.0.1:1/api/v1", max_retries=1, log=self.logs.append)
            for call in (offline.get_balance, lambda: offline.create_order(**self.order("x"))):
                try:
                    call()
                except TrengyError as error:
                    errors.append(error)
        self.assertEqual(len(errors), 3)
        for raised in errors:
            texts = [str(raised), repr(raised), "".join(traceback.format_exception(raised)), repr(vars(raised))]
            for text in texts:
                self.assertNotIn(TEST_KEY, text)
        self.assertIn("[REDACTED]", str(errors[0]))
        self.assertNotIn(TEST_KEY, json.dumps(self.logs, default=str))
        self.assertNotIn(TEST_KEY, "\n".join(captured.output))
        self.assertNotIn(TEST_KEY, repr(self.client))
        with self.assertRaises(TypeError):
            pickle.dumps(self.client)
        for request in self.fake.state.requests:
            self.assertNotIn(TEST_KEY, request["url"])

    def test_redirect_refused(self) -> None:
        other = FakeServer()
        try:
            self.fake.state.plan.append({"method": "GET", "path": "/account/balance", "status": 302,
                                         "headers": {"Location": f"{other.url}/account/balance"}, "json": {}})
            with self.assertRaises(ApiError) as caught:
                self.client.get_balance()
            self.assertEqual(caught.exception.status, 302)
            self.assertIn("redirect refused", str(caught.exception))
            self.assertEqual(other.state.requests, [])
        finally:
            other.close()

    def test_client_order_id_required(self) -> None:
        with self.assertRaises(TypeError):
            self.client.create_order(receive_address=ADDRESS, resource_value=65000)  # type: ignore[call-arg]
        with self.assertRaises(ValueError):
            self.client.create_order(receive_address=ADDRESS, resource_value=65000, client_order_id="")
        with self.assertRaises(ValueError):
            self.client.create_order(**self.order("x" * 65))
        with self.assertRaises(TypeError):
            self.client.create_orders(items=[{"receiveAddress": ADDRESS, "transfers": 1}])  # type: ignore[call-arg]
        with self.assertRaises(ValueError):
            self.client.get_deposit_order("../account/info")
        self.assertEqual(self.fake.state.requests, [])

    def test_keyed_methods_need_key(self) -> None:
        anonymous = Trengy(base_url=self.fake.url)
        if anonymous.has_api_key:  # TRENGY_API_KEY may be set in the environment
            self.skipTest("TRENGY_API_KEY is set")
        self.assertEqual(anonymous.get_energy_info()["energyUnitPriceInSun"], 38)
        self.assertEqual(anonymous.get_deposit_order("A" * 64)["status"], "Pending")
        with self.assertRaisesRegex(TrengyError, "needs an API key"):
            anonymous.get_balance()
        self.assertTrue(all("x-api-key" not in r["headers"] for r in self.fake.state.requests))

    def test_every_method_path(self) -> None:
        c = self.client
        c.get_energy_info(extended=True)
        c.get_deposit_order("b" * 64)
        accepted = c.create_order(**self.order("all-1", expected_price=38))
        items: List[Any] = [{"receiveAddress": ADDRESS, "transfers": 1}, {"receiveAddress": ADDRESS, "transfers": 2}]
        self.assertEqual(len(c.create_orders(items=items, client_order_id="batch-1")["orders"]), 2)
        self.assertTrue(c.create_orders(items=items, client_order_id="batch-1")["replayed"])
        self.assertEqual(c.quote(items=[{"receiveAddress": ADDRESS, "transfers": 2}])["items"][0]["transfers"], 2)
        self.assertEqual(c.get_order(accepted["id"])["id"], accepted["id"])
        page = c.list_orders(page=1, limit=2)
        self.assertEqual((len(page["orders"]), page["hasMore"]), (2, True))
        self.assertTrue(c.get_account_info()["rechargeAddress"]["ready"])
        self.assertIsInstance(c.get_balance()["balance"], float)
        self.assertEqual(c.get_recharge_address()["address"], ADDRESS)
        self.assertEqual(self.fake.state.charges, 3)
        paths = [f"{r['method']} {r['url'].replace('/api/v1', '', 1)}" for r in self.fake.state.requests]
        self.assertEqual(paths, [
            "GET /energy/info?extended=1",
            f"GET /energy/order/{'b' * 64}",
            "POST /energy/order",
            "POST /energy/orders",
            "POST /energy/orders",
            "POST /energy/quote",
            f"GET /energy/order/api/{accepted['id']}",
            "GET /energy/orders?page=1&limit=2",
            "GET /account/info",
            "GET /account/balance",
            "GET /account/recharge-address",
        ])
        self.assertTrue(all(r["headers"]["user-agent"] == "trengy-python/0.1.1" for r in self.fake.state.requests))

    def test_base_url_rules(self) -> None:
        with self.assertRaises(ValueError):
            Trengy(base_url="http://trengy.io/api/v1")
        with self.assertRaises(ValueError):
            Trengy(base_url="https://user:pass@trengy.io/api/v1")
        with self.assertRaises(ValueError):
            Trengy("a\r\nX-Evil: 1")
        self.assertEqual(Trengy().base_url, "https://trengy.io/api/v1")


if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)
    unittest.main()
