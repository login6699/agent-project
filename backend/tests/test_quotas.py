"""体验时间、研究次数、全站上限和 IP 频率的回归测试。"""

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi import HTTPException

from agent import quotas


class QuotaTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            "WORKBENCH_DATA_DIR": folder,
            "DEMO_MINUTES": "15",
            "DEMO_RESEARCH_LIMIT": "3",
            "DEMO_DAILY_RESEARCH_LIMIT": "15",
            "DEMO_UPLOAD_LIMIT": "3",
            "DEMO_DAILY_UPLOAD_LIMIT": "30",
            "DEMO_IP_REQUESTS_PER_MINUTE": "8",
        }))

    def test_three_starts_and_expiry_do_not_stop_existing_resume(self):
        with patch.object(quotas.time, "time", return_value=1700006400):
            self.assertIsNone(quotas.usage("alice")["expires_at"])
            for _ in range(3):
                quotas.reserve("alice", "192.0.2.1", "research")
            self.assertEqual(quotas.usage("alice")["researches_used"], 3)
            with self.assertRaises(HTTPException) as error:
                quotas.reserve("alice", "192.0.2.1", "research")
            self.assertEqual(error.exception.status_code, 429)
        with patch.object(quotas.time, "time", return_value=1700007300):
            with self.assertRaises(HTTPException) as error:
                quotas.reserve("alice", "192.0.2.1", "research")
            self.assertIn("时间已结束", error.exception.detail)
            with self.assertRaises(HTTPException):
                quotas.reserve("alice", "192.0.2.1", "upload")
            quotas.reserve("alice", "192.0.2.1", "resume")

    def test_daily_limit_resets_at_utc_midnight(self):
        with patch.dict(os.environ, {"DEMO_DAILY_RESEARCH_LIMIT": "2"}):
            with patch.object(quotas.time, "time", return_value=1700006400):
                quotas.reserve("alice", "192.0.2.1", "research")
                quotas.reserve("bob", "192.0.2.2", "research")
                with self.assertRaises(HTTPException) as error:
                    quotas.reserve("carol", "192.0.2.3", "research")
                self.assertIn("今日", error.exception.detail)
            with patch.object(quotas.time, "time", return_value=1700092800):
                quotas.reserve("carol", "192.0.2.3", "research")

    def test_ip_limit_is_shared_across_visitor_cookies(self):
        with patch.dict(os.environ, {"DEMO_IP_REQUESTS_PER_MINUTE": "2"}):
            with patch.object(quotas.time, "time", return_value=1700006400):
                quotas.reserve("alice", "192.0.2.1", "resume")
                quotas.reserve("bob", "192.0.2.1", "resume")
                with self.assertRaises(HTTPException) as error:
                    quotas.reserve("carol", "192.0.2.1", "resume")
                self.assertIn("频繁", error.exception.detail)
                quotas.reserve("carol", "192.0.2.2", "resume")
            with patch.object(quotas.time, "time", return_value=1700006461):
                quotas.reserve("alice", "192.0.2.1", "resume")

    def test_failed_start_refunds_count_and_timer(self):
        with patch.object(quotas.time, "time", return_value=1700006400):
            reservation = quotas.reserve("alice", "192.0.2.1", "research")
            quotas.cancel_research_reservation(reservation)
            self.assertEqual(quotas.usage("alice")["researches_used"], 0)
            self.assertIsNone(quotas.usage("alice")["expires_at"])

    def test_simultaneous_requests_cannot_exceed_limit(self):
        def attempt(index):
            try:
                quotas.reserve("alice", f"192.0.2.{index}", "research")
                return True
            except HTTPException as exc:
                self.assertEqual(exc.status_code, 429)
                return False
        with ThreadPoolExecutor(max_workers=6) as executor:
            accepted = list(executor.map(attempt, range(6)))
        self.assertEqual(sum(accepted), 3)
        self.assertEqual(quotas.usage("alice")["researches_used"], 3)

    def test_upload_limit_applies_before_research(self):
        for _ in range(3):
            quotas.reserve("alice", "192.0.2.1", "upload")
        with self.assertRaises(HTTPException):
            quotas.reserve("alice", "192.0.2.1", "upload")
        self.assertIsNone(quotas.usage("alice")["expires_at"])


if __name__ == "__main__":
    unittest.main()
