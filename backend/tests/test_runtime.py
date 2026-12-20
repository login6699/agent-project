import importlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from agent.tools_and_schemas import Reflection, SearchQueryList
import test_research_runs

runtime_module = importlib.import_module("agent.runtime")


class DurableRuntimeTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"WORKBENCH_DATA_DIR": folder}))
        self.harness = test_research_runs.ResearchRunTests("test_new_run_keeps_chat_and_resets_search_state")
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)
        self.harness.planner.invoke.return_value = SearchQueryList(query=["solar"], rationale="plan")
        self.harness.reflector.invoke.side_effect = [
            Reflection(is_sufficient=False, knowledge_gap="gap", follow_up_queries=["follow"]),
            Reflection(is_sufficient=True, knowledge_gap="", follow_up_queries=[]),
        ]

    def wait_run(self, runtime, run_id):
        for _ in range(200):
            run = runtime.get_run(run_id)
            if run["status"] != "running":
                return run
            time.sleep(0.05)
        self.fail("研究没有结束")

    def test_pause_restarts_and_resumes_from_sqlite(self):
        first = runtime_module.ResearchRuntime()
        self.addCleanup(first.close)
        thread_id = str(uuid4())
        run_id = first.start(thread_id, {"input": {
            "messages": [{"type": "human", "content": "solar", "id": "q"}],
            "max_research_loops": 2,
        }})
        self.assertEqual(self.wait_run(first, run_id)["status"], "paused")
        events = [event for _, event in first.events(run_id, 0)]
        self.assertTrue(any(event["type"] == "tool-call-start" for event in events))
        self.assertTrue(any(event["type"] == "tool-result" for event in events))
        self.assertTrue(any(event["type"] == "interrupt" for event in events))
        script = (
            "import sys; from agent.runtime import get_runtime; "
            "print(get_runtime().state(sys.argv[1])['interrupt']['follow_up_queries'][0])"
        )
        process = subprocess.run([sys.executable, "-c", script, thread_id], env=os.environ.copy(),
                                 capture_output=True, text=True, timeout=20, check=True)
        self.assertIn("follow", process.stdout)
        # 创建新的运行管理器，模拟服务进程重启后从磁盘读取检查点。
        second = runtime_module.ResearchRuntime()
        self.addCleanup(second.close)
        self.assertEqual(second.state(thread_id)["interrupt"]["follow_up_queries"], ["follow"])
        resumed = second.start(thread_id, {"resume": {"follow_up_queries": ["edited"]}})
        self.assertEqual(self.wait_run(second, resumed)["status"], "completed")
        state = second.state(thread_id)
        self.assertEqual(state["messages"][-1]["type"], "ai")
        self.assertEqual(second.graph.get_state(second._config(thread_id)).values["search_query"], ["solar", "edited"])
        self.assertTrue(any(event["type"] == "done" for _, event in second.events(resumed, 0)))

    def test_api_saves_started_session_and_streams_events(self):
        runtime = runtime_module.ResearchRuntime()
        self.addCleanup(runtime.close)
        self.enterContext(patch.object(runtime_module, "_runtime", runtime))
        app = importlib.import_module("agent.app").app
        client = TestClient(app)
        thread_id = str(uuid4())
        response = client.post(f"/api/research/{thread_id}/runs", json={
            "session_id": thread_id,
            "input": {"messages": [{"type": "human", "content": "solar", "id": "q"}],
                      "max_research_loops": 2},
        })
        self.assertEqual(response.status_code, 202)
        run_id = response.json()["run_id"]
        self.assertEqual(client.get(f"/api/sessions/{thread_id}").json()["title"], "solar")
        self.assertEqual(self.wait_run(runtime, run_id)["status"], "paused")
        streamed = client.get(f"/api/research/runs/{run_id}/events").text
        self.assertIn('"type": "tool-result"', streamed)
        self.assertIn('"type": "interrupt"', streamed)
        state = client.get(f"/api/research/{thread_id}").json()
        self.assertEqual(state["status"], "paused")
        self.assertTrue(any(update["node"] == "reflection" for update in state["updates"]))
        self.assertEqual(client.post(f"/api/research/{thread_id}/stop").json(), {"stopping": True})
        self.assertEqual(runtime.get_run(run_id)["status"], "stopped")
        self.assertEqual(client.delete(f"/api/sessions/{thread_id}").status_code, 204)
        self.assertIsNone(runtime.get_run(run_id))
        self.assertEqual(runtime.graph.get_state(runtime._config(thread_id)).values, {})

    def test_running_job_restarts_from_last_completed_node(self):
        first = runtime_module.ResearchRuntime()
        self.addCleanup(first.close)
        thread_id = str(uuid4())
        input_data = {
            "messages": [{"type": "human", "content": "solar", "id": "q"}],
            "max_research_loops": 2,
        }
        # 模拟进程在计划节点保存完成后退出，后续搜索尚未执行。
        list(first.graph.stream(input_data, first._config(thread_id), interrupt_after=["generate_query"]))
        self.assertTrue(first.graph.get_state(first._config(thread_id)).next)
        run_id = str(uuid4())
        with runtime_module._database() as connection:
            connection.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, ?, NULL, ?)",
                (run_id, thread_id, "running", json.dumps({"input": input_data}), None, time.time()),
            )
        second = runtime_module.ResearchRuntime()
        self.addCleanup(second.close)
        second.state(thread_id)  # 像服务重启后首次读取一样触发恢复
        self.assertEqual(self.wait_run(second, run_id)["status"], "paused")
        self.assertEqual(self.harness.planner.invoke.call_count, 1)
        self.assertEqual(second.state(thread_id)["interrupt"]["follow_up_queries"], ["follow"])


if __name__ == "__main__":
    unittest.main()
