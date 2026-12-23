"""Checks that methods, fields, statuses and error codes of this library match openapi.json.

Uses the copy in tests/fixtures; set TRENGY_LIVE_SPEC=1 to check against https://trengy.io/api/v1/openapi.json.
"""

from __future__ import annotations

import json
import os
import re
import unittest
import urllib.request
from pathlib import Path
from typing import Any, Dict, Set

import trengy
from trengy import _types

HERE = Path(__file__).parent
EXCLUDED = {"POST /account/recharge-address/regenerate"}


def load_spec() -> Dict[str, Any]:
    if os.environ.get("TRENGY_LIVE_SPEC") == "1":
        with urllib.request.urlopen("https://trengy.io/api/v1/openapi.json", timeout=20) as response:
            return json.loads(response.read())  # type: ignore[no-any-return]
    return json.loads((HERE / "fixtures" / "openapi.json").read_text(encoding="utf-8"))  # type: ignore[no-any-return]


SPEC = load_spec()
SCHEMAS = SPEC["components"]["schemas"]


class OpenApiTest(unittest.TestCase):
    def test_methods(self) -> None:
        current: Set[str] = set()
        for path, operations in SPEC["paths"].items():
            for method, op in operations.items():
                if method in ("get", "post", "put", "patch", "delete") and not op.get("deprecated"):
                    current.add(f"{method.upper()} {path}")
        source = (Path(trengy.__file__).parent / "_client.py").read_text(encoding="utf-8")
        used = set()
        for method, path in re.findall(r'self\._request\(\s*"(GET|POST)",\s*f?"([^"]+)"', source):
            path = path.replace("{deposit_hash.lower()}", "{depositHash}").replace("{order_id}", "{id}")
            used.add(f"{method} {path}")
        self.assertEqual(sorted(used), sorted(current - EXCLUDED))
        for op in ("POST /energy/order/{depositHash}/claim", "GET /prices", "POST /account/recharge-address/regenerate"):
            self.assertNotIn(op, used)

    def test_response_types(self) -> None:
        mapping = {
            "EnergyInfo": SCHEMAS["EnergyInfo"],
            "DepositOrder": SCHEMAS["DepositOrder"],
            "CreateOrderResponse": SCHEMAS["CreateOrderResponse"],
            "ApiOrder": SCHEMAS["ApiOrder"],
            "RechargeAddress": SCHEMAS["RechargeAddress"],
            "AccountInfo": SCHEMAS["AccountInfo"],
            "AccountBalance": SCHEMAS["AccountBalance"],
            "OrdersResponse": SCHEMAS["OrdersResponse"],
            "OrdersPage": SCHEMAS["OrdersPage"],
            "QuoteResponse": SCHEMAS["QuoteResponse"],
            "QuoteItem": SCHEMAS["QuoteResponse"]["properties"]["items"]["items"],
        }
        for name, schema in mapping.items():
            with self.subTest(name):
                typed = getattr(_types, name)
                self.assertEqual(sorted(typed.__annotations__), sorted(schema["properties"]))
                self.assertEqual(sorted(typed.__required_keys__), sorted(schema.get("required", [])))

    def test_request_fields(self) -> None:
        item = SCHEMAS["BatchRequest"]["properties"]["items"]["items"]
        self.assertEqual(sorted(_types.BatchItem.__annotations__), sorted(item["properties"]))
        self.assertEqual(sorted(_types.BatchItem.__required_keys__), sorted(item["required"]))
        source = (Path(trengy.__file__).parent / "_client.py").read_text(encoding="utf-8")
        sent = set(re.findall(r'"(receiveAddress|resourceValue|rentDurationInHours|clientOrderId|expectedPrice|items)":', source))
        sent |= set(re.findall(r'body\["(\w+)"\]', source))
        self.assertTrue(sent <= set(SCHEMAS["CreateOrderRequest"]["properties"]) | set(SCHEMAS["BatchRequest"]["properties"]), sent)
        self.assertEqual(SCHEMAS["CreateOrderRequest"]["properties"]["clientOrderId"]["maxLength"], 64)
        self.assertEqual(SCHEMAS["BatchRequest"]["properties"]["items"]["maxItems"], 20)

    def test_error_codes(self) -> None:
        description = SCHEMAS["BusinessError"]["properties"]["code"]["description"]
        documented = set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b|\bforbidden\b", description))
        self.assertEqual(sorted(trengy.ERROR_CODES), sorted(documented))
        self.assertEqual(sorted(_types.BusinessError.__annotations__), sorted(SCHEMAS["BusinessError"]["properties"]))

    def test_statuses(self) -> None:
        description = SCHEMAS["ApiOrder"]["properties"]["status"]["description"]
        documented = set(re.findall(r"\b[A-Z][a-z]+(?:[A-Z][a-z]+)*\b", description))
        for status in ("Created", "Pending", *trengy.DEPOSIT_ORDER_FINAL_STATUSES):
            self.assertIn(status, documented)
        self.assertIn("Treat any other value as not final", description)

    def test_key_header(self) -> None:
        self.assertEqual(SPEC["components"]["securitySchemes"]["ApiKey"]["in"], "header")
        self.assertEqual(SPEC["components"]["securitySchemes"]["ApiKey"]["name"], "X-Api-Key")
        self.assertEqual(SPEC["servers"][0]["url"], "https://trengy.io/api/v1")


if __name__ == "__main__":
    unittest.main()
