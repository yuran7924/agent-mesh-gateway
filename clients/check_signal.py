#!/usr/bin/env python3
"""Credential-free /signal probe for agent-mesh-gateway.

Prints "PENDING" and exits 0 ONLY when GET /signal returns HTTP 200 and
JSON {"pending": true}. Every other case (pending=false, HTTP error,
timeout, malformed JSON, missing config) exits 1 with no output.

Typical use: a scheduler runs this on an interval and wakes the agent only
when the exit code is 0 (a "conditional wake-up").

Environment:
  WORKER_URL           base URL of the gateway Worker
                       (e.g. https://agent-a-gateway.your-subdomain.workers.dev)
  GATEWAY_USER_AGENT   custom User-Agent (default: agent-mesh-signal-check/1.0)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_USER_AGENT = "agent-mesh-signal-check/1.0"
UA_RE = re.compile(r"^[\x20-\x7e]{1,200}$")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so the request never leaves the configured origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise OSError("redirect_blocked")


def validate_base_url(raw: str | None) -> str:
    base = (raw or "").strip().rstrip("/")
    if not base:
        raise ValueError("missing_worker_url")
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
        raise ValueError("invalid_base_url")
    return base


def get_user_agent() -> str:
    ua = (os.environ.get("GATEWAY_USER_AGENT") or "").strip() or DEFAULT_USER_AGENT
    return ua if UA_RE.fullmatch(ua) else DEFAULT_USER_AGENT


def has_pending_task(base_url: str, timeout: int = 8, user_agent: str | None = None) -> bool:
    req = urllib.request.Request(
        f"{base_url}/signal",
        method="GET",
        headers={
            "Accept": "application/json",
            # A custom User-Agent is REQUIRED: Cloudflare blocks default
            # client signatures (e.g. Python-urllib) with 403 error code 1010.
            "User-Agent": user_agent or get_user_agent(),
        },
    )
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as res:
        if res.status != 200:
            return False
        raw = res.read(4096)
    data = json.loads(raw.decode("utf-8"))
    return isinstance(data, dict) and data.get("pending") is True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Check agent-mesh-gateway /signal (credential-free)"
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("WORKER_URL", ""),
        help="Worker base URL (default: $WORKER_URL)",
    )
    parser.add_argument("--timeout", type=int, default=8)
    args = parser.parse_args(argv)

    try:
        base = validate_base_url(args.url)
        pending = has_pending_task(base, timeout=max(1, min(args.timeout, 15)))
    except Exception:
        # Quiet on any network/HTTP/JSON/config error: no spurious wake-ups.
        return 1

    if pending:
        print("PENDING")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
