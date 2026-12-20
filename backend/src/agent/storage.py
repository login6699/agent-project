"""本地 SQLite 持久化；只保存文档片段、向量和已完成会话。"""

import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path


def data_directory():
    data_dir = Path(os.getenv("WORKBENCH_DATA_DIR") or Path(__file__).resolve().parents[2] / "data")
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


@contextmanager
def database():
    data_dir = data_directory()
    connection = sqlite3.connect(data_dir / "workbench.sqlite3", timeout=30)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, chunks TEXT NOT NULL,
                pages TEXT NOT NULL, dimension INTEGER NOT NULL, vectors BLOB NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, snapshot TEXT NOT NULL,
                created_at REAL NOT NULL, updated_at REAL NOT NULL
            );
        """)
        with connection:
            yield connection
    finally:
        connection.close()


def save_document(document_id, name, chunks, pages, dimension, vectors):
    with database() as connection:
        connection.execute(
            "INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?, ?)",
            (document_id, name, json.dumps(chunks, ensure_ascii=False),
             json.dumps(pages), dimension, vectors, time.time()),
        )


def load_document(document_id):
    with database() as connection:
        row = connection.execute(
            "SELECT name, chunks, pages, dimension, vectors, created_at FROM documents WHERE id = ?",
            (document_id,),
        ).fetchone()
    return row


def save_session(session_id: str, title: str, snapshot: dict):
    encoded = json.dumps(snapshot, ensure_ascii=False)
    if len(encoded.encode("utf-8")) > 2_000_000:
        raise ValueError("会话内容过大，无法保存。")
    now = time.time()
    with database() as connection:
        connection.execute(
            """INSERT INTO sessions (id, title, snapshot, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET title = excluded.title,
                   snapshot = excluded.snapshot, updated_at = excluded.updated_at""",
            (session_id, title, encoded, now, now),
        )


def list_sessions():
    with database() as connection:
        rows = connection.execute(
            "SELECT id, title, updated_at FROM sessions ORDER BY updated_at DESC LIMIT 100"
        ).fetchall()
    return [{"id": row[0], "title": row[1], "updated_at": row[2]} for row in rows]


def load_session(session_id: str):
    with database() as connection:
        row = connection.execute(
            "SELECT title, snapshot FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
    return {"id": session_id, "title": row[0], **json.loads(row[1])} if row else None


def delete_session(session_id: str) -> bool:
    """删除研究记录，不影响上传的文档。"""
    with database() as connection:
        result = connection.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        return result.rowcount > 0
