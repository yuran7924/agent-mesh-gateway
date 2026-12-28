#!/usr/bin/env python3
"""Minimal producer-side client for agent-mesh-gateway (stdlib only).

Send a request to a gateway Worker, then read the reply.

  python3 enqueue_client.py send "오늘 날짜와 요일을 한 줄로 알려줘"
  python3 enqueue_client.py send "오늘 날짜와 요일을 한 줄로 알려줘" --wait --timeout 120
  python3 enqueue_client.py result <task_id>

Environment
-----------
  GATEWAY_BASE_URL    Worker origin, e.g. https://agent-a-gateway.your-subdomain.workers.dev
                      (WORKER_URL is accepted as a fallback)
  INTERNAL_API_KEY    producer key used for POST /api/enqueue and GET /api/result
  GATEWAY_USER_AGENT  custom User-Agent (required to avoid Cloudflare 1010)
                      (default: agent-mesh-enqueue-client/1.0)

All requests send a custom User-Agent header: Cloudflare blocks default
client signatures such as "Python-urllib/3.x" with "403 error code: 1010".

Exit codes
----------
  0  request accepted / task completed
  1  request error (bad config, 401, network, ...)
  2  --wait timed out or the task ended as "failed"
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

DEFAULT_USER_AGENT = "agent-mesh-enqueue-client/1.0"
MAX_RESPONSE_BYTES = 262144

UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I
)
KEY_RE = re.compile(r"^[A-Za-z0-9._~-]{16,256}$")
UA_RE = re.compile(r"^[\x20-\x7e]{1,200}$")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so the Authorization header never leaves the origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise OSError("redirect_blocked")


def validate_base_url(raw: str | None) -> str:
    base = (raw or "").strip().rstrip("/")
    if not base:
        raise ValueError("missing_base_url")
    u = urllib.parse.urlsplit(base)
    if (
        u.scheme != "https"
        or not u.hostname
        or u.username
        or u.password
        or u.path
        or u.query
        or u.fragment
        or u.port not in (None, 443)
        or not re.fullmatch(r"[A-Za-z0-9.-]+", u.hostname)
    ):
        raise ValueError("invalid_https_gateway_url")
    return base


def get_internal_key() -> str:
    key = (os.environ.get("INTERNAL_API_KEY") or "").strip()
    if not KEY_RE.fullmatch(key):
        raise ValueError("missing_or_invalid_internal_api_key")
    return key


def get_user_agent() -> str:
    ua = (os.environ.get("GATEWAY_USER_AGENT") or "").strip() or DEFAULT_USER_AGENT
    if not UA_RE.fullmatch(ua):
        raise ValueError("invalid_user_agent")
    return ua


def clean_uuid(value: object) -> str:
    if not isinstance(value, str) or not UUID_RE.fullmatch(value):
        raise ValueError("invalid_uuid")
    return value.lower()


def http_call(base_url: str, path: str, payload: dict | None = None, timeout: int = 20):
    """One HTTPS request (Bearer INTERNAL_API_KEY). Returns (status_code, json_body)."""
    data = (
        None
        if payload is None
        else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    )
    headers = {
        "Accept": "application/json",
        "User-Agent": get_user_agent(),
        "Authorization": "Bearer " + get_internal_key(),
    }
    if data is not None:
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(
        base_url + path,
        data=data,
        headers=headers,
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as res:
            code, raw = res.status, res.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read(MAX_RESPONSE_BYTES + 1)

    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("oversized_response")

    text = raw.decode("utf-8", errors="replace")
    try:
        body = json.loads(text)
    except json.JSONDecodeError:
        body = {"ok": False, "error": "non_json_response", "http_status": code}
    if not isinstance(body, dict):
        body = {"ok": False, "error": "invalid_json_response", "http_status": code}
    return code, body


def cmd_send(base_url: str, text: str, request_id: str | None = None) -> tuple[int, dict]:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty_request_text")
    req_id = clean_uuid(request_id) if request_id else str(uuid.uuid4())
    code, body = http_call(
        base_url,
        "/api/enqueue",
        payload={"request_text": text, "request_id": req_id},
    )
    out = {"http_status": code, **body}
    return code, out


def cmd_result(base_url: str, task_id: str) -> tuple[int, dict]:
    tid = clean_uuid(task_id)
    code, body = http_call(base_url, f"/api/result?task_id={tid}")
    return code, {"http_status": code, **body}


def wait_for_result(base_url: str, task_id: str, timeout_s: int = 120, interval: float = 3.0):
    """Poll GET /api/result until the task is completed/failed or the deadline passes."""
    deadline = time.monotonic() + max(1, timeout_s)
    last = {"http_status": 0, "task": None, "timed_out": True}
    while True:
        code, body = cmd_result(base_url, task_id)
        last = {"http_status": code, **body, "timed_out": False}
        task = body.get("task")
        if isinstance(task, dict) and task.get("status") in ("completed", "failed"):
            return task.get("status"), last
        if time.monotonic() >= deadline:
            last["timed_out"] = True
            return "timeout", last
        time.sleep(max(0.2, min(interval, deadline - time.monotonic())))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="agent-mesh-gateway producer client (enqueue / result)"
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("GATEWAY_BASE_URL") or os.environ.get("WORKER_URL", ""),
        help="Gateway Worker origin (default: $GATEWAY_BASE_URL or $WORKER_URL)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_send = sub.add_parser("send", help="POST /api/enqueue")
    p_send.add_argument("text", help="request_text to enqueue")
    p_send.add_argument("--request-id", default=None, help="UUID (default: generated)")
    p_send.add_argument("--wait", action="store_true", help="poll /api/result until done")
    p_send.add_argument("--timeout", type=int, default=120, help="seconds for --wait")
    p_send.add_argument("--interval", type=float, default=3.0, help="poll interval seconds")

    p_res = sub.add_parser("result", help="GET /api/result?task_id=...")
    p_res.add_argument("task_id")

    args = parser.parse_args(argv)

    try:
        base_url = validate_base_url(args.base_url)

        if args.command == "result":
            code, out = cmd_result(base_url, args.task_id)
            print(json.dumps(out, ensure_ascii=False))
            return 0 if code == 200 and out.get("ok") is True else 1

        code, out = cmd_send(base_url, args.text, args.request_id)
        if not (code == 200 and out.get("ok") is True):
            print(json.dumps(out, ensure_ascii=False))
            return 1

        task_id = out.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            print(json.dumps(out, ensure_ascii=False))
            return 1

        if not args.wait:
            print(json.dumps(out, ensure_ascii=False))
            return 0

        status, last = wait_for_result(base_url, task_id, args.timeout, args.interval)
        print(
            json.dumps(
                {
                    "ok": status == "completed",
                    "task_id": task_id,
                    "status": status,
                    "task": last.get("task"),
                    "timed_out": bool(last.get("timed_out")),
                },
                ensure_ascii=False,
            )
        )
        return 0 if status == "completed" else 2
    except ValueError as exc:
        print(json.dumps({"ok": False, "reason": "invalid_input", "detail": str(exc)}, ensure_ascii=False))
        return 1
    except Exception:
        print(
            json.dumps(
                {"ok": False, "reason": "transport_or_local_failure; check /api/result before retry"},
                ensure_ascii=False,
            )
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
