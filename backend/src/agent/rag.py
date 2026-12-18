"""文档分段、百炼向量化与内存 FAISS 索引。"""

import io
import os
import threading
import time
from dataclasses import dataclass
from http import HTTPStatus
from uuid import uuid4

import faiss
import numpy as np
from dashscope import TextEmbedding
from pypdf import PdfReader

MAX_DOCUMENT_CHARS = 100_000
MAX_DOCUMENTS = 20
DOCUMENT_TTL_SECONDS = 24 * 60 * 60
EMBEDDING_BATCH_SIZE = 10
MAX_PDF_BYTES = 5 * 1024 * 1024
MAX_PDF_PAGES = 100


class DocumentError(ValueError):
    """文档或向量化请求无法处理。"""


@dataclass
class DocumentIndex:
    name: str
    chunks: list[str]
    pages: list[int | None]
    index: object
    created_at: float


_documents: dict[str, DocumentIndex] = {}
_lock = threading.Lock()


def split_markdown(text: str, size: int = 800, overlap: int = 100) -> list[str]:
    """优先在段落或换行处分段，保持相邻段的上下文重叠。"""
    if not text.strip():
        raise DocumentError("文档没有可读取的内容。")
    if len(text) > MAX_DOCUMENT_CHARS:
        raise DocumentError(f"文档不能超过 {MAX_DOCUMENT_CHARS} 个字符。")
    chunks = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = text.rfind("\n", start + size // 2, end)
            if boundary > start:
                end = boundary + 1
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end == len(text):
            break
        start = max(start + 1, end - overlap)
    return chunks


def embed_texts(texts: list[str], text_type: str) -> np.ndarray:
    """调用百炼并按原始文本顺序返回归一化向量。"""
    api_key = os.getenv("DASHSCOPE_API_KEY")
    if not api_key:
        raise DocumentError("请先在 backend/.env 中配置 DASHSCOPE_API_KEY。")
    vectors = []
    for start in range(0, len(texts), EMBEDDING_BATCH_SIZE):
        batch = texts[start:start + EMBEDDING_BATCH_SIZE]
        try:
            response = TextEmbedding.call(
                model="text-embedding-v4", input=batch, text_type=text_type, api_key=api_key
            )
        except Exception as exc:
            raise DocumentError("无法连接百炼向量服务，请检查网络后重试。") from exc
        if response.status_code != HTTPStatus.OK:
            raise DocumentError(f"百炼向量化失败（{response.code}），请检查模型权限与额度。")
        items = response.output["embeddings"]
        ordered = sorted(items, key=lambda item: item["text_index"])
        if [item["text_index"] for item in ordered] != list(range(len(batch))):
            raise DocumentError("百炼返回的向量数量与文档片段不一致。")
        vectors.extend(item["embedding"] for item in ordered)
    try:
        matrix = np.asarray(vectors, dtype=np.float32)
    except (TypeError, ValueError) as exc:
        raise DocumentError("百炼返回了无效向量。") from exc
    if matrix.ndim != 2 or matrix.shape[0] != len(texts) or not np.isfinite(matrix).all():
        raise DocumentError("百炼返回了无效向量。")
    if np.any(np.linalg.norm(matrix, axis=1) == 0):
        raise DocumentError("百炼返回了空向量。")
    faiss.normalize_L2(matrix)
    return matrix


def index_document(name: str, text: str) -> tuple[str, int]:
    """将文档放入内存索引，失败时不保留半成品。"""
    chunks = split_markdown(text)
    return _index_chunks(name, chunks, [None] * len(chunks))


def index_pdf_document(name: str, data: bytes) -> tuple[str, int]:
    """按 PDF 页提取文字并保存页码，不包含图片 OCR。"""
    if not data or len(data) > MAX_PDF_BYTES:
        raise DocumentError("PDF 不能为空，且不能超过 5 MB。")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise DocumentError("暂不支持加密的 PDF，请先使用未加密版本。")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise DocumentError(f"PDF 不能超过 {MAX_PDF_PAGES} 页。")
        chunks: list[str] = []
        pages: list[int | None] = []
        total_chars = 0
        for page_number, page in enumerate(reader.pages, start=1):
            text = page.extract_text() or ""
            total_chars += len(text)
            if total_chars > MAX_DOCUMENT_CHARS:
                raise DocumentError(f"PDF 提取的文本不能超过 {MAX_DOCUMENT_CHARS} 个字符。")
            if not text.strip():
                continue
            page_chunks = split_markdown(text)
            chunks.extend(page_chunks)
            pages.extend([page_number] * len(page_chunks))
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError("无法解析 PDF，请检查文件是否完整。") from exc
    if not chunks:
        raise DocumentError("PDF 未提取到文字；扫描件和图片暂不支持 OCR。")
    return _index_chunks(name, chunks, pages)


def _index_chunks(name: str, chunks: list[str], pages: list[int | None]) -> tuple[str, int]:
    """对片段建索引，并让每个向量对应原文及页码。"""
    vectors = embed_texts(chunks, "document")
    index = faiss.IndexFlatIP(vectors.shape[1])
    index.add(vectors)
    document_id = uuid4().hex
    with _lock:
        now = time.time()
        expired = [key for key, value in _documents.items() if now - value.created_at > DOCUMENT_TTL_SECONDS]
        for key in expired:
            del _documents[key]
        if len(_documents) >= MAX_DOCUMENTS:
            raise DocumentError("本地文档索引已满，请稍后再试或重启后端。")
        _documents[document_id] = DocumentIndex(name, chunks, pages, index, now)
    return document_id, len(chunks)


def get_document(document_id: str) -> DocumentIndex:
    with _lock:
        document = _documents.get(document_id)
        if document and time.time() - document.created_at <= DOCUMENT_TTL_SECONDS:
            return document
    raise DocumentError("文档不存在或已过期，请重新上传。")


def search_document(document_id: str, query: str, limit: int = 4) -> list[tuple[int, str]]:
    document = get_document(document_id)
    vector = embed_texts([query], "query")
    if vector.shape[1] != document.index.d:
        raise DocumentError("查询向量与文档索引维度不一致，请重新上传文档。")
    _, indices = document.index.search(vector, min(limit, len(document.chunks)))
    return [(int(index), document.chunks[int(index)]) for index in indices[0] if index >= 0]
