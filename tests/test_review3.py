"""Third review: a purchase refusal is proven only by status, code and form together (``_PURCHASE_REFUSALS``)."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union

import trengy as T
from trengy import _client

from .fake_server import ADDRESS, TEST_KEY, FakeServer

ORDER = "/energy/order"
BATCH = "/energy/orders"
JSON_TYPE = "application/json"
PROBLEM = "application/problem+json"

Case = Tuple[str, int, str, Union[str, Dict[str, Any]]]

# Every refusal the contract documents: (name, status, Content-Type, body).
REFUSED: List[Case] = [
    *[
        (f"400 {code}", 400, JSON_TYPE, {"code": code, "message": "x"})
        for code in (
            "insufficient_balance",
            "invalid_address",
            "receiver_not_activated",
            "invalid_resource_value",
            "invalid_rent_duration",
            "invalid_client_order_id",
            "key_daily_limit",
            "invalid_request",
        )
    ],
    ("400 insufficient_balance, charset parameter", 400, "application/json; charset=utf-8", {"code": "insufficient_balance", "message": "x"}),
    ("400 validation problem", 400, PROBLEM, {"title": "One or more validation errors occurred.", "status": 400, "errors": {"resourceValue": ["too small"]}}),
    ("401 problem", 401, PROBLEM, {"title": "Unauthorized"}),
    ("401 HTML", 401, "text/html", "<html>Unauthorized</html>"),
    ("403 forbidden", 403, JSON_TYPE, {"code": "forbidden", "message": "x"}),
    ("403 recipient_not_allowed", 403, JSON_TYPE, {"code": "recipient_not_allowed", "message": "x"}),
    ("409 idempotency_conflict", 409, JSON_TYPE, {"code": "idempotency_conflict", "message": "x"}),
    ("409 price_changed", 409, JSON_TYPE, {"code": "price_changed", "message": "x"}),
    ("429 rate_limited", 429, JSON_TYPE, {"code": "rate_limited", "message": "x"}),
    ("503 system_inactive", 503, JSON_TYPE, {"code": "system_inactive", "message": "x"}),
    ("503 check_unavailable", 503, JSON_TYPE, {"code": "check_unavailable", "message": "x"}),
]

# Answers the contract does not describe for this status: the outcome stays unknown. Each one was a refusal before.
UNKNOWN: List[Case] = [
    ("403 HTML from a gateway", 403, "text/html", "<html>Forbidden</html>"),
    ("409 rate_limited", 409, JSON_TYPE, {"code": "rate_limited", "message": "x"}),
    ("400 application/json with errors", 400, JSON_TYPE, {"errors": {"upstream": "unavailable"}}),
    ("400 application/json with validation-shaped errors", 400, JSON_TYPE, {"errors": {"resourceValue": ["too small"]}}),
    ("400 problem with errors that are not string arrays", 400, PROBLEM, {"errors": {"upstream": "unavailable"}}),
    ("400 problem with empty errors", 400, PROBLEM, {"errors": {}}),
    ("400 problem with a code", 400, PROBLEM, {"code": "insufficient_balance", "message": "x"}),
    ("400 forbidden (a 403 code)", 400, JSON_TYPE, {"code": "forbidden", "message": "x"}),
    ("403 insufficient_balance (a 400 code)", 403, JSON_TYPE, {"code": "insufficient_balance", "message": "x"}),
    ("403 JSON without a code", 403, JSON_TYPE, {"message": "x"}),
    ("403 forbidden as text/plain", 403, "text/plain", json.dumps({"code": "forbidden", "message": "x"})),
    ("429 price_changed (a 409 code)", 429, JSON_TYPE, {"code": "price_changed", "message": "x"}),
]


def contract_table(spec: Dict[str, Any], operation_id: str) -> Dict[int, Union[str, List[str]]]:
    """The refusal table openapi.json describes for one purchase method."""
    description = spec["components"]["schemas"]["BusinessError"]["properties"]["code"]["description"]
    codes: List[str] = re.findall(r"\b[a-z][a-z_]*\b", description.split(". ")[0])

    def named(text: str) -> List[str]:
        return [code for code in codes if re.search(rf"\b{code}\b", text)]

    elsewhere: Set[str] = set()
    operation: Optional[Dict[str, Any]] = None
    for operations in spec["paths"].values():
        for candidate in operations.values():
            if not isinstance(candidate, dict) or "responses" not in candidate:
                continue
            if candidate.get("operationId") == operation_id:
                operation = candidate
            for status, response in candidate["responses"].items():
                if status != "400":
                    elsewhere.update(named(response.get("description", "")))
    assert operation is not None
    table: Dict[int, Union[str, List[str]]] = {}
    for status, response in operation["responses"].items():
        if status == "200":
            continue
        types = sorted(response["content"])
        if status == "401":
            table[401] = "status"
        elif status == "400":
            assert types == [JSON_TYPE, PROBLEM], types
            table[400] = sorted(code for code in codes if code not in elsewhere)
        else:
            assert types == [JSON_TYPE], types
            table[int(status)] = sorted(named(response["description"]))
    return table


class Review3Test(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeServer()
        self.client = T.Trengy(TEST_KEY, base_url=self.fake.url, timeout=2, max_retries=0)

    def tearDown(self) -> None:
        self.fake.close()

    def purchases(self) -> Dict[str, Tuple[str, Callable[[str], object]]]:
        return {
            "create_order": (ORDER, lambda cid: self.client.create_order(receive_address=ADDRESS, resource_value=65000, client_order_id=cid)),
            "create_orders": (BATCH, lambda cid: self.client.create_orders(client_order_id=cid, items=[{"receiveAddress": ADDRESS, "transfers": 1}])),
        }

    def raised(self, call: Callable[[], object]) -> BaseException:
        try:
            call()
        except Exception as error:  # noqa: BLE001
            return error
        self.fail("nothing raised")

    def answer(self, path: str, status: int, content_type: str, body: Union[str, Dict[str, Any]]) -> None:
        key = "text" if isinstance(body, str) else "json"
        self.fake.state.plan.append({"method": "POST", "path": path, "status": status, key: body, "headers": {"Content-Type": content_type}})

    def assert_refusal(self, error: BaseException, status: int) -> None:
        self.assertNotIsInstance(error, T.PurchaseOutcomeUnknownError, str(error))
        self.assertIsInstance(error, T.ApiError, f"{type(error).__name__}: {error}")
        assert isinstance(error, T.ApiError)
        self.assertEqual(error.status, status)

    def test_documented_refusals(self) -> None:
        for method, (path, call) in self.purchases().items():
            for name, status, content_type, body in REFUSED:
                with self.subTest(method=method, case=name):
                    self.answer(path, status, content_type, body)
                    self.assert_refusal(self.raised(lambda: call("c3-r")), status)

    def test_undocumented_answers_are_unknown(self) -> None:
        for method, (path, call) in self.purchases().items():
            for name, status, content_type, body in UNKNOWN:
                with self.subTest(method=method, case=name):
                    self.answer(path, status, content_type, body)
                    error = self.raised(lambda: call("c3-u"))
                    self.assertIsInstance(error, T.PurchaseOutcomeUnknownError, f"{type(error).__name__}: {error}")

    def test_cut_401_is_a_refusal(self) -> None:
        for method, (path, call) in self.purchases().items():
            with self.subTest(method=method):
                self.fake.state.plan.append(
                    {"method": "POST", "path": path, "status": 401, "json": {"title": "Unauthorized", "detail": "x" * 200}, "partial_body": True}
                )
                self.assert_refusal(self.raised(lambda: call("c3-c")), 401)

    def test_cut_403_is_unknown(self) -> None:
        for method, (path, call) in self.purchases().items():
            with self.subTest(method=method):
                self.fake.state.plan.append(
                    {"method": "POST", "path": path, "status": 403, "json": {"code": "forbidden", "message": "x" * 200}, "partial_body": True}
                )
                error = self.raised(lambda: call("c3-c"))
                self.assertIsInstance(error, T.PurchaseOutcomeUnknownError, f"{type(error).__name__}: {error}")

    def test_table_matches_openapi(self) -> None:
        spec = json.loads((Path(__file__).parent / "fixtures" / "openapi.json").read_text(encoding="utf-8"))
        table: Dict[int, Union[str, Tuple[str, ...]]] = getattr(_client, "_PURCHASE_REFUSALS")
        mine = {status: value if isinstance(value, str) else sorted(value) for status, value in table.items()}
        self.assertEqual(contract_table(spec, "createOrder"), mine)
        self.assertEqual(contract_table(spec, "createOrders"), mine)
        self.assertEqual(sorted(mine), [400, 401, 403, 409, 429, 503])
        errors = spec["components"]["schemas"]["ValidationProblem"]["properties"]["errors"]
        self.assertEqual(errors["additionalProperties"], {"type": "array", "items": {"type": "string"}})

    def test_wait_for_order_refuses_a_client_order_id_with_the_key(self) -> None:
        error = self.raised(lambda: self.client.wait_for_order(1000, timeout=1, poll_interval=0, client_order_id=f"id-{TEST_KEY}"))
        self.assertIsInstance(error, ValueError)
        self.assertNotIn(TEST_KEY, str(error))
        self.assertEqual(len(self.fake.state.requests), 0)
