#!/usr/bin/env python3
"""agent-mesh-gateway consumer-side CLI client (Python standard library only).

Commands
--------
  health    GET  /health                       (no auth)
  signal    GET  /signal                       (no auth)
  claim     POST /api/claim                    (GATEWAY_API_KEY) -> claims exactly one task
  complete  POST /api/complete                 (GATEWAY_API_KEY) -> JSON payload on stdin
  fail      POST /api/fail                     (GATEWAY_API_KEY) -> JSON payload on stdin
  status    GET  /api/status?task_id=<uuid>    (GATEWAY_API_KEY)

Environment
-----------
  GATEWAY_BASE_URL    https origin of the gateway, e.g.
                      https://agent-a-gateway.your-subdomain.workers.dev
  GATEWAY_API_KEY     consumer key used for claim / complete / fail / status
  GATEWAY_STATE_DIR   local directory for the SQLite state file
                      (default: ~/.local/state/agent-mesh-gateway)
  GATEWAY_USER_AGENT  custom User-Agent sent with every request
                      (default: agent-mesh-client/1.0)

Safety model
------------
  * The one-time claim_token is kept ONLY in the local SQLite file and is
    removed from the JSON this tool prints.
  * complete/fail records the attempt locally BEFORE making the network call,
    so an ambiguous outcome is never blindly retried.
  * An expired lease or a task whose outcome is unknown is never re-claimed
    or re-sent automatically. Use `status` to check the server instead.
  * HTTPS only, redirects blocked, bounded response size.

Exit code is 0 when the returned JSON has "ok": true, otherwise 1.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_USER_AGENT = "agent-mesh-client/1.0"
STATE_DB_NAME = "gateway_state.sqlite3"
MAX_RESULT_UTF16 = 3500
MAX_RESPONSE_BYTES = 262144

UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I
)
KEY_RE = re.compile(r"^[A-Za-z0-9._~-]{16,256}$")
UA_RE = re.compile(r"^[\x20-\x7e]{1,200}$")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Block HTTP redirects so the request never leaves the configured origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise OSError("redirect_blocked")


def clean_uuid(value: object) -> str:
    if not isinstance(value, str) or not UUID_RE.fullmatch(value):
        raise ValueError("invalid_uuid")
    return value.lower()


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


def get_user_agent() -> str:
    ua = (os.environ.get("GATEWAY_USER_AGENT") or "").strip() or DEFAULT_USER_AGENT
    if not UA_RE.fullmatch(ua):
        raise ValueError("invalid_user_agent")
    return ua


def get_api_key() -> str:
    key = (os.environ.get("GATEWAY_API_KEY") or "").strip()
    if not KEY_RE.fullmatch(key):
        raise ValueError("missing_or_invalid_api_key")
    return key


def get_state_dir(state_dir: str | None = None) -> Path:
    raw = (state_dir or os.environ.get("GATEWAY_STATE_DIR") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".local" / "state" / "agent-mesh-gateway"


def open_db(state_dir: str | None = None) -> sqlite3.Connection:
    """Open (creating if needed) the local state database."""
    p = get_state_dir(state_dir) / STATE_DB_NAME
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(str(p), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tasks (
            task_id TEXT PRIMARY KEY,
            claim_token TEXT,
            lease_until INTEGER,
            phase TEXT NOT NULL CHECK(phase IN ('claimed','finish_attempted','terminal')),
            delivery_state TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );
        """
    )
    try:
        os.chmod(str(p), 0o600)
    except OSError:
        pass
    return conn


def http_call(
    base_url: str,
    path: str,
    payload: Any = None,
    public: bool = False,
    timeout: int = 35,
) -> tuple[int, dict]:
    """Make one HTTPS request to the gateway and return (status_code, json_body)."""
    data = (
        None
        if payload is None
        else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    )
    headers = {
        "Accept": "application/json",
        # Required: Cloudflare blocks default client signatures (e.g.
        # Python-urllib) with "403 error code: 1010" unless a custom UA is sent.
        "User-Agent": get_user_agent(),
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    if not public:
        headers["Authorization"] = "Bearer " + get_api_key()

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
        # e.g. a Cloudflare WAF block page: keep it as a structured error.
        body = {"ok": False, "error": "non_json_response", "http_status": code}
    if not isinstance(body, dict):
        body = {"ok": False, "error": "invalid_json_response", "http_status": code}
    return code, body


def utf16_len(text: str) -> int:
    """Length in UTF-16 code units (emoji and some characters count as 2)."""
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def cmd_claim(base_url: str, state_dir: str | None = None) -> dict:
    """Claim exactly one pending task. The claim_token stays in local state."""
    code, body = http_call(base_url, "/api/claim", payload={})
    if code == 409:
        return {"ok": False, "http_status": 409, "reason": "no_pending_task"}
    if code != 200 or body.get("ok") is not True:
        return {"ok": False, "http_status": code, "reason": "claim_unavailable"}

    task = body.get("task")
    if not isinstance(task, dict):
        raise ValueError("invalid_claim_response")

    task_id = clean_uuid(task.get("id"))
    claim_token = clean_uuid(task.pop("claim_token", None))
    lease_until = task.get("lease_until")
    if not isinstance(lease_until, int) or isinstance(lease_until, bool):
        raise ValueError("invalid_lease_until")

    ts = int(time.time())
    conn = open_db(state_dir)
    try:
        conn.execute("BEGIN IMMEDIATE;")
        existing = conn.execute(
            "SELECT task_id, phase FROM tasks WHERE task_id=?", (task_id,)
        ).fetchone()
        if existing is not None:
            conn.execute("ROLLBACK;")
            return {
                "ok": False,
                "reason": "duplicate_local_claim",
                "task_id": task_id,
                "phase": existing["phase"],
            }
        conn.execute(
            "INSERT INTO tasks(task_id, claim_token, lease_until, phase, delivery_state, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (task_id, claim_token, lease_until, "claimed", None, ts, ts),
        )
        conn.execute("COMMIT;")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()

    # Return the task WITHOUT claim_token (it must never reach a model or log).
    return {"ok": True, "task": task}


def cmd_finish(
    base_url: str, state_dir: str | None, command: str, payload: dict
) -> dict:
    """Send complete/fail for a previously claimed task (never blindly retried)."""
    if command not in ("complete", "fail"):
        raise ValueError("invalid_command")
    task_id = clean_uuid(payload.get("task_id"))
    field = "result" if command == "complete" else "error"
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip() or utf16_len(value) > MAX_RESULT_UTF16:
        raise ValueError(f"invalid_{field}_length")

    ts = int(time.time())
    conn = open_db(state_dir)
    try:
        try:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT claim_token, phase, lease_until FROM tasks WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if row is None:
                conn.execute("ROLLBACK;")
                return {"ok": False, "reason": "not_claimed", "task_id": task_id}
            if row["phase"] == "finish_attempted":
                conn.execute("ROLLBACK;")
                return {
                    "ok": False,
                    "reason": "already_attempted_use_status",
                    "task_id": task_id,
                }
            if row["phase"] != "claimed" or not row["claim_token"]:
                conn.execute("ROLLBACK;")
                return {"ok": False, "reason": "already_terminal", "task_id": task_id}
            token = row["claim_token"]
            # Persist the attempt BEFORE the network call so that an ambiguous
            # outcome can never be replayed by a later run.
            conn.execute(
                "UPDATE tasks SET phase='finish_attempted', updated_at=? "
                "WHERE task_id=? AND phase='claimed'",
                (ts, task_id),
            )
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise

        expected = "completed" if command == "complete" else "failed"
        try:
            code, body = http_call(
                base_url,
                f"/api/{command}",
                payload={"task_id": task_id, "claim_token": token, field: value},
            )
        except Exception:
            return {
                "ok": False,
                "reason": "uncertain_transport; use status",
                "task_id": task_id,
            }

        ts2 = int(time.time())
        if code == 200 and body.get("ok") is True and body.get("status") == expected:
            delivery_state = body.get("delivery_state")
            telegram_sent = body.get("telegram_sent") is True
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                "UPDATE tasks SET claim_token=NULL, phase='terminal', delivery_state=?, updated_at=? "
                "WHERE task_id=?",
                (delivery_state, ts2, task_id),
            )
            conn.execute("COMMIT;")
            res: dict[str, Any] = {
                "status": expected,
                "telegram_sent": telegram_sent,
                "delivery_state": delivery_state,
            }
            if command == "complete":
                delivered = telegram_sent or delivery_state == "none"
                res["ok"] = delivered
                if not delivered:
                    res["reason"] = "delivery_uncertain_use_status"
            else:
                res["ok"] = True
            return res

        return {
            "ok": False,
            "http_status": code,
            "reason": "uncertain_response; use status",
            "task_id": task_id,
        }
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="agent-mesh-gateway consumer client (stdlib only)"
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("GATEWAY_BASE_URL", ""),
        help="Gateway Worker origin (default: $GATEWAY_BASE_URL)",
    )
    parser.add_argument(
        "--state-dir",
        default=os.environ.get("GATEWAY_STATE_DIR", ""),
        help="Local state directory (default: $GATEWAY_STATE_DIR or ~/.local/state/agent-mesh-gateway)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("health")
    sub.add_parser("signal")
    sub.add_parser("claim")
    sub.add_parser("complete")
    sub.add_parser("fail")
    p_status = sub.add_parser("status")
    p_status.add_argument("task_id")
    args = parser.parse_args(argv)

    try:
        base_url = validate_base_url(args.base_url)
        state_dir = args.state_dir or None
        if args.command == "health":
            code, body = http_call(base_url, "/health", public=True)
            res: dict[str, Any] = {"http_status": code, **body}
        elif args.command == "signal":
            code, body = http_call(base_url, "/signal", public=True)
            res = {
                "ok": code == 200 and isinstance(body.get("pending"), bool),
                "http_status": code,
                **body,
            }
        elif args.command == "claim":
            res = cmd_claim(base_url, state_dir)
        elif args.command == "status":
            tid = clean_uuid(args.task_id)
            code, body = http_call(base_url, f"/api/status?task_id={tid}")
            res = {"http_status": code, **body}
        else:
            payload = json.load(sys.stdin)
            if not isinstance(payload, dict):
                raise ValueError("invalid_stdin_json")
            res = cmd_finish(base_url, state_dir, args.command, payload)
    except ValueError as exc:
        res = {"ok": False, "reason": "invalid_input", "detail": str(exc)}
    except Exception:
        res = {
            "ok": False,
            "reason": "local_or_transport_failure; check status before retry",
        }

    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") is True else 1


if __name__ == "__main__":
    sys.exit(main())
