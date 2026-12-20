import importlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from agent import rag

graph_module = importlib.import_module("agent.graph")
app_module = importlib.import_module("agent.app")


class DocumentTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"WORKBENCH_DATA_DIR": folder}))

    def test_split_overlaps_and_rejects_invalid_input(self):
        chunks = rag.split_markdown("a" * 1000)
        self.assertEqual(chunks[0][-100:], chunks[1][:100])
        with self.assertRaises(rag.DocumentError):
            rag.split_markdown("   ")
        with self.assertRaises(rag.DocumentError):
            rag.split_markdown("a" * (rag.MAX_DOCUMENT_CHARS + 1))

    def test_index_and_search_with_faiss(self):
        vectors = [np.array([[1, 0], [0, 1]], dtype="float32"), np.array([[0, 1]], dtype="float32")]
        with patch.object(rag, "split_markdown", return_value=["first", "second"]), patch.object(rag, "embed_texts", side_effect=vectors) as embed:
            document_id, count = rag.index_document("example.md", "content")
            results = rag.search_document(document_id, "question", limit=1)
        self.assertEqual(count, 2)
        self.assertEqual(results, [(1, "second")])
        self.assertEqual(embed.call_args_list[0].args[1], "document")
        self.assertEqual(embed.call_args_list[1].args[1], "query")

    def test_embedding_reorders_and_checks_response(self):
        response = SimpleNamespace(status_code=200, output={"embeddings": [
            {"text_index": 1, "embedding": [0, 1]},
            {"text_index": 0, "embedding": [1, 0]},
        ]})
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test"}), patch.object(rag.TextEmbedding, "call", return_value=response):
            result = rag.embed_texts(["first", "second"], "document")
        np.testing.assert_array_equal(result, [[1, 0], [0, 1]])

    def test_document_survives_new_process(self):
        with patch.object(rag, "embed_texts", return_value=np.array([[1, 0]], dtype="float32")):
            document_id, _ = rag.index_document("example.md", "persistent evidence")
        script = (
            "import sys; from agent.rag import get_document; "
            "d=get_document(sys.argv[1]); print(d.name, d.chunks[0], d.index.ntotal)"
        )
        result = subprocess.run(
            [sys.executable, "-c", script, document_id], check=True,
            capture_output=True, text=True, env=os.environ.copy(),
        )
        self.assertIn("example.md persistent evidence 1", result.stdout)

    def test_session_round_trip_and_missing(self):
        client = TestClient(app_module.app)
        session_id = "04fe7b5a-f4bc-4673-bf53-6f611ee2699a"
        snapshot = {"title": "research", "messages": [{"type": "human", "content": "question"}], "activities": {"m": {"rounds": []}}, "document": None}
        self.assertEqual(client.put(f"/api/sessions/{session_id}", json=snapshot).status_code, 200)
        self.assertEqual(client.get("/api/sessions").json()[0]["id"], session_id)
        self.assertEqual(client.get(f"/api/sessions/{session_id}").json()["messages"], snapshot["messages"])
        self.assertEqual(client.delete(f"/api/sessions/{session_id}").status_code, 204)
        self.assertEqual(client.get(f"/api/sessions/{session_id}").status_code, 404)
        self.assertEqual(client.get("/api/sessions/00000000-0000-4000-8000-000000000000").status_code, 404)

    def test_document_routes_and_retrieve_citations(self):
        client = TestClient(app_module.app)
        with patch.object(rag, "embed_texts", side_effect=[np.array([[1, 0]], dtype="float32"), np.array([[1, 0]], dtype="float32")]):
            response = client.post("/api/documents", json={"name": "notes.md", "content": "Research source."})
            self.assertEqual(response.status_code, 201)
            document_id = response.json()["document_id"]
            result = graph_module.retrieve_document({"document_id": document_id, "messages": [HumanMessage(content="research")]})
        source = result["sources_gathered"][0]
        self.assertIn(source["short_url"], result["web_research_result"][0])
        self.assertEqual(client.get(source["value"]).text, "Research source.")
        self.assertEqual(client.get(f"/api/documents/{document_id}/chunks/-1").status_code, 404)
        self.assertEqual(client.post("/api/documents", json={"name": "notes.pdf", "content": "text"}).status_code, 400)
        self.assertEqual(graph_module.retrieve_document({"document_id": None}), {})

    @staticmethod
    def make_pdf(texts):
        writer = PdfWriter()
        for text in texts:
            page = writer.add_blank_page(width=300, height=300)
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({
                    NameObject("/F1"): DictionaryObject({
                        NameObject("/Type"): NameObject("/Font"),
                        NameObject("/Subtype"): NameObject("/Type1"),
                        NameObject("/BaseFont"): NameObject("/Helvetica"),
                    })
                })
            })
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf 20 260 Td ({text}) Tj ET".encode("ascii"))
            page[NameObject("/Contents")] = writer._add_object(stream)
        buffer = io.BytesIO()
        writer.write(buffer)
        return buffer.getvalue()

    def test_pdf_upload_retrieval_and_page_citation(self):
        client = TestClient(app_module.app)
        pdf = self.make_pdf(["First page about libraries", "Second page about solar panels"])
        with patch.object(rag, "embed_texts", side_effect=[
            np.array([[1, 0], [0, 1]], dtype="float32"),
            np.array([[0, 1]], dtype="float32"),
        ]):
            uploaded = client.post("/api/documents/pdf", files={"file": ("sample.pdf", pdf, "application/pdf")})
            self.assertEqual(uploaded.status_code, 201)
            document_id = uploaded.json()["document_id"]
            result = graph_module.retrieve_document({
                "document_id": document_id,
                "messages": [HumanMessage(content="solar panels")],
            })
        source = result["sources_gathered"][0]
        self.assertIn("第 2 页", source["label"])
        self.assertIn("Second page about solar panels", client.get(source["value"]).text)

    def test_pdf_rejects_invalid_scanned_and_wrong_extension(self):
        client = TestClient(app_module.app)
        invalid = client.post("/api/documents/pdf", files={"file": ("bad.pdf", b"not a pdf", "application/pdf")})
        self.assertEqual(invalid.status_code, 400)
        blank = PdfWriter()
        blank.add_blank_page(width=200, height=200)
        buffer = io.BytesIO()
        blank.write(buffer)
        scanned = client.post("/api/documents/pdf", files={"file": ("blank.pdf", buffer.getvalue(), "application/pdf")})
        self.assertEqual(scanned.status_code, 400)
        self.assertIn("OCR", scanned.json()["detail"])
        wrong = client.post("/api/documents/pdf", files={"file": ("wrong.txt", buffer.getvalue(), "application/pdf")})
        self.assertEqual(wrong.status_code, 400)

    def test_document_evidence_survives_pause(self):
        from test_research_runs import ResearchRunTests
        from agent.tools_and_schemas import Reflection, SearchQueryList
        from langgraph.types import Command

        harness = ResearchRunTests("test_new_run_keeps_chat_and_resets_search_state")
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        harness.planner.invoke.return_value = SearchQueryList(query=["web"], rationale="test")
        harness.model.invoke.side_effect = None
        harness.model.invoke.return_value = AIMessage(
            content="[document](https://vertexaisearch.cloud.google.com/id/doc-0)"
        )
        harness.reflector.invoke.side_effect = [
            Reflection(is_sufficient=False, knowledge_gap="gap", follow_up_queries=["follow"]),
            Reflection(is_sufficient=True, knowledge_gap="", follow_up_queries=[]),
        ]
        with patch.object(graph_module, "get_document", return_value=SimpleNamespace(pages=[None])), patch.object(graph_module, "search_document", return_value=[(0, "document evidence")]) as search:
            paused = harness.graph.invoke({"messages": [HumanMessage(content="question")], "document_id": "doc", "max_research_loops": 2}, harness.config)
            self.assertIn("__interrupt__", paused)
            completed = harness.graph.invoke(Command(resume={"follow_up_queries": ["edited"]}), harness.config)
        search.assert_called_once_with("doc", "question")
        self.assertEqual(completed["search_query"], ["web", "edited"])
        self.assertTrue(any("document evidence" in text for text in completed["web_research_result"]))
        self.assertTrue(any(source["value"] == "/api/documents/doc/chunks/0" for source in completed["sources_used"]))

    def test_unreferenced_document_is_listed_without_claiming_model_cited_it(self):
        state = {
            "messages": [HumanMessage(content="question")],
            "web_research_result": ["text"],
            "sources_gathered": [{
                "label": "document excerpt",
                "short_url": "https://vertexaisearch.cloud.google.com/id/doc-0",
                "value": "/api/documents/doc/chunks/0",
            }],
        }
        model = Mock()
        model.invoke.return_value = AIMessage(content="Report without citations")
        with patch.object(graph_module, "create_research_model", return_value=model):
            result = graph_module.finalize_answer(state, {})
        self.assertIn("/api/documents/doc/chunks/0", result["messages"][0].content)
        self.assertIn("供核对", result["messages"][0].content)
        self.assertEqual(result["sources_used"], [])
