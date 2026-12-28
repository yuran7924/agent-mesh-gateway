#!/usr/bin/env python3
"""Mock unit tests for clients/gateway_helper.py — no real network calls.

Run from the repository root:
    python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "clients"))

import gateway_helper as gh  # noqa: E402

BASE = "https://agent-a-gateway.your-subdomain.workers.dev"
TASK_ID = "11111111-1111-4111-8111-111111111111"
OTHER_TASK_ID = "33333333-3333-4333-8333-333333333333"
CLAIM_TOKEN = "22222222-2222-4222-8222-222222222222"
LEASE_UNTIL = 4102444800  # 2100-01-01 UTC


def claim_reply(task_id: str = TASK_ID) -> tuple[int, dict]:
    return 200, {
        "ok": True,
        "task": {
            "id": task_id,
            "claim_token": CLAIM_TOKEN,
            "lease_until": LEASE_UNTIL,
            "request_text": "오늘 날짜를 한 줄로 알려줘",
            "source": "internal",
            "chat_id": None,
            "user_id": None,
            "chat_type": None,
            "parent_task_id": None,
        },
    }


def completed_reply(telegram_sent: bool, delivery_state: str | None) -> tuple[int, dict]:
    return 200, {
        "ok": True,
        "status": "completed",
        "telegram_sent": telegram_sent,
        "delivery_state": delivery_state,
    }


class GatewayHelperTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state_dir = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

        env = mock.patch.dict(
            os.environ,
            {
                "GATEWAY_API_KEY": "a" * 64,
                "GATEWAY_USER_AGENT": "unit-test-client/1.0",
            },
            clear=False,
        )
        env.start()
        self.addCleanup(env.stop)

        os.environ.pop("GATEWAY_STATE_DIR", None)

    # -- helpers -----------------------------------------------------------

    def _rows(self):
        db = Path(self.state_dir) / gh.STATE_DB_NAME
        conn = sqlite3.connect(str(db))
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute("SELECT * FROM tasks").fetchall()
        finally:
            conn.close()

    def _claim_one(self):
        with mock.patch.object(gh, "http_call", return_value=claim_reply()) as m:
            res = gh.cmd_claim(BASE, self.state_dir)
        self.assertTrue(res["ok"], res)
        return m

    # -- claim -------------------------------------------------------------

    def test_claim_stores_token_locally_and_hides_it_from_output(self):
        self._claim_one()
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["task_id"], TASK_ID)
        self.assertEqual(rows[0]["claim_token"], CLAIM_TOKEN)
        self.assertEqual(rows[0]["phase"], "claimed")

        # A fresh claim must not print the claim_token again.
        with mock.patch.object(gh, "http_call", return_value=claim_reply(OTHER_TASK_ID)):
            res = gh.cmd_claim(BASE, self.state_dir)
        self.assertTrue(res["ok"])
        self.assertNotIn("claim_token", res["task"])
        self.assertNotIn(CLAIM_TOKEN, json.dumps(res))

    def test_duplicate_local_claim_is_rejected(self):
        self._claim_one()
        with mock.patch.object(gh, "http_call", return_value=claim_reply()):
            res = gh.cmd_claim(BASE, self.state_dir)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "duplicate_local_claim")
        self.assertEqual(res["phase"], "claimed")

    def test_claim_409_means_no_pending_task(self):
        with mock.patch.object(gh, "http_call", return_value=(409, {"ok": False})):
            res = gh.cmd_claim(BASE, self.state_dir)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "no_pending_task")
        self.assertEqual(res["http_status"], 409)

    def test_claim_unauthorized_is_claim_unavailable(self):
        with mock.patch.object(
            gh, "http_call", return_value=(401, {"ok": False, "error": "unauthorized"})
        ):
            res = gh.cmd_claim(BASE, self.state_dir)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "claim_unavailable")
        self.assertEqual(res["http_status"], 401)

    # -- complete ----------------------------------------------------------

    def test_complete_success_when_delivery_state_is_none(self):
        self._claim_one()
        with mock.patch.object(gh, "http_call", return_value=completed_reply(False, "none")) as m:
            res = gh.cmd_finish(
                BASE, self.state_dir, "complete", {"task_id": TASK_ID, "result": "완료"}
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "completed")
        self.assertFalse(res["telegram_sent"])
        self.assertEqual(res["delivery_state"], "none")

        sent_path = m.call_args.args[1]
        sent_payload = m.call_args.kwargs["payload"]
        self.assertEqual(sent_path, "/api/complete")
        self.assertEqual(sent_payload["task_id"], TASK_ID)
        self.assertEqual(sent_payload["claim_token"], CLAIM_TOKEN)
        self.assertEqual(sent_payload["result"], "완료")

        row = self._rows()[0]
        self.assertEqual(row["phase"], "terminal")
        self.assertIsNone(row["claim_token"])
        self.assertEqual(row["delivery_state"], "none")

    def test_complete_success_when_telegram_sent(self):
        self._claim_one()
        with mock.patch.object(gh, "http_call", return_value=completed_reply(True, "sent")):
            res = gh.cmd_finish(
                BASE, self.state_dir, "complete", {"task_id": TASK_ID, "result": "완료"}
            )
        self.assertTrue(res["ok"])
        self.assertTrue(res["telegram_sent"])
        self.assertEqual(res["delivery_state"], "sent")

    def test_complete_without_confirmed_delivery_is_not_ok(self):
        self._claim_one()
        with mock.patch.object(gh, "http_call", return_value=completed_reply(False, "error")):
            res = gh.cmd_finish(
                BASE, self.state_dir, "complete", {"task_id": TASK_ID, "result": "완료"}
            )
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "delivery_uncertain_use_status")
        self.assertEqual(res["status"], "completed")

    def test_complete_uncertain_response_is_never_retried(self):
        self._claim_one()
        with mock.patch.object(gh, "http_call", return_value=(502, {"ok": False})) as m:
            first = gh.cmd_finish(
                BASE, self.state_dir, "complete", {"task_id": TASK_ID, "result": "완료"}
            )
            second = gh.cmd_finish(
                BASE, self.state_dir, "complete", {"task_id": TASK_ID, "result": "완료"}
            )
        self.assertFalse(first["ok"])
        self.assertIn("uncertain_response", first["reason"])
        self.assertFalse(second["ok"])
        self.assertEqual(second["reason"], "already_attempted_use_status")
        self.assertEqual(m.call_count, 1)

    def test_complete_uncertain_transport_is_never_retried(self):
        self._claim_one()
        with mock.patch.object(gh, "http_call", side_effect=OSError("timeout")) as m:
            first = gh.cmd_finish(
                BASE, self.state_dir, "complete", {"task_id": TASK_ID, "result": "완료"}
            )
            second = gh.cmd_finish(
                BASE, self.state_dir, "complete", {"task_id": TASK_ID, "result": "완료"}
            )
        self.assertFalse(first["ok"])
        self.assertIn("uncertain_transport", first["reason"])
        self.assertEqual(second["reason"], "already_attempted_use_status")
        self.assertEqual(m.call_count, 1)

    def test_complete_requires_a_local_claim(self):
        res = gh.cmd_finish(
            BASE, self.state_dir, "complete", {"task_id": TASK_ID, "result": "완료"}
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "not_claimed")

    def test_complete_rejects_result_over_3500_utf16_units(self):
        self._claim_one()
        # A 3,500-unit ASCII string is accepted ...
        with mock.patch.object(gh, "http_call", return_value=completed_reply(False, "none")):
            ok_res = gh.cmd_finish(
                BASE, self.state_dir, "complete", {"task_id": TASK_ID, "result": "a" * 3500}
            )
        self.assertTrue(ok_res["ok"])

        # ... and an emoji counts as two UTF-16 code units.
        self.assertEqual(gh.utf16_len("😀"), 2)
        self.assertEqual(gh.utf16_len("a" * 3500), 3500)
        self.assertEqual(gh.utf16_len("😀" * 1750), 3500)

        with self.assertRaises(ValueError) as ctx:
            gh.cmd_finish(
                BASE, self.state_dir, "complete", {"task_id": TASK_ID, "result": "😀" * 1751}
            )
        self.assertIn("invalid_result_length", str(ctx.exception))

    def test_empty_result_is_rejected(self):
        self._claim_one()
        with self.assertRaises(ValueError):
            gh.cmd_finish(BASE, self.state_dir, "complete", {"task_id": TASK_ID, "result": "   "})

    # -- fail --------------------------------------------------------------

    def test_fail_success(self):
        self._claim_one()
        reply = (200, {"ok": True, "status": "failed", "telegram_sent": False, "delivery_state": "none"})
        with mock.patch.object(gh, "http_call", return_value=reply) as m:
            res = gh.cmd_finish(
                BASE, self.state_dir, "fail", {"task_id": TASK_ID, "error": "처리 실패"}
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "failed")
        self.assertEqual(m.call_args.args[1], "/api/fail")
        payload = m.call_args.kwargs["payload"]
        self.assertEqual(payload["error"], "처리 실패")
        self.assertNotIn("result", payload)

    # -- validation & CLI -------------------------------------------------

    def test_validate_base_url(self):
        self.assertEqual(gh.validate_base_url(BASE + "/"), BASE)
        for bad in [
            "",
            "http://agent-a-gateway.your-subdomain.workers.dev",
            "https://agent-a-gateway.your-subdomain.workers.dev/api",
            "https://agent-a-gateway.your-subdomain.workers.dev?x=1",
            "https://user:pw@agent-a-gateway.your-subdomain.workers.dev",
            "https://agent-a-gateway.your-subdomain.workers.dev:8443",
        ]:
            with self.assertRaises(ValueError):
                gh.validate_base_url(bad)

    def test_clean_uuid(self):
        self.assertEqual(gh.clean_uuid(TASK_ID.upper()), TASK_ID)
        with self.assertRaises(ValueError):
            gh.clean_uuid("not-a-uuid")

    def test_main_health_is_public(self):
        out = io.StringIO()
        with mock.patch.object(
            gh, "http_call", return_value=(200, {"ok": True, "database": "connected"})
        ) as m, mock.patch.object(sys, "argv", ["gateway_helper.py", "--base-url", BASE, "health"]), \
                mock.patch.object(sys, "stdout", out):
            rc = gh.main()
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out.getvalue())["ok"])
        self.assertTrue(m.call_args.kwargs.get("public"))

    def test_main_signal_ok_requires_boolean_pending(self):
        out = io.StringIO()
        with mock.patch.object(gh, "http_call", return_value=(200, {"pending": True})), \
                mock.patch.object(sys, "argv", ["gateway_helper.py", "--base-url", BASE, "signal"]), \
                mock.patch.object(sys, "stdout", out):
            rc = gh.main()
        self.assertEqual(rc, 0)
        parsed = json.loads(out.getvalue())
        self.assertEqual(parsed["pending"], True)

        out2 = io.StringIO()
        with mock.patch.object(gh, "http_call", return_value=(200, {"pending": "yes"})), \
                mock.patch.object(sys, "argv", ["gateway_helper.py", "--base-url", BASE, "signal"]), \
                mock.patch.object(sys, "stdout", out2):
            rc2 = gh.main()
        self.assertEqual(rc2, 1)

    def test_main_missing_base_url_is_invalid_input(self):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["gateway_helper.py", "health"]), \
                mock.patch.object(sys, "stdout", out):
            with mock.patch.dict(os.environ, {"GATEWAY_BASE_URL": ""}):
                rc = gh.main()
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out.getvalue())["reason"], "invalid_input")


if __name__ == "__main__":
    unittest.main()
