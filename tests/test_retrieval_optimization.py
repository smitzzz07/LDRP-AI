import concurrent.futures
import time
import unittest
from dataclasses import replace
from unittest.mock import patch

import faiss
import numpy as np

from rag import embedding_model, retriever
from rag.knowledge_evidence import Gap
from rag.retrieval_cache import RetrievalCache


class RetrievalCacheTests(unittest.TestCase):
    def test_expiry_and_capacity(self):
        cache = RetrievalCache("fixture", 2, 3)
        with patch("rag.retrieval_cache.monotonic", return_value=10) as clock:
            cache.compute("first", lambda: 1)
            cache.compute("second", lambda: 2)
            self.assertEqual(cache.compute("first", lambda: 0), 1)
            cache.compute("third", lambda: 3)
            self.assertEqual(cache.compute("second", lambda: 20), 20)
            clock.return_value = 14
            self.assertEqual(cache.compute("second", lambda: 22), 22)

    def test_coalescing_and_failure_recovery(self):
        cache = RetrievalCache("fixture", 4, 30)
        calls = []

        def build():
            calls.append(1)
            time.sleep(.02)
            return 42

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(list(pool.map(lambda _: cache.compute("shared", build), range(12))), [42] * 12)
        self.assertEqual(calls, [1])
        with self.assertRaises(ValueError):
            cache.compute("failure", lambda: int("invalid"))
        self.assertEqual(cache.compute("failure", lambda: 12), 12)

    def test_normalized_public_embeddings_and_private_bypass(self):
        cache = RetrievalCache("fixture", 4, 30)
        with (patch.object(embedding_model, "_queries", cache),
              patch.object(embedding_model, "encode_texts", side_effect=lambda _: np.ones((1, 3), dtype="float32")) as encode):
            first = embedding_model.encode_query("MCA  Fees")
            second = embedding_model.encode_query("mca fees")
            self.assertIs(first, second)
            self.assertFalse(first.flags.writeable)
            embedding_model.encode_query("My marks")
            embedding_model.encode_query("My marks")
        self.assertEqual(encode.call_count, 3)


class RetrievalPlanTests(unittest.TestCase):
    def setUp(self):
        index = faiss.IndexFlatL2(3)
        index.add(np.ones((1, 3), dtype="float32"))
        row = {"text": "MCA-41 Industry Project 24 credits.", "chunk_id": 5,
               "metadata": {"source": "mca_syllabus.pdf", "page": 3}}
        self.knowledge = retriever.KnowledgeBase((1,), index, [row], {"mca_syllabus.pdf": [0]})

    def test_plan_reuse_preserves_question_and_citations(self):
        cache = RetrievalCache("fixture", 4, 30)
        with (patch.object(retriever, "_plans", cache),
              patch.object(retriever, "_find_institutional_rows", wraps=retriever._find_institutional_rows) as find,
              patch.object(retriever, "encode_query", side_effect=AssertionError("Exact syllabus rows need no embedding"))):
            first = retriever.prepare_institutional("What is MCA-41?", self.knowledge)
            again = retriever.prepare_institutional("WHAT IS MCA-41?", self.knowledge)
            self.assertEqual(again["sources"], first["sources"])
            self.assertIn("Question: WHAT IS MCA-41?", again["prompt"])
            self.assertEqual(again["sources"][0]["page"], 3)
            self.assertEqual(find.call_count, 1)
            retriever.prepare_institutional("What is MCA-41?", replace(self.knowledge, version=(2,)))
            self.assertEqual(find.call_count, 2)

    def test_scope_index_keeps_legacy_candidates_for_evidence_check(self):
        rows = [
            {"text": "MCA tuition fee for 2025 admissions is Rs. 99,000 per year.", "metadata": {}},
            {"text": "MBA tuition fee per year.", "metadata": {}},
            {"text": "MCA academic syllabus.", "metadata": {}},
        ]
        catalog = retriever.CorpusCatalog(rows)
        self.assertEqual(catalog.scoped(Gap("fees", course="MCA", year=2025), verified_only=False), [0])

    def test_keyword_postings_recover_evidence_when_vector_coverage_is_weak(self):
        index = faiss.IndexFlatL2(3)
        index.add(np.array([[1., 0., 0.], [1., .5, 0.]], dtype="float32"))
        chunks = [
            {"chunk_id": 1, "text": "The library has reading rooms.", "metadata": {"source": "library"}},
            {"chunk_id": 2, "text": "MBA admission procedure requires registration.", "metadata": {"source": "admissions"}},
        ]
        snapshot = retriever.KnowledgeBase((1,), index, chunks, {"library": [0], "admissions": [1]})
        with patch.object(retriever, "CANDIDATE_K", 1):
            selected = retriever.retrieve("MBA admission procedure", snapshot, np.array([[1., 0., 0.]], dtype="float32"), "ldrp")
        self.assertEqual(selected[0]["chunk_id"], 2)

    def test_private_pdf_search_uses_owner_and_its_own_encoder_path(self):
        from rag import pdf_chat

        data = {"owner": 7, "expires": time.monotonic() + 300,
                "index": self.knowledge.index, "chunks": [{"text": "Private PDF", "page": 1}]}
        with (patch.dict(pdf_chat._documents, {"privacy-fixture": data}, clear=True),
              patch.object(pdf_chat, "encode_texts", return_value=np.ones((1, 3), dtype="float32")) as encode,
              patch.object(embedding_model, "encode_query", side_effect=AssertionError("Public embedding cache used for private PDF"))):
            with self.assertRaises(pdf_chat.PDFUnavailable):
                pdf_chat.search_uploaded_pdf("privacy-fixture", "What is this?", 8)
            answer = pdf_chat.search_uploaded_pdf("privacy-fixture", "What is this?", 7)
            self.assertEqual(answer[0]["text"], "Private PDF")
            encode.assert_called_once()
