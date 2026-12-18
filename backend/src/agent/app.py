# mypy: disable - error - code = "no-untyped-def,misc"
import pathlib
from fastapi import FastAPI, HTTPException, Response, UploadFile
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from starlette.concurrency import run_in_threadpool
from agent.rag import DocumentError, MAX_PDF_BYTES, get_document, index_document, index_pdf_document

# 创建 FastAPI 应用
app = FastAPI()


class DocumentUpload(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1, max_length=100_000)


@app.post("/api/documents", status_code=201)
def upload_document(document: DocumentUpload):
    """接收 Markdown 文本并创建临时向量索引。"""
    if not document.name.lower().endswith((".md", ".txt")):
        raise HTTPException(status_code=400, detail="请上传 Markdown 或文本文件。")
    try:
        document_id, chunk_count = index_document(document.name, document.content)
    except DocumentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"document_id": document_id, "name": document.name, "chunk_count": chunk_count}


@app.post("/api/documents/pdf", status_code=201)
async def upload_pdf(file: UploadFile):
    """接收 PDF，提取每页文字并创建临时向量索引。"""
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
