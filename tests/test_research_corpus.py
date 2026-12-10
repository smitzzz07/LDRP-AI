from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from rag import answering, retriever
from rag.build_knowledge_base import build_pdf_chunks
from rag.fees import research_mca_tuition
from rag.research_pdf import RESEARCH_TITLES, research_chunks
from rag.retrieval_index import CorpusCatalog


class ResearchCorpusTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        raw = Path(__file__).resolve().parents[1] / "data" / "raw"
        rows = []
        for name in RESEARCH_TITLES:
            chunks, _ = research_chunks(raw / name, len(rows))
            rows.extend(chunks)
        cls.snapshot = SimpleNamespace(chunks=rows, catalog=CorpusCatalog(rows), version=(1,))

    def test_table_values_and_provisional_status_stay_with_the_source_page(self):
        answer, sources = research_mca_tuition(self.snapshot, 2026)
        self.assertIn("₹1,01,000", answer)
        self.assertIn("₹50,500 per semester", answer)
        self.assertIn("provisional", answer)
        self.assertEqual(sources[0]["page"], 4)
        self.assertIsNone(research_mca_tuition(self.snapshot, 2027))

    def test_dated_intake_uses_the_matching_branch_and_provisional_table(self):
        question = "What is the provisional 2026-27 Computer Engineering intake at LDRP?"
        with patch.object(retriever, "embeddings_ready", return_value=False):
            rows = retriever.research_evidence(question, self.snapshot)
        answer, sources = retriever.research_answer(question, rows)
        self.assertIn("intake: 203", answer)
        self.assertIn("provisional", answer)
        self.assertNotIn("Computer 180", answer)
        self.assertNotIn("intake: 68", answer)
        self.assertEqual(sources[0]["page"], 3)

    async def test_campus_acronym_uses_research_without_web_or_warm_model(self):
        service = answering.AnswerService(None)
        self.addCleanup(service.close)
        service.warming = True
        with (
            patch.object(answering, "_snapshot", return_value=self.snapshot),
            patch.object(retriever, "embeddings_ready", return_value=False),
            patch.object(service, "_search", new=AsyncMock(side_effect=AssertionError("Unexpected web search"))),
            patch.object(answering, "stream_answer", side_effect=AssertionError("Unexpected provider call")),
        ):
            events = [event async for event in service.events(1, "How many cadets are in the NCC Army Wing?")]
        self.assertEqual([kind for kind, _ in events], ["progress", "result"])
        self.assertIn("50 cadets", events[-1][1]["answer"])
        sources = events[-1][1]["sources"]
        self.assertEqual(sources[0]["source"], "LDRP_Sports_NCC_NSS_Campus_Activities.pdf")
        self.assertEqual(sources[0]["page"], 3)

    async def test_mca_subject_lists_stay_with_the_requested_semester(self):
        syllabus_path = Path(__file__).resolve().parents[1] / "data" / "raw" / "mca_syllabus.pdf"
        with redirect_stdout(StringIO()):
            syllabus, _ = build_pdf_chunks(syllabus_path, len(self.snapshot.chunks))
        chunks = self.snapshot.chunks + syllabus
        snapshot = SimpleNamespace(
            chunks=chunks,
            catalog=CorpusCatalog(chunks),
            by_source={syllabus_path.name: range(len(self.snapshot.chunks), len(chunks))},
            version=(1,),
        )
        service = answering.AnswerService(None, generation_available=False)
        self.addCleanup(service.close)
        history = ()
        with (
            patch.object(answering, "_snapshot", return_value=snapshot),
            patch.object(service, "_research", side_effect=AssertionError("Unexpected generic research search")),
        ):
            for semester, page, count, subject in [
                (3, 2, 10, "Software Testing & Quality Assurance"),
                (2, 2, 12, "Next Generation Application Development"),
                (1, 1, 6, "Advanced Database Management Systems"),
                (4, 3, 1, "Industry Project"),
            ]:
                question = f"mca sem {semester} subjects"
                with self.subTest(question=question):
                    events = [event async for event in service.events(1, question, history=history)]
                    result = events[-1][1]
                    answer = result["answer"]
                    self.assertIn(subject, answer)
                    self.assertEqual(answer.count(f"**MCA-{semester}"), count)
                    self.assertEqual(answer.count("**MCA-"), count)
                    self.assertEqual(
                        [(source["source"], source["page"]) for source in result["sources"]],
                        [(syllabus_path.name, page)],
                    )
                    history += (("user", question), ("assistant", answer))
