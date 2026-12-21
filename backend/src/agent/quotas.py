"""演示环境的持久化使用额度。按 UTC 日期统计全站次数。"""

import hashlib
import os
import time
from uuid import uuid4

from fastapi import HTTPException

from agent.storage import database


def _setting(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError as exc:
        raise RuntimeError(f"{name} 必须为正整数。") from exc
    if value < 1:
        raise RuntimeError(f"{name} 必须为正整数。")
    return value


def _tables(connection):
    connection.execute(
        """CREATE TABLE IF NOT EXISTS visitor_quota_windows (
            owner TEXT PRIMARY KEY, first_research_at REAL NOT NULL
        )"""
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS quota_attempts (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL,
            created_at REAL NOT NULL
        )"""
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS quota_attempts_lookup ON quota_attempts(kind, owner, created_at)"
    )
    connection.execute(
        """CREATE TABLE IF NOT EXISTS quota_ip_requests (
            ip_hash TEXT NOT NULL, created_at REAL NOT NULL
        )"""
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS quota_ip_requests_lookup ON quota_ip_requests(ip_hash, created_at)"
    )


def _limits():
    return {
        "minutes": _setting("DEMO_MINUTES", 15),
        "researches": _setting("DEMO_RESEARCH_LIMIT", 3),
        "daily": _setting("DEMO_DAILY_RESEARCH_LIMIT", 15),
        "uploads": _setting("DEMO_UPLOAD_LIMIT", 3),
        "daily_uploads": _setting("DEMO_DAILY_UPLOAD_LIMIT", 30),
        "ip_per_minute": _setting("DEMO_IP_REQUESTS_PER_MINUTE", 8),
    }


def _midnight_utc(now):
    return int(now // 86400) * 86400


def _begin(connection):
    _tables(connection)
    connection.commit()
    connection.execute("BEGIN IMMEDIATE")


def reserve(owner: str, ip: str, kind: str) -> str:
    """为一次新研究或上传原子预留额度。失败尝试也受 IP 频率限制。"""
    if kind not in ("research", "upload", "resume"):
        raise ValueError("未知的额度类型。")
    limits = _limits()
    now = time.time()
    ip_hash = hashlib.sha256(ip.encode("utf-8")).hexdigest()
    reservation_id = str(uuid4())
    with database() as connection:
        _begin(connection)
        # 只保留最近一分钟的 IP 请求，不保存原始 IP。
        connection.execute("DELETE FROM quota_ip_requests WHERE created_at <= ?", (now - 60,))
        count = connection.execute(
            "SELECT COUNT(*) FROM quota_ip_requests WHERE ip_hash = ?", (ip_hash,)
        ).fetchone()[0]
        if count >= limits["ip_per_minute"]:
            raise HTTPException(status_code=429, detail="请求太频繁，请稍后再试。")
        connection.execute("INSERT INTO quota_ip_requests VALUES (?, ?)", (ip_hash, now))
        # 即便余额不足也记录请求，用于限制重复尝试。
        connection.commit()
        if kind == "resume":
            return reservation_id
        connection.execute("BEGIN IMMEDIATE")
        window = connection.execute(
            "SELECT first_research_at FROM visitor_quota_windows WHERE owner = ?", (owner,)
        ).fetchone()
        if window and now >= window[0] + limits["minutes"] * 60:
            raise HTTPException(status_code=429, detail="体验时间已结束，仍可查看已有研究。")
        visitor_limit = limits["researches"] if kind == "research" else limits["uploads"]
        visitor_count = connection.execute(
            "SELECT COUNT(*) FROM quota_attempts WHERE owner = ? AND kind = ?", (owner, kind)
        ).fetchone()[0]
        if visitor_count >= visitor_limit:
            label = "研究" if kind == "research" else "文档上传"
            raise HTTPException(status_code=429, detail=f"本次体验的{label}次数已用完。")
        daily_limit = limits["daily"] if kind == "research" else limits["daily_uploads"]
        daily_count = connection.execute(
            "SELECT COUNT(*) FROM quota_attempts WHERE kind = ? AND created_at >= ?",
            (kind, _midnight_utc(now)),
        ).fetchone()[0]
        if daily_count >= daily_limit:
            raise HTTPException(status_code=429, detail="今日体验额度已用完，请稍后再试。")
        if kind == "research" and window is None:
            connection.execute("INSERT INTO visitor_quota_windows VALUES (?, ?)", (owner, now))
        connection.execute(
            "INSERT INTO quota_attempts VALUES (?, ?, ?, ?)",
            (reservation_id, owner, kind, now),
        )
    return reservation_id


def cancel_research_reservation(reservation_id: str):
    """研究没有启动时退回次数；已产生的 IP 频率记录不退回。"""
    with database() as connection:
        _begin(connection)
        row = connection.execute(
            "SELECT owner FROM quota_attempts WHERE id = ? AND kind = 'research'", (reservation_id,)
        ).fetchone()
        if not row:
            return
        owner = row[0]
        connection.execute("DELETE FROM quota_attempts WHERE id = ?", (reservation_id,))
        remaining = connection.execute(
            "SELECT 1 FROM quota_attempts WHERE owner = ? AND kind = 'research' LIMIT 1", (owner,)
        ).fetchone()
        if not remaining:
            connection.execute("DELETE FROM visitor_quota_windows WHERE owner = ?", (owner,))


def usage(owner: str):
    limits = _limits()
    now = time.time()
    with database() as connection:
        _tables(connection)
        window = connection.execute(
            "SELECT first_research_at FROM visitor_quota_windows WHERE owner = ?", (owner,)
        ).fetchone()
        count = connection.execute(
            "SELECT COUNT(*) FROM quota_attempts WHERE owner = ? AND kind = 'research'", (owner,)
        ).fetchone()[0]
    return {
        "research_limit": limits["researches"],
        "researches_used": count,
        "minutes": limits["minutes"],
        "expires_at": window[0] + limits["minutes"] * 60 if window else None,
        "server_time": now,
    }
