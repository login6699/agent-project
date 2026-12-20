# mypy: disable - error - code = "no-untyped-def,misc"
import pathlib
import asyncio
import json
from typing import Any
from uuid import UUID
from fastapi import FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from starlette.concurrency import run_in_threadpool
from agent.rag import DocumentError, MAX_PDF_BYTES, get_document, index_document, index_pdf_document
from agent.storage import data_directory, delete_session, list_sessions, load_session, save_session

# 创建 FastAPI 应用
app = FastAPI()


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


@app.get("/api/research/{thread_id}")
def research_state(thread_id: UUID):
    """读取 SQLite 中的检查点、人工确认与当前运行状态。"""
    from agent.runtime import get_runtime
    return get_runtime().state(str(thread_id))


@app.post("/api/research/{thread_id}/runs", status_code=202)
def start_research(thread_id: UUID, request: ResearchRunRequest):
    """启动研究或从人工确认处继续。"""
    from agent.runtime import get_runtime
    if (request.input is None) == (request.resume is None):
        raise HTTPException(status_code=400, detail="请提供研究输入或确认内容。")
    try:
        run_id = get_runtime().start(str(thread_id), request.model_dump(mode="json"))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if request.input is not None and request.session_id is not None:
        session_id = str(request.session_id)
        previous = load_session(session_id) or {}
        messages = request.input.get("messages", [])
        question = next((item.get("content") for item in messages
                         if isinstance(item, dict) and item.get("type") == "human"), "")
        title = question.strip()[:120] if isinstance(question, str) else ""
        save_session(session_id, title or "研究会话", {
            "messages": messages,
            "activities": previous.get("activities", {}),
            "document": request.document,
            "pending": {"thread_id": str(thread_id), "trace": {"rounds": [], "finalized": False}},
        })
    return {"run_id": run_id}


@app.post("/api/research/{thread_id}/stop")
def stop_research(thread_id: UUID):
    from agent.runtime import get_runtime
    return {"stopping": get_runtime().stop(str(thread_id))}


@app.get("/api/research/runs/{run_id}/events")
async def research_events(run_id: UUID, request: Request, after: int = 0):
    """按持久化序号重放事件；断开连接不停止后台研究。"""
    from agent.runtime import get_runtime
    runtime = await run_in_threadpool(get_runtime)
    run_id = str(run_id)
    if await run_in_threadpool(runtime.get_run, run_id) is None:
        raise HTTPException(status_code=404, detail="研究运行不存在。")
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
def get_sessions():
    """列出本地已完成的研究会话。"""
    return list_sessions()


@app.get("/api/sessions/{session_id}")
def get_session(session_id: UUID):
    """读取会话消息和研究轨迹。"""
    session = load_session(str(session_id))
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在。")
    return session


@app.put("/api/sessions/{session_id}")
def put_session(session_id: UUID, snapshot: SessionSnapshot):
    """保存一次已完成的研究。"""
    try:
        save_session(str(session_id), snapshot.title, snapshot.model_dump(exclude={"title"}))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"id": str(session_id)}


@app.delete("/api/sessions/{session_id}", status_code=204)
def remove_session(session_id: UUID):
    """删除已保存的研究记录。"""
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
def upload_document(document: DocumentUpload):
    """接收 Markdown 文本并创建向量索引。"""
    if not document.name.lower().endswith((".md", ".txt")):
        raise HTTPException(status_code=400, detail="请上传 Markdown 或文本文件。")
    try:
        document_id, chunk_count = index_document(document.name, document.content)
    except DocumentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"document_id": document_id, "name": document.name, "chunk_count": chunk_count}


@app.post("/api/documents/pdf", status_code=201)
async def upload_pdf(file: UploadFile):
    """接收 PDF，提取每页文字并创建向量索引。"""
    name = file.filename or ""
    if not name.lower().endswith(".pdf") or len(name) > 255:
        raise HTTPException(status_code=400, detail="请选择 PDF 文件。")
    try:
        data = await file.read(MAX_PDF_BYTES + 1)
        document_id, chunk_count = await run_in_threadpool(index_pdf_document, name, data)
    except DocumentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await file.close()
    return {"document_id": document_id, "name": name, "chunk_count": chunk_count}


@app.get("/api/documents/{document_id}/chunks/{chunk_id}", response_class=PlainTextResponse)
def read_document_chunk(document_id: str, chunk_id: int):
    """查看报告引用的原文片段。"""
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
