"""SQLite 检查点与稳定的研究事件流。仅供单进程本地工作台使用。"""

import json
import logging
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from uuid import uuid4

from langchain_core.messages import BaseMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from agent.graph import builder
from agent.storage import data_directory

logger = logging.getLogger(__name__)


def _json_default(value):
    if isinstance(value, BaseMessage):
        return value.model_dump(mode="json")
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    raise TypeError(f"不支持序列化类型：{type(value).__name__}")


def _encode(value):
    return json.dumps(value, ensure_ascii=False, default=_json_default)


@contextmanager
def _database():
    connection = sqlite3.connect(data_directory() / "runs.sqlite3", timeout=30)
    try:
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, status TEXT NOT NULL,
                payload TEXT NOT NULL, baseline TEXT, error TEXT, created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS runs_thread ON runs(thread_id, created_at);
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, event TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS events_run ON events(run_id, id);
        """)
        with connection:
            yield connection
    finally:
        connection.close()


class ResearchRuntime:
    def __init__(self):
        # SQLite 官方检查点逐个保存图状态，避免依赖开发服务的内存线程。
        connection = sqlite3.connect(
            data_directory() / "checkpoints.sqlite3", check_same_thread=False, timeout=30
        )
        self.saver = SqliteSaver(connection)
        self.graph = builder.compile(checkpointer=self.saver, name="workbench-research")
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="research")
        self.lock = threading.RLock()
        self.jobs = {}
        self.cancel = {}

    def close(self):
        self.pool.shutdown(wait=True)
        self.saver.conn.close()

    @staticmethod
    def _config(thread_id):
        return {"configurable": {"thread_id": thread_id}}

    def get_run(self, run_id):
        with _database() as connection:
            row = connection.execute(
                "SELECT id, thread_id, status, payload, baseline, error FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        if not row:
            return None
        return dict(zip(("id", "thread_id", "status", "payload", "baseline", "error"), row))

    def latest_run(self, thread_id):
        with _database() as connection:
            row = connection.execute(
                "SELECT id FROM runs WHERE thread_id = ? ORDER BY created_at DESC LIMIT 1",
                (thread_id,),
            ).fetchone()
        return self.get_run(row[0]) if row else None

    def _set_status(self, run_id, status, error=None):
        with _database() as connection:
            connection.execute("UPDATE runs SET status = ?, error = ? WHERE id = ?", (status, error, run_id))

    def _event(self, run_id, event_type, **data):
        with _database() as connection:
            connection.execute(
                "INSERT INTO events (run_id, event) VALUES (?, ?)",
                (run_id, _encode({"type": event_type, **data})),
            )

    def events(self, run_id, after):
        with _database() as connection:
            rows = connection.execute(
                "SELECT id, event FROM events WHERE run_id = ? AND id > ? ORDER BY id LIMIT 200",
                (run_id, after),
            ).fetchall()
        return [(event_id, json.loads(event)) for event_id, event in rows]

    def research_events(self, thread_id):
        """读取当前问题的所有节点事件，人工确认会产生多个 run。"""
        with _database() as connection:
            runs = connection.execute(
                "SELECT id, payload FROM runs WHERE thread_id = ? ORDER BY created_at DESC",
                (thread_id,),
            ).fetchall()
            run_ids = []
            for run_id, payload in runs:
                run_ids.append(run_id)
                if json.loads(payload).get("input") is not None:
                    break
            if not run_ids:
                return [], "", 0
            placeholders = ",".join("?" for _ in run_ids)
            rows = connection.execute(
                f"SELECT id, run_id, event FROM events WHERE run_id IN ({placeholders}) ORDER BY id",
                run_ids,
            ).fetchall()
        updates, draft, cursor = [], "", 0
        for event_id, run_id, raw in rows:
            event = json.loads(raw)
            if event["type"] == "node-update":
                updates.append({"node": event["node"], "data": event["data"]})
            if run_id == run_ids[0]:
                cursor = event_id
                if event["type"] == "status" and event.get("status") == "running":
                    draft = ""
                elif event["type"] == "text-delta":
                    draft += event["text"]
        return updates, draft, cursor

    def state(self, thread_id):
        snapshot = self.graph.get_state(self._config(thread_id))
        interrupts = [
            item.value
            for task in snapshot.tasks
            for item in task.interrupts
        ]
        run = self.latest_run(thread_id)
        if run and run["status"] == "running":
            self.ensure_running(run["id"])
        updates, draft, cursor = self.research_events(thread_id)
        return {
            "thread_id": thread_id,
            "messages": [message.model_dump(mode="json") for message in snapshot.values.get("messages", [])],
            "interrupt": interrupts[-1] if interrupts else None,
            "next": list(snapshot.next),
            "run_id": run["id"] if run else None,
            "status": run["status"] if run else "new",
            "updates": updates,
            "draft": draft if run and run["status"] == "running" else "",
            "last_event_id": cursor,
        }

    def start(self, thread_id, payload):
        with self.lock:
            latest = self.latest_run(thread_id)
            if latest and latest["status"] == "running":
                raise ValueError("这条研究正在运行，请等待完成。")
            snapshot = self.graph.get_state(self._config(thread_id))
            if payload.get("resume") is not None and not any(task.interrupts for task in snapshot.tasks):
                raise ValueError("当前研究没有等待确认的搜索词。")
            if payload.get("input") is not None and snapshot.next:
                if latest and latest["status"] in ("failed", "stopped"):
                    # 用户已停止或重新发起失败研究；会话消息另存，旧运行事件仍可审计。
                    self.saver.delete_thread(thread_id)
                    snapshot = self.graph.get_state(self._config(thread_id))
                else:
                    raise ValueError("研究尚未结束，请先继续或停止当前研究。")
            baseline = snapshot.config.get("configurable", {}).get("checkpoint_id") if snapshot.config else None
            run_id = str(uuid4())
            with _database() as connection:
                connection.execute(
                    "INSERT INTO runs VALUES (?, ?, ?, ?, ?, NULL, ?)",
                    (run_id, thread_id, "running", _encode(payload), baseline, time.time()),
                )
            self.ensure_running(run_id)
        return run_id

    def ensure_running(self, run_id):
        with self.lock:
            if run_id in self.jobs:
                return
            run = self.get_run(run_id)
            if not run or run["status"] != "running":
                return
            self.cancel[run_id] = threading.Event()
            # 先放入占位，避免执行极快时与完成回调发生竞态。
            self.jobs[run_id] = None
            self.jobs[run_id] = self.pool.submit(self._execute, run_id)

    def stop(self, thread_id):
        with self.lock:
            run = self.latest_run(thread_id)
            if run and run["status"] == "running":
                self.cancel.setdefault(run["id"], threading.Event()).set()
                return True
            if run and run["status"] == "paused":
                self._set_status(run["id"], "stopped")
                self._event(run["id"], "done", status="stopped")
                return True
        return False

    def delete_thread_data(self, thread_id):
        """删除该会话的检查点和运行事件；正在运行时不允许删除。"""
        with self.lock:
            latest = self.latest_run(thread_id)
            if latest and latest["status"] == "running":
                raise ValueError("研究正在运行，请先停止后再删除。")
            with _database() as connection:
                connection.execute(
                    "DELETE FROM events WHERE run_id IN (SELECT id FROM runs WHERE thread_id = ?)",
                    (thread_id,),
                )
                connection.execute("DELETE FROM runs WHERE thread_id = ?", (thread_id,))
            self.saver.delete_thread(thread_id)

    def _execute(self, run_id):
        try:
            run = self.get_run(run_id)
            config = self._config(run["thread_id"])
            payload = json.loads(run["payload"])
            checkpoint = self.graph.get_state(config)
            current_id = checkpoint.config.get("configurable", {}).get("checkpoint_id") if checkpoint.config else None
            if current_id == run["baseline"]:
                command = Command(resume=payload["resume"]) if payload.get("resume") is not None else payload["input"]
            elif checkpoint.next:
                command = None  # 从最近完成的检查点继续
            else:
                command = None
                self._finish(run_id, config)
                return

            self._event(run_id, "status", status="running")
            for mode, data in self.graph.stream(command, config, stream_mode=["updates", "messages"]):
                if self.cancel[run_id].is_set():
                    self._set_status(run_id, "stopped")
                    self._event(run_id, "done", status="stopped")
                    return
                if mode == "messages":
                    chunk, metadata = data
                    if metadata.get("langgraph_node") == "finalize_answer" and chunk.text:
                        self._event(run_id, "text-delta", text=chunk.text)
                elif mode == "updates":
                    for node, update in data.items():
                        if node in ("__interrupt__", "reset_research"):
                            continue
                        self._event(run_id, "node-update", node=node, data=update)
                        if node == "generate_query":
                            for query in update.get("planned_queries", []):
                                self._event(run_id, "tool-call-start", tool="web_search", query=query)
                        elif node == "confirm_follow_up_queries":
                            for query in update.get("follow_up_queries", []):
                                self._event(run_id, "tool-call-start", tool="web_search", query=query)
                        elif node == "web_research":
                            self._event(run_id, "tool-result", tool="web_search", data=update)
                        elif node == "finalize_answer":
                            for source in update.get("sources_used", []):
                                self._event(run_id, "citation", source=source)
            self._finish(run_id, config)
        except Exception as exc:
            # 对外只提供必要错误描述，避免将凭证或服务内部堆栈写入事件。
            name = type(exc).__name__
            self._set_status(run_id, "failed", name)
            logger.warning("研究运行失败：%s", name)
            if "Authentication" in name or "Permission" in name:
                message = "模型服务认证失败，请检查 API 密钥和模型权限。"
            elif "RateLimit" in name:
                message = "模型服务额度不足或请求过于频繁，请检查额度后重试。"
            elif "Timeout" in name or "Connection" in name:
                message = "连接模型或搜索服务失败，请检查网络后重试。"
            else:
                message = "研究运行失败，请检查模型、搜索服务和网络后重试。"
            self._event(run_id, "error", message=message)
        finally:
            with self.lock:
                self.jobs.pop(run_id, None)
                self.cancel.pop(run_id, None)

    def _finish(self, run_id, config):
        snapshot = self.graph.get_state(config)
        interrupts = [item.value for task in snapshot.tasks for item in task.interrupts]
        if interrupts:
            self._event(run_id, "interrupt", value=interrupts[-1])
            self._set_status(run_id, "paused")
        else:
            self._event(run_id, "done", status="completed", messages=snapshot.values.get("messages", []))
            self._set_status(run_id, "completed")


_runtime = None
_runtime_lock = threading.Lock()


def get_runtime():
    global _runtime
    with _runtime_lock:
        if _runtime is None:
            _runtime = ResearchRuntime()
        return _runtime
