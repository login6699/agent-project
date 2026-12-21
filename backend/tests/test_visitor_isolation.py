"""验证不同浏览器不能越权读取或修改研究和文档。"""

import importlib
import os
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import numpy as np
from fastapi.testclient import TestClient

from agent import rag
from agent.storage import save_session

app = importlib.import_module("agent.app").app
runtime_module = importlib.import_module("agent.runtime")


class VisitorIsolationTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"WORKBENCH_DATA_DIR": directory}))
        self.runtime = Mock()
        self.runtime.latest_run.return_value = None
        self.runtime.state.return_value = {"messages": [], "status": "new"}
        self.enterContext(patch.object(runtime_module, "get_runtime", return_value=self.runtime))
        self.alice = TestClient(app)
        self.bob = TestClient(app)
        self.alice.get("/api/sessions")
        self.bob.get("/api/sessions")
        self.thread = str(uuid4())
        self.snapshot = {"title": "私人问题", "messages": [], "activities": {}, "document": None}

    def test_sessions_thread_and_runs_are_isolated(self):
        self.assertEqual(self.alice.put(f"/api/sessions/{self.thread}", json=self.snapshot).status_code, 200)
        self.assertEqual(len(self.alice.get("/api/sessions").json()), 1)
        self.assertEqual(self.bob.get("/api/sessions").json(), [])
        self.assertEqual(self.bob.get(f"/api/sessions/{self.thread}").status_code, 404)
        self.assertEqual(self.bob.put(f"/api/sessions/{self.thread}", json=self.snapshot).status_code, 404)
        self.assertEqual(self.bob.delete(f"/api/sessions/{self.thread}").status_code, 404)
        self.assertEqual(self.bob.get(f"/api/research/{self.thread}").status_code, 404)
        self.assertEqual(self.bob.post(f"/api/research/{self.thread}/stop").status_code, 404)
        self.assertEqual(
            self.bob.post(f"/api/research/{self.thread}/runs", json={"input": {}}).status_code, 404,
        )
        run_id = str(uuid4())
        self.runtime.get_run.return_value = {"thread_id": self.thread}
        self.assertEqual(self.bob.get(f"/api/research/runs/{run_id}/events").status_code, 404)

    def test_document_cannot_be_read_or_used_by_another_visitor(self):
        with patch.object(rag, "embed_texts", return_value=np.array([[1, 0]], dtype="float32")):
            upload = self.alice.post("/api/documents", json={"name": "a.md", "content": "私有原文"})
        self.assertEqual(upload.status_code, 201)
        doc = upload.json()
        url = f"/api/documents/{doc['document_id']}/chunks/0"
        self.assertEqual(self.alice.get(url).text, "私有原文")
        self.assertEqual(self.bob.get(url).status_code, 404)
        own_thread = str(uuid4())
        self.assertEqual(self.bob.get(f"/api/research/{own_thread}").status_code, 200)
        result = self.bob.post(f"/api/research/{own_thread}/runs", json={
            "input": {"document_id": doc["document_id"]},
        })
        self.assertEqual(result.status_code, 404)
        self.assertEqual(self.bob.put(f"/api/sessions/{own_thread}", json={
            **self.snapshot, "document": doc,
        }).status_code, 404)

    def test_existing_unowned_session_is_not_claimable(self):
        save_session(self.thread, "旧记录", {"messages": [], "activities": {}, "document": None})
        self.assertEqual(self.alice.get("/api/sessions").json(), [])
        self.assertEqual(self.alice.put(f"/api/sessions/{self.thread}", json=self.snapshot).status_code, 404)
        self.assertEqual(self.alice.get(f"/api/research/{self.thread}").status_code, 404)

    def test_cross_site_requests_are_rejected(self):
        response = self.alice.put(
            f"/api/sessions/{self.thread}", json=self.snapshot,
            headers={"Origin": "https://attacker.example"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.alice.get("/api/sessions").json(), [])

    def test_https_cookie_is_http_only_secure_and_not_shared(self):
        with TestClient(app, base_url="https://example.test") as visitor:
            response = visitor.get("/api/sessions")
            cookie = response.headers["set-cookie"].lower()
            self.assertIn("httponly", cookie)
            self.assertIn("secure", cookie)
            self.assertIn("samesite=strict", cookie)
            self.assertEqual(response.headers["cache-control"], "no-store")

    def test_research_cannot_claim_another_session_or_document(self):
        self.assertEqual(self.alice.put(f"/api/sessions/{self.thread}", json=self.snapshot).status_code, 200)
        other_thread = str(uuid4())
        self.assertEqual(self.bob.get(f"/api/research/{other_thread}").status_code, 200)
        response = self.bob.post(f"/api/research/{other_thread}/runs", json={
            "session_id": self.thread, "input": {"messages": []},
        })
        self.assertEqual(response.status_code, 400)
        self.runtime.start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
