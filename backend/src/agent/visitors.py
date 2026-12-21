"""匿名访客的资源归属。访客凭据仅保存在浏览器 Cookie 中。"""

import hashlib
import secrets
from contextlib import contextmanager

from fastapi import HTTPException, Request

from agent.storage import database

COOKIE_NAME = "workbench_visitor"


def new_visitor_token():
    return secrets.token_urlsafe(32)


def owner_from_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def visitor_owner(request: Request) -> str:
    return request.state.visitor_owner


@contextmanager
def ownership_db():
    with database() as connection:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS visitor_resources (
                kind TEXT NOT NULL, resource_id TEXT NOT NULL, owner TEXT NOT NULL,
                PRIMARY KEY (kind, resource_id)
            )"""
        )
        yield connection


def claim_resource(kind: str, resource_id: str, owner: str) -> None:
    """首次登记资源；已有归属时只能由原访客继续访问。"""
    with ownership_db() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO visitor_resources VALUES (?, ?, ?)",
            (kind, resource_id, owner),
        )
        actual = connection.execute(
            "SELECT owner FROM visitor_resources WHERE kind = ? AND resource_id = ?",
            (kind, resource_id),
        ).fetchone()
        if actual is None or actual[0] != owner:
            raise HTTPException(status_code=404, detail="资源不存在。")


def require_resource(kind: str, resource_id: str, owner: str) -> None:
    with ownership_db() as connection:
        row = connection.execute(
            "SELECT 1 FROM visitor_resources WHERE kind = ? AND resource_id = ? AND owner = ?",
            (kind, resource_id, owner),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="资源不存在。")


def resource_owner(kind: str, resource_id: str) -> str | None:
    with ownership_db() as connection:
        row = connection.execute(
            "SELECT owner FROM visitor_resources WHERE kind = ? AND resource_id = ?",
            (kind, resource_id),
        ).fetchone()
    return row[0] if row else None


def owned_sessions(owner: str):
    with ownership_db() as connection:
        rows = connection.execute(
            """SELECT s.id, s.title, s.updated_at FROM sessions s
               JOIN visitor_resources r ON r.kind = 'thread' AND r.resource_id = s.id
               WHERE r.owner = ? ORDER BY s.updated_at DESC LIMIT 100""",
            (owner,),
        ).fetchall()
    return [{"id": row[0], "title": row[1], "updated_at": row[2]} for row in rows]
