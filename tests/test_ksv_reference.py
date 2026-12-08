import unittest
from unittest.mock import patch

from rag.answering import AnswerService
from rag.ksv_reference import ksv_reference


class KsvReferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_reviewed_ksv_pages_are_cited_without_a_live_crawl(self):
        service = AnswerService(None, generation_available=False)
        self.addCleanup(service.close)
        examples = (
            ("Tell me about KSV University", "May 2007", "/university"),
            ("KSV contact number", "079 2324 4690", "/contact-us"),
            ("How long is the KSV MCA course?", "two-year", "?pg=24"),
            ("KSV syllabus", "syllabus directory", "/syllabus"),
            ("Where can I check KSV results?", "official KSV examination results", "/examination-results"),
            ("KSV exam timetable", "official KSV examination schedule", "/exam-schedule-new"),
        )
        with patch.object(service, "_knowledge_snapshot", side_effect=AssertionError("Unexpected retrieval")):
            for question, excerpt, url_end in examples:
                with self.subTest(question=question):
                    events = [event async for event in service.events(1, question)]
                    result = events[-1][1]
                    self.assertIn(excerpt, result["answer"])
                    self.assertTrue(result["sources"][0]["url"].endswith(url_end))
                    self.assertFalse(result["needs_web_search"])

    def test_other_institutions_and_time_sensitive_facts_use_regular_routing(self):
        for question in ("LDRP contact number", "KSV MCA sem 2 subjects", "KSV MCA fees for 2026",
                         "What are the current KSV exam dates?", "Search online for the KSV contact number"):
            with self.subTest(question=question):
                self.assertIsNone(ksv_reference(question))
