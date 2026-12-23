"""Second independent review (REVIEW2, letters A-K): one test or more per letter.

The package is used through ``T.<name>``, so against an older version every test fails on its own.
"""

from __future__ import annotations

import json
import re
import time
import unittest
from typing import Any, Dict, List

import trengy as T

from .fake_server import ADDRESS, TEST_KEY, FakeServer

ORDER = "/energy/order"
BATCH = "/energy/orders"
STATUS = re.compile(r"^/energy/order/api/")


class Review2Test(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeServer()
        self.client = T.Trengy(TEST_KEY, base_url=self.fake.url, timeout=2, max_retry_delay=0.02)

    def tearDown(self) -> None:
        self.fake.close()

    def plan(self, *steps: Dict[str, Any]) -> None:
        self.fake.state.plan.extend(steps)

    def order(self, client_order_id: str = "r2-1", **extra: Any) -> Dict[str, Any]:
        return {"receive_address": ADDRESS, "resource_value": 65000, "client_order_id": client_order_id, **extra}

    def posts(self, path: str = ORDER) -> List[Dict[str, Any]]:
        return [r for r in self.fake.state.requests if r["method"] == "POST" and r["url"].endswith(path)]

    def gets(self) -> List[Dict[str, Any]]:
        return [r for r in self.fake.state.requests if r["method"] == "GET" and "/energy/order/api/" in r["url"]]

    def raised(self, call: Any) -> BaseException:
        try:
            call()
        except Exception as error:  # noqa: BLE001
            return error
        self.fail("nothing raised")

    def assert_unknown(self, error: BaseException) -> None:
        self.assertIsInstance(error, T.PurchaseOutcomeUnknownError, f"{type(error).__name__}: {error}")

    # ---- A: the waiting options are checked before the purchase ----

    def test_a_wait_options_checked_before_purchase(self) -> None:
        for options in ({"timeout": -1}, {"poll_interval": float("nan")}, {"timeout": "soon"}):
            with self.subTest(options=options):
                error = self.raised(lambda: self.client.buy_and_wait(**self.order("a-1"), **options))
                self.assertIsInstance(error, ValueError)
                self.assertEqual(len(self.posts()), 0)

    # ---- B: the status of another order is never taken; a final status from the purchase answer stays ----

    def test_b_status_of_another_order_is_check_failed(self) -> None:
        self.plan({"method": "GET", "path": STATUS, "status": 200, "json": {"id": 999999, "status": "Refunded"}})
        error = self.raised(lambda: self.client.buy_and_wait(**self.order("b-1"), timeout=3, poll_interval=0))
        self.assertIsInstance(error, T.OrderCheckFailedError, f"{type(error).__name__}: {error}")
        assert isinstance(error, T.OrderCheckFailedError)
        self.assertEqual(error.order_id, 1000)
        self.assertEqual(error.client_order_id, "b-1")

    def test_b_status_without_id_is_check_failed(self) -> None:
        self.plan({"method": "GET", "path": STATUS, "status": 200, "json": {"status": "ResourcesDelegated"}})
        error = self.raised(lambda: self.client.wait_for_order(1000, timeout=3, poll_interval=0))
        self.assertIsInstance(error, T.OrderCheckFailedError)

    def test_b_final_status_of_the_purchase_answer_is_returned_without_get(self) -> None:
        self.fake.state.status_sequence = ["Refunded"]
        self.client.create_order(**self.order("b-2"))
        self.plan({"method": "GET", "path": STATUS, "status": 401, "json": {"title": "Unauthorized"}})
        result = self.client.buy_and_wait(**self.order("b-2"), timeout=3, poll_interval=0)
        self.assertEqual(result["status"], "Refunded")
        self.assertEqual(result["id"], 1000)
        self.assertEqual(len(self.gets()), 0)
        self.assertEqual(self.fake.state.charges, 1)

    # ---- C: only a documented refusal in the documented form is "nothing charged" ----

    def test_c_undocumented_refusals_are_unknown(self) -> None:
        for name, step in (
            ("400 html", {"status": 400, "text": "<html>Bad Request</html>", "headers": {"Content-Type": "text/html"}}),
            ("400 unknown code", {"status": 400, "json": {"code": "gateway_rejected", "message": "x"}}),
            ("400 no code no errors", {"status": 400, "json": {"message": "x"}}),
            ("409 no code", {"status": 409, "json": {"title": "Conflict"}}),
        ):
            with self.subTest(name):
                self.plan({"method": "POST", "path": ORDER, **step})
                self.assert_unknown(self.raised(lambda: self.client.create_order(**self.order("c-1"))))

    def test_c_documented_refusals_stay_refusals(self) -> None:
        for name, step, cls in (
            ("400 code", {"status": 400, "json": {"code": "insufficient_balance", "message": "x"}}, T.BadRequestError),
            ("400 problem", {"status": 400, "json": {"title": "bad", "errors": {"resourceValue": ["x"]}}, "headers": {"Content-Type": "application/problem+json"}}, T.BadRequestError),
            ("401 any body", {"status": 401, "text": "nope"}, T.AuthenticationError),
        ):
            with self.subTest(name):
                self.plan({"method": "POST", "path": ORDER, **step})
                error = self.raised(lambda: self.client.create_order(**self.order("c-2")))
                self.assertIsInstance(error, cls, f"{type(error).__name__}: {error}")

    # ---- F: server strings are cleaned before diagnostics; a client_order_id with the key is refused ----

    def test_f_last_status_never_carries_the_key(self) -> None:
        self.client.create_order(**self.order("f-1"))
        self.plan(
            {"method": "GET", "path": STATUS, "status": 200, "json": {"id": 1000, "status": f"Pending {TEST_KEY}"}},
            {"method": "GET", "path": STATUS, "status": 200, "json": {"id": 1000, "status": f"Pending {TEST_KEY}"}, "delay": 0.3},
        )
        error = self.raised(lambda: self.client.wait_for_order(1000, timeout=0.15, poll_interval=0))
        self.assertIsInstance(error, T.WaitTimeoutError, f"{type(error).__name__}: {error}")
        assert isinstance(error, T.WaitTimeoutError)
        self.assertIn("[REDACTED]", error.last_status or "")
        self.assertNotIn(TEST_KEY, str(error) + repr(vars(error)))

    def test_f_client_order_id_with_the_key_is_refused(self) -> None:
        self.assertIsInstance(self.raised(lambda: self.client.create_order(**self.order(f"id-{TEST_KEY}"))), ValueError)
        batch: Dict[str, Any] = {"client_order_id": TEST_KEY, "items": [{"receiveAddress": ADDRESS, "transfers": 1}]}
        self.assertIsInstance(self.raised(lambda: self.client.create_orders(**batch)), ValueError)
        self.assertEqual(len(self.fake.state.requests), 0)

    # ---- G: the deadline is checked after the answer is read, before a status is returned ----

    def test_g_final_status_read_after_deadline_is_not_returned(self) -> None:
        self.fake.state.status_sequence = ["ResourcesDelegated"]
        self.client.create_order(**self.order("g-1"))

        def slow(event: Dict[str, Any]) -> None:
            if event.get("method") == "GET" and event.get("event") == "response":
                time.sleep(0.12)

        slow_client = T.Trengy(TEST_KEY, base_url=self.fake.url, log=slow)
        error = self.raised(lambda: slow_client.wait_for_order(1000, timeout=0.055, poll_interval=0))
        self.assertIsInstance(error, T.WaitTimeoutError, f"{type(error).__name__}: {error}")

    # ---- I: short keys are refused; cleaning keeps names and numbers ----

    def test_i_short_key_is_refused(self) -> None:
        self.assertIsInstance(self.raised(lambda: T.Trengy("short-key-15chr", base_url=self.fake.url)), ValueError)
        T.Trengy("long-enough-16ch", base_url=self.fake.url)

    def test_i_cleaning_keeps_field_names_and_numbers(self) -> None:
        key = "maximumEnergyAvailable"
        named = T.Trengy(key, base_url=self.fake.url, max_retries=0)
        self.plan({"method": "POST", "path": ORDER, "status": 400, "json": {"code": "invalid_resource_value", "message": f"limit {key}", "maximumEnergyAvailable": 50000}})
        error = self.raised(lambda: named.create_order(**self.order("i-1")))
        self.assertIsInstance(error, T.BadRequestError, f"{type(error).__name__}: {error}")
        assert isinstance(error, T.BadRequestError)
        self.assertEqual(error.code, "invalid_resource_value")
        assert error.details is not None
        self.assertEqual(error.details["maximumEnergyAvailable"], 50000)
        self.assertEqual(error.details["message"], "limit [REDACTED]")

    # ---- J: None is "not given"; whole numbers 17.0 are 17; ids beyond the safe range are not confirmations ----

    def test_j_none_fields_are_not_sent(self) -> None:
        result = self.client.create_orders(
            client_order_id="j-1", items=[{"receiveAddress": ADDRESS, "resourceValue": 32000, "transfers": None}]  # type: ignore[typeddict-item]
        )
        self.assertEqual(len(result["orders"]), 1)
        sent = json.loads(self.posts(BATCH)[0]["body"])
        self.assertEqual(sorted(sent["items"][0]), ["receiveAddress", "resourceValue"])

    def test_j_whole_float_is_a_whole_number(self) -> None:
        self.plan({"method": "POST", "path": ORDER, "status": 200, "text": '{"id":17.0,"status":"Created","chargedInSun":32000.0}', "headers": {"Content-Type": "application/json"}})
        accepted = self.client.create_order(**self.order("j-2"))
        self.assertEqual(accepted["id"], 17)
        self.assertIsInstance(accepted["id"], int)
        self.assertIsInstance(accepted["chargedInSun"], int)

    def test_j_id_beyond_the_safe_range_is_unknown(self) -> None:
        self.plan({"method": "POST", "path": ORDER, "status": 200, "text": '{"id":9007199254740993,"status":"Created","chargedInSun":1}', "headers": {"Content-Type": "application/json"}})
        self.assert_unknown(self.raised(lambda: self.client.create_order(**self.order("j-3"))))

    def test_j_orders_object_is_unknown(self) -> None:
        self.plan({"method": "POST", "path": BATCH, "status": 200, "json": {"orders": {"0": {"id": 5, "status": "Created"}}, "chargedInSun": 1}})
        batch: Dict[str, Any] = {"client_order_id": "j-4", "items": [{"receiveAddress": ADDRESS, "transfers": 1}]}
        self.assert_unknown(self.raised(lambda: self.client.create_orders(**batch)))

    # ---- K: a cut body keeps the status and the request id ----

    def test_k_401_with_cut_body_stays_a_refusal(self) -> None:
        self.plan({"method": "POST", "path": ORDER, "status": 401, "json": {"title": "Unauthorized", "detail": "x" * 200}, "partial_body": True, "headers": {"X-Request-Id": "cut-401"}})
        error = self.raised(lambda: self.client.create_order(**self.order("k-1")))
        self.assertIsInstance(error, T.AuthenticationError, f"{type(error).__name__}: {error}")
        assert isinstance(error, T.AuthenticationError)
        self.assertEqual(error.request_id, "cut-401")
        self.assertEqual(len(self.posts()), 1)

    def test_k_200_with_cut_body_is_unknown_with_status_and_request_id(self) -> None:
        strict = T.Trengy(TEST_KEY, base_url=self.fake.url, max_retries=0)
        self.plan({"method": "POST", "path": ORDER, "status": 200, "json": {"id": 1, "status": "Created", "chargedInSun": 1, "pad": "x" * 200}, "partial_body": True, "headers": {"X-Request-Id": "cut-200"}})
        error = self.raised(lambda: strict.create_order(**self.order("k-2")))
        self.assert_unknown(error)
        assert isinstance(error, T.PurchaseOutcomeUnknownError)
        self.assertEqual(error.status, 200)
        self.assertEqual(error.request_id, "cut-200")


if __name__ == "__main__":
    unittest.main()
