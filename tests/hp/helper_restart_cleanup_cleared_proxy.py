#!/usr/bin/env python3
"""Transparent cleanup proxy with richer real subscription/read evidence.

This reuses the target-only pane.close hold in helper_restart_cleanup_proxy.py.
All requests and responses are still forwarded unchanged.  The subclass only
records response success/type and the peer/response identity of the real
events.subscribe acknowledgment so the retry readiness evidence can be
validated independently of product JSON.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from tests.hp.helper_restart_cleanup_proxy import Proxy as BaseProxy  # noqa: E402


class Proxy(BaseProxy):
    def record_response(self, conn: int, line: bytes) -> None:
        payload = self.parse_line(line)
        if not isinstance(payload, dict):
            return
        with self.lock:
            request = self.requests.get(conn)
            peer = next((item for item in reversed(self.peers)
                         if item.get("conn") == conn), None)
            result = payload.get("result")
            entry = {
                "conn": conn, "id": payload.get("id"), "peer": peer,
                "request_method": request.get("method") if request else None,
                "time_ns": time.time_ns(),
                "response_sha256": hashlib.sha256(line).hexdigest(),
                "response_bytes": len(line),
                "success": "result" in payload and "error" not in payload,
            }
            if isinstance(result, dict) and "type" in result:
                entry["result_type"] = result["type"]
            if "error" in payload:
                entry["error"] = payload["error"]
            self.responses.append(entry)
            del self.responses[:-512]
            if (request and request.get("method") == "events.subscribe"
                    and isinstance(result, dict)
                    and result.get("type") == "subscription_started"):
                self.state["subscription_acknowledged"] = {
                    "peer": peer, "conn": conn, "request": request,
                    "response": payload, "time_ns": time.time_ns(),
                    "response_sha256": entry["response_sha256"],
                    "response_bytes": entry["response_bytes"],
                }
            self.trace("response", **entry)
            self.publish()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--real-socket", required=True)
    parser.add_argument("--proxy-socket", required=True)
    parser.add_argument("--capture", type=Path, required=True)
    args = parser.parse_args()
    if not args.capture.is_absolute():
        parser.error("capture must be absolute")
    return Proxy(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
