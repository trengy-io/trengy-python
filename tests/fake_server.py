"""A fake Trengy API for tests. It keeps orders in memory and charges a balance, so tests can
count charges. ``plan`` forces answers or dropped connections:

- ``{method, path, status, json | text, headers}``: a forced answer (a header set to None is not sent);
- ``{method, path, drop: True}``: close the connection, nothing done;
- ``{method, path, drop_after_accept: True}``: do the work (charge), then close without an answer;
- ``{method, path, partial_body: True}``: do the work, send 200 headers and half a body, then close;
- ``delay``: seconds to wait before answering; ``slow_body``: seconds between the two halves of the body.
"""

from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

# A synthetic marker, not a real key format.
TEST_KEY = "TEST-KEY-not-a-real-key-0123456789"
ADDRESS = "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"


class FakeState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: List[Dict[str, Any]] = []
        self.plan: List[Dict[str, Any]] = []
        self.orders: Dict[int, Dict[str, Any]] = {}
        self.by_client_order_id: Dict[str, Dict[str, Any]] = {}
        self.charges = 0
        self.next_id = 1000
        self.price = 38
        self.balance_sun = 100_000_000
        self.status_sequence = ["Created", "Pending", "ResourcesDelegated"]
        self.leak_key_in_errors = False
        self.echo_key = False


Response = Tuple[int, Any, Dict[str, str]]


class FakeServer:
    def __init__(self) -> None:
        self.state = FakeState()
        state = self.state

        def api_order(order: Dict[str, Any]) -> Dict[str, Any]:
            status = order["sequence"][min(order["polls"], len(order["sequence"]) - 1)]
            return {
                "id": order["id"],
                "clientOrderId": order["clientOrderId"],
                "status": status,
                "receiveAddress": order["receiveAddress"],
                "resourceValue": order["resourceValue"],
                "rentDurationInHours": 1,
                "chargedInSun": order["chargedInSun"],
                "delegationHash": "d" * 64 if status == "ResourcesDelegated" else None,
                "created": "2026-12-23T10:00:00.000Z",
                "updated": "2026-12-23T10:00:05.000Z",
                "someFutureField": "ignored by clients",
            }

        def create_one(address: str, value: int, client_order_id: Optional[str]) -> Dict[str, Any]:
            charged = value * state.price
            state.balance_sun -= charged
            state.charges += 1
            order: Dict[str, Any] = {
                "id": state.next_id,
                "clientOrderId": client_order_id,
                "receiveAddress": address,
                "resourceValue": value,
                "chargedInSun": charged,
                "polls": 0,
                "sequence": list(state.status_sequence),
            }
            state.next_id += 1
            state.orders[order["id"]] = order
            return order

        problem = {"Content-Type": "application/problem+json"}

        def route(method: str, raw_path: str, headers: Dict[str, str], body: str) -> Response:
            url = urlsplit(raw_path)
            path = re.sub(r"^/api/v1", "", url.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            open_method = path == "/energy/info" or (
                method == "GET" and re.match(r"^/energy/order/[^/]+$", path) is not None
            )
            if not open_method and headers.get("x-api-key") != TEST_KEY:
                return 401, {"title": "Unauthorized", "status": 401}, problem
            if method == "GET" and path == "/energy/info":
                info: Dict[str, Any] = {
                    "isSystemActive": True, "maximumEnergyAvailable": 5000000, "energyUnitPriceInSun": state.price,
                    "minEnergyOrderAmount": 32000, "depositAddress": ADDRESS, "serverTime": "2026-12-23T10:00:00.000Z",
                    "brandNewField": {"nested": True},
                }
                if query.get("extended") == "1":
                    info["packages"] = [{"transfers": 1, "energy": 65526, "amountSun": "2490000", "amountTrx": "2.49"}]
                return 200, info, {}
            m = re.match(r"^/energy/order/api/(\d+)$", path)
            if method == "GET" and m:
                order = state.orders.get(int(m.group(1)))
                if order is None:
                    return 404, {"title": "Not Found", "status": 404}, problem
                answer = api_order(order)
                order["polls"] += 1
                return 200, answer, {}
            m = re.match(r"^/energy/order/([^/]+)$", path)
            if method == "GET" and m:
                if not re.match(r"^[0-9a-fA-F]{64}$", m.group(1)):
                    return 400, "Invalid deposit hash", {}
                return 200, {
                    "depositHash": m.group(1), "delegationHash": None, "refundHash": None, "status": "Pending",
                    "created": "2026-12-23T10:00:00.000Z", "executed": "2026-12-23T10:00:00.000Z",
                    "targetAddress": ADDRESS, "depositAmount": 2.49, "energyAmount": 65526,
                }, {}
            if method == "POST" and path == "/energy/order":
                data = json.loads(body)
                canonical = json.dumps(data, sort_keys=True)
                existing = state.by_client_order_id.get(data.get("clientOrderId") or "")
                if existing:
                    if existing["canonical"] != canonical:
                        return 409, {"code": "idempotency_conflict", "message": "The same clientOrderId with another body"}, {}
                    order = state.orders[existing["id"]]
                    return 200, {"id": order["id"], "status": api_order(order)["status"], "chargedInSun": order["chargedInSun"],
                                 "priceInSun": state.price, "balance": state.balance_sun / 1e6}, {}
                if "expectedPrice" in data and data["expectedPrice"] != state.price:
                    return 409, {"code": "price_changed", "message": "The price changed", "energyUnitPriceInSun": state.price}, {}
                if data["resourceValue"] * state.price > state.balance_sun:
                    return 400, {"code": "insufficient_balance", "message": "Insufficient balance"}, {}
                order = create_one(data["receiveAddress"], data["resourceValue"], data.get("clientOrderId"))
                if data.get("clientOrderId"):
                    state.by_client_order_id[data["clientOrderId"]] = {"id": order["id"], "canonical": canonical}
                return 200, {"id": order["id"], "status": "Created", "chargedInSun": order["chargedInSun"],
                             "priceInSun": state.price, "balance": state.balance_sun / 1e6}, {}
            if method == "POST" and path == "/energy/orders":
                data = json.loads(body)
                canonical = json.dumps(data, sort_keys=True)
                key = "batch:" + data["clientOrderId"]
                existing = state.by_client_order_id.get(key)
                if existing:
                    if existing["canonical"] != canonical:
                        return 409, {"code": "idempotency_conflict", "message": "conflict"}, {}
                    return 200, {"orders": [api_order(state.orders[i]) for i in existing["ids"]], "chargedInSun": existing["charged"],
                                 "priceInSun": state.price, "balance": state.balance_sun / 1e6,
                                 "balanceSun": str(state.balance_sun), "replayed": True}, {}
                created = [create_one(i["receiveAddress"], i.get("resourceValue") or i["transfers"] * 65526, data["clientOrderId"])
                           for i in data["items"]]
                charged = sum(o["chargedInSun"] for o in created)
                state.by_client_order_id[key] = {"ids": [o["id"] for o in created], "canonical": canonical, "charged": charged}
                return 200, {"orders": [api_order(o) for o in created], "chargedInSun": charged, "priceInSun": state.price,
                             "balance": state.balance_sun / 1e6, "balanceSun": str(state.balance_sun), "replayed": False}, {}
            if method == "POST" and path == "/energy/quote":
                data = json.loads(body)
                items = []
                for i in data["items"]:
                    value = i.get("resourceValue") or i["transfers"] * 65526
                    items.append({"receiveAddress": i["receiveAddress"], "resourceValue": value,
                                  "transfers": i.get("transfers"), "chargedInSun": value * state.price})
                return 200, {"items": items, "chargedInSun": sum(i["chargedInSun"] for i in items), "priceInSun": state.price}, {}
            if method == "GET" and path == "/energy/orders":
                page = int(query.get("page", "1"))
                limit = int(query.get("limit", "50"))
                orders = [api_order(o) for o in reversed(list(state.orders.values()))]
                return 200, {"orders": orders[(page - 1) * limit: page * limit], "page": page, "limit": limit,
                             "hasMore": len(orders) > page * limit}, {}
            recharge = {"address": ADDRESS, "ready": True, "nextChangeAllowedAt": "9999-12-31T23:59:59Z"}
            if method == "GET" and path == "/account/info":
                return 200, {"balance": state.balance_sun / 1e6, "energyUnitPriceInSun": state.price, "rechargeAddress": recharge}, {}
            if method == "GET" and path == "/account/balance":
                return 200, {"balance": state.balance_sun / 1e6}, {}
            if method == "GET" and path == "/account/recharge-address":
                return 200, recharge, {}
            return 404, {"title": "Not Found", "status": 404}, problem

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode("utf-8") if length else ""
                headers = {k.lower(): v for k, v in self.headers.items()}
                with state.lock:
                    state.requests.append({"method": self.command, "url": self.path, "headers": headers, "body": body, "at": time.monotonic()})
                    path = re.sub(r"^/api/v1", "", urlsplit(self.path).path)
                    step = None
                    for index, p in enumerate(state.plan):
                        target = p["path"]
                        matches = target.match(path) if hasattr(target, "match") else target == path
                        if p["method"] == self.command and matches:
                            step = state.plan.pop(index)
                            break
                    if step and step.get("drop"):
                        self._drop()
                        return
                    if step and step.get("status"):
                        status, payload, extra = step["status"], step.get("json", step.get("text", "")), dict(step.get("headers", {}))
                    else:
                        status, payload, extra = route(self.command, self.path, headers, body)
                    if step and step.get("drop_after_accept"):
                        if step.get("delay"):
                            time.sleep(step["delay"])
                        self._drop()
                        return
                    key = headers.get("x-api-key")
                    if state.leak_key_in_errors and status >= 400 and isinstance(payload, dict):
                        payload = {**payload, "message": f"bad key {key}"}
                    if state.echo_key and status >= 400 and isinstance(payload, dict):
                        payload = {**payload, "code": f"code-{key}", "message": f"bad key {key}", "requestId": f"body-{key}", "field": [key]}
                        if extra.get("X-Request-Id", "") is not None:
                            extra["X-Request-Id"] = f"hdr-{key}"
                    request_number = len(state.requests)
                if step and step.get("delay"):
                    time.sleep(step["delay"])
                raw = payload.encode() if isinstance(payload, str) else json.dumps(payload).encode()
                self.send_response(status)
                content_type = "text/plain" if isinstance(payload, str) else "application/json"
                self.send_header("Content-Type", extra.pop("Content-Type", content_type))
                request_id = extra.pop("X-Request-Id", f"req-{request_number}")
                if request_id is not None:
                    self.send_header("X-Request-Id", request_id)
                for name, value in extra.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    if step and step.get("partial_body"):
                        self.wfile.write(raw[: len(raw) // 2])
                        self.wfile.flush()
                        time.sleep(0.02)
                        self._drop()
                        return
                    if step and step.get("slow_body"):
                        self.wfile.write(raw[: len(raw) // 2])
                        self.wfile.flush()
                        time.sleep(step["slow_body"])
                        self.wfile.write(raw[len(raw) // 2:])
                        return
                    self.wfile.write(raw)
                except OSError:
                    pass  # the client gave up: that is what some tests check

            def _drop(self) -> None:
                self.close_connection = True
                try:
                    import socket as _socket
                    self.connection.shutdown(_socket.SHUT_RDWR)
                except OSError:
                    pass

            do_GET = _handle
            do_POST = _handle

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/api/v1"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
