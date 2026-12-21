# mypy: disable - error - code = "no-untyped-def,misc"
import pathlib
import asyncio
import json
import re
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID
from fastapi import FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from starlette.concurrency import run_in_threadpool
from agent.rag import DocumentError, MAX_PDF_BYTES, get_document, index_document, index_pdf_document
from agent.storage import data_directory, delete_session, load_session, save_session
from agent.quotas import cancel_research_reservation, reserve, usage
from agent.visitors import (
    COOKIE_NAME, claim_resource, new_visitor_token, owned_sessions,
    owner_from_token, require_resource, resource_owner, visitor_owner,
)

# 创建 FastAPI 应用
app = FastAPI()

@app.middleware("http")
async def visitor_identity(request: Request, call_next):
    """为每个浏览器发放独立身份；阻止跨站表单使用已有 Cookie。"""
    if not request.url.path.startswith("/api/"):
        return await call_next(request)
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD", "OPTIONS") and origin:
        parsed = urlsplit(origin)
        allowed_local = parsed.hostname in ("localhost", "127.0.0.1") and request.url.hostname in ("localhost", "127.0.0.1", "testserver")
        if not allowed_local and (parsed.scheme != request.url.scheme or parsed.netloc != request.url.netloc):
            return JSONResponse(status_code=403, content={"detail": "请求来源不受信任。"})
    token = request.cookies.get(COOKIE_NAME, "")
    created = not re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
    if created:
        token = new_visitor_token()
    request.state.visitor_owner = owner_from_token(token)
    response = await call_next(request)
    if created:
        response.set_cookie(
            COOKIE_NAME, token, httponly=True, samesite="strict",
            secure=request.url.scheme == "https", path="/",
            max_age=30 * 24 * 60 * 60,
        )
    response.headers["Cache-Control"] = "no-store"
    return response


def ensure_thread_owner(thread_id: str, owner: str):
    """只登记全新线程；旧版未归属数据不得由访客认领。"""
    from agent.runtime import get_runtime
    if resource_owner("thread", thread_id) is None:
        if load_session(thread_id) is not None or (
            (data_directory() / "runs.sqlite3").exists()
            and get_runtime().latest_run(thread_id) is not None
        ):
            raise HTTPException(status_code=404, detail="资源不存在。")
        claim_resource("thread", thread_id, owner)
    require_resource("thread", thread_id, owner)


def validate_document_reference(document: Any, owner: str):
    if document is not None:
        if not isinstance(document, dict) or not isinstance(document.get("document_id"), str):
            raise HTTPException(status_code=400, detail="文档信息无效。")
        require_resource("document", document["document_id"], owner)


class DocumentUpload(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1, max_length=100_000)


class SessionSnapshot(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    messages: list[dict[str, Any]]
    activities: dict[str, Any] = Field(default_factory=dict)
    document: dict[str, Any] | None = None
    pending: dict[str, Any] | None = None


class ResearchRunRequest(BaseModel):
    input: dict[str, Any] | None = None
    resume: dict[str, Any] | None = None
    session_id: UUID | None = None
    document: dict[str, Any] | None = None


@app.get("/api/usage")
def visitor_usage(request: Request):
    """展示当前访客的剩余研究次数及体验时间。"""
    return usage(visitor_owner(request))


@app.get("/api/research/{thread_id}")
def research_state(thread_id: UUID, request: Request):
    """读取 SQLite 中的检查点、人工确认与当前运行状态。"""
    from agent.runtime import get_runtime
    ensure_thread_owner(str(thread_id), visitor_owner(request))
    return get_runtime().state(str(thread_id))


@app.post("/api/research/{thread_id}/runs", status_code=202)
def start_research(thread_id: UUID, body: ResearchRunRequest, request: Request):
    """启动研究或从人工确认处继续。"""
    from agent.runtime import get_runtime
    owner = visitor_owner(request)
    ensure_thread_owner(str(thread_id), owner)
    if (body.input is None) == (body.resume is None):
        raise HTTPException(status_code=400, detail="请提供研究输入或确认内容。")
    if body.session_id is not None and body.session_id != thread_id:
        raise HTTPException(status_code=400, detail="会话和研究编号不一致。")
    validate_document_reference(body.document, owner)
    if body.input is not None and body.input.get("document_id") is not None:
        require_resource("document", str(body.input["document_id"]), owner)
    if body.input is not None:
        allowed = {"messages", "initial_search_query_count", "max_research_loops", "document_id"}
        if set(body.input) - allowed:
            raise HTTPException(status_code=400, detail="研究输入包含不支持的字段。")
        messages = body.input.get("messages")
        if not isinstance(messages, list) or not messages or len(messages) > 50:
            raise HTTPException(status_code=400, detail="请提供有效的研究问题。")
        if any(not isinstance(item, dict) or item.get("type") not in ("human", "ai")
               or not isinstance(item.get("content"), str)
               or len(item["content"]) > 20000 for item in messages):
            raise HTTPException(status_code=400, detail="研究消息格式或长度无效。")
        if messages[-1]["type"] != "human" or not messages[-1]["content"].strip():
            raise HTTPException(status_code=400, detail="请输入研究问题。")
        for field, default, maximum in (
            ("initial_search_query_count", 3, 5), ("max_research_loops", 2, 3),
        ):
            value = body.input.get(field, default)
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
                raise HTTPException(status_code=400, detail=f"{field} 必须在 1 至 {maximum} 之间。")
            body.input[field] = value
    else:
        queries = body.resume.get("follow_up_queries") if isinstance(body.resume, dict) else None
        if (not isinstance(queries, list) or not 1 <= len(queries) <= 5
                or any(not isinstance(query, str) or not query.strip() or len(query) > 1000 for query in queries)):
            raise HTTPException(status_code=400, detail="请提供 1 至 5 条有效的补充搜索词。")
    ip = request.client.host if request.client else "unknown"
    reservation = reserve(owner, ip, "research" if body.input is not None else "resume")
    try:
        run_id = get_runtime().start(str(thread_id), body.model_dump(mode="json"))
    except ValueError as exc:
        if body.input is not None:
            cancel_research_reservation(reservation)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception:
        if body.input is not None:
            cancel_research_reservation(reservation)
        raise
    if body.input is not None and body.session_id is not None:
        session_id = str(body.session_id)
        previous = load_session(session_id) or {}
        messages = body.input.get("messages", [])
        question = next((item.get("content") for item in messages
                         if isinstance(item, dict) and item.get("type") == "human"), "")
        title = question.strip()[:120] if isinstance(question, str) else ""
        save_session(session_id, title or "研究会话", {
            "messages": messages,
            "activities": previous.get("activities", {}),
            "document": body.document,
            "pending": {"thread_id": str(thread_id), "trace": {"rounds": [], "finalized": False}},
        })
    return {"run_id": run_id}


@app.post("/api/research/{thread_id}/stop")
def stop_research(thread_id: UUID, request: Request):
    from agent.runtime import get_runtime
    require_resource("thread", str(thread_id), visitor_owner(request))
    return {"stopping": get_runtime().stop(str(thread_id))}


@app.get("/api/research/runs/{run_id}/events")
async def research_events(run_id: UUID, request: Request, after: int = 0):
    """按持久化序号重放事件；断开连接不停止后台研究。"""
    from agent.runtime import get_runtime
    runtime = await run_in_threadpool(get_runtime)
    run_id = str(run_id)
    run = await run_in_threadpool(runtime.get_run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="研究运行不存在。")
    await run_in_threadpool(require_resource, "thread", run["thread_id"], visitor_owner(request))
    await run_in_threadpool(runtime.ensure_running, run_id)

    async def stream():
        cursor = max(0, after)
        while not await request.is_disconnected():
            for event_id, event in await run_in_threadpool(runtime.events, run_id, cursor):
                cursor = event_id
                yield f"id: {event_id}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
            run = await run_in_threadpool(runtime.get_run, run_id)
            if not run or run["status"] != "running":
                # 最后一个事件和状态写入有独立事务，再读取一次防止遗漏。
                for event_id, event in await run_in_threadpool(runtime.events, run_id, cursor):
                    cursor = event_id
                    yield f"id: {event_id}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                break
            await asyncio.sleep(0.25)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.get("/api/sessions")
def get_sessions(request: Request):
    """列出本地已完成的研究会话。"""
    return owned_sessions(visitor_owner(request))


@app.get("/api/sessions/{session_id}")
def get_session(session_id: UUID, request: Request):
    """读取会话消息和研究轨迹。"""
    require_resource("thread", str(session_id), visitor_owner(request))
    session = load_session(str(session_id))
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在。")
    return session


@app.put("/api/sessions/{session_id}")
def put_session(session_id: UUID, snapshot: SessionSnapshot, request: Request):
    """保存一次已完成的研究。"""
    owner = visitor_owner(request)
    ensure_thread_owner(str(session_id), owner)
    validate_document_reference(snapshot.document, owner)
    if snapshot.pending is not None and snapshot.pending.get("thread_id") != str(session_id):
        raise HTTPException(status_code=400, detail="会话和研究编号不一致。")
    try:
        save_session(str(session_id), snapshot.title, snapshot.model_dump(exclude={"title"}))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"id": str(session_id)}


@app.delete("/api/sessions/{session_id}", status_code=204)
def remove_session(session_id: UUID, request: Request):
    """删除已保存的研究记录。"""
    require_resource("thread", str(session_id), visitor_owner(request))
    session = load_session(str(session_id))
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在。")
    if (data_directory() / "runs.sqlite3").exists():
        from agent.runtime import get_runtime
        pending = session.get("pending") or {}
        thread_id = pending.get("thread_id") or str(session_id)
        try:
            get_runtime().delete_thread_data(thread_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    delete_session(str(session_id))
    return Response(status_code=204)


@app.post("/api/documents", status_code=201)
def upload_document(document: DocumentUpload, request: Request):
    """接收 Markdown 文本并创建向量索引。"""
    if not document.name.lower().endswith((".md", ".txt")):
        raise HTTPException(status_code=400, detail="请上传 Markdown 或文本文件。")
    reserve(visitor_owner(request), request.client.host if request.client else "unknown", "upload")
    try:
        document_id, chunk_count = index_document(document.name, document.content)
    except DocumentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    claim_resource("document", document_id, visitor_owner(request))
    return {"document_id": document_id, "name": document.name, "chunk_count": chunk_count}


@app.post("/api/documents/pdf", status_code=201)
async def upload_pdf(request: Request, file: UploadFile):
    """接收 PDF，提取每页文字并创建向量索引。"""
    name = file.filename or ""
    if not name.lower().endswith(".pdf") or len(name) > 255:
        raise HTTPException(status_code=400, detail="请选择 PDF 文件。")
    await run_in_threadpool(
        reserve, visitor_owner(request), request.client.host if request.client else "unknown", "upload"
    )
    try:
        data = await file.read(MAX_PDF_BYTES + 1)
        document_id, chunk_count = await run_in_threadpool(index_pdf_document, name, data)
    except DocumentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await file.close()
    await run_in_threadpool(claim_resource, "document", document_id, visitor_owner(request))
    return {"document_id": document_id, "name": name, "chunk_count": chunk_count}


@app.get("/api/documents/{document_id}/chunks/{chunk_id}", response_class=PlainTextResponse)
def read_document_chunk(document_id: str, chunk_id: int, request: Request):
    """查看报告引用的原文片段。"""
    require_resource("document", document_id, visitor_owner(request))
    try:
        document = get_document(document_id)
    except DocumentError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if chunk_id < 0 or chunk_id >= len(document.chunks):
        raise HTTPException(status_code=404, detail="文档片段不存在。")
    return document.chunks[chunk_id]


def create_frontend_router(build_dir="../frontend/dist"):
    """创建提供 React 前端页面的路由。

        build_dir 为前端构建目录；返回前端应用或备用路由。"""
    build_path = pathlib.Path(__file__).parent.parent.parent / build_dir

    if not build_path.is_dir() or not (build_path / "index.html").is_file():
        print(
            f"WARN: Frontend build directory not found or incomplete at {build_path}. Serving frontend will likely fail."
        )
        # 前端尚未构建时返回备用路由
        from starlette.routing import Route

        async def dummy_frontend(request):
            return Response(
                "Frontend not built. Run 'npm run build' in the frontend directory.",
                media_type="text/plain",
                status_code=503,
            )

        return Route("/{path:path}", endpoint=dummy_frontend)

    return StaticFiles(directory=build_path, html=True)


# 将前端挂载在 /app，避免与 LangGraph API 路由冲突
app.mount(
    "/app",
    create_frontend_router(),
    name="frontend",
)
