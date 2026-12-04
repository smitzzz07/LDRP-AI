import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from rag import answering, fees


FAQ_SOURCE = {"title": "LDRP MCA FAQ", "url": fees.MCA_FAQ, "source_type": "website"}
ACPC_SOURCE = {"title": "ACPC fee notice", "url": "https://gujacpc.admissions.nic.in/mba-mca/"}
PAST_FEE = ("What is the fee structure for an MCA course at LDRP? 2025 fee structure* "
            "Rs. 99,000/- Per Year. (* subject to change for 2026 admissions.)")


class FeeEvidenceTests(unittest.TestCase):
    def test_year_and_unit_are_tied_to_the_published_amount(self):
        records = fees.fee_records(PAST_FEE, FAQ_SOURCE)
        self.assertEqual(len(records), 1)
        self.assertEqual((records[0].year, records[0].amount, records[0].unit), (2025, 99000, "year"))
        self.assertIsNone(fees.exact_fee(records, 2026))

    def test_rejects_other_courses_ceilings_and_untrusted_sources(self):
        exact = "LDRP MCA tuition fee for academic year 2026–27: Rs. 51,000 per semester."
        self.assertEqual(fees.fee_records(exact, ACPC_SOURCE)[0].unit, "semester")
        self.assertFalse(fees.fee_records(exact + " This is a proposed ceiling.", ACPC_SOURCE))
        self.assertFalse(fees.fee_records(exact.replace("LDRP MCA", "LDRP BTech"), ACPC_SOURCE))
        self.assertFalse(fees.fee_records("LDRP information. " + exact.replace("LDRP MCA", "Other College MCA"), ACPC_SOURCE))
        self.assertFalse(fees.fee_records(exact, {"url": "https://ldrp.ac.in.example.org/"}))

    def test_conflicting_official_figures_do_not_create_a_verified_amount(self):
        text = "LDRP MCA tuition fee for academic year 2026–27: Rs. 51,000 per semester."
        records = fees.fee_records(text, ACPC_SOURCE) + fees.fee_records(text.replace("51,000", "52,000"), FAQ_SOURCE)
        self.assertIsNone(fees.exact_fee(records, 2026))


class FeeRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.service = answering.AnswerService(None)
        self.addCleanup(self.service.close)

    async def test_typo_uses_requested_year_and_cites_official_faq(self):
        knowledge = SimpleNamespace(chunks=[{"text": PAST_FEE, "metadata": FAQ_SOURCE}])
        with (
            patch.object(answering, "_snapshot", return_value=knowledge),
            patch.object(self.service, "_search", side_effect=AssertionError("The local FAQ covers 2025")),
        ):
            events = [event async for event in self.service.events(1, "mca fess 2025")]
        result = events[-1][1]
        self.assertIn("₹99,000 per year", result["answer"])
        self.assertIn("2025 admissions", result["answer"])
        self.assertEqual(result["sources"], [FAQ_SOURCE])

    async def test_missing_current_fee_returns_direct_answer_without_provider(self):
        kb = SimpleNamespace(chunks=[{"text": PAST_FEE, "metadata": FAQ_SOURCE}])
        with (
            patch.object(answering, "_snapshot", return_value=kb),
            patch.object(answering, "fee_year", return_value=(2026, False)),
            patch.object(self.service, "_search", new_callable=AsyncMock, return_value=None) as search,
            patch.object(self.service, "_read_fee_page", new_callable=AsyncMock, return_value=[]),
            patch.object(answering, "stream_answer", side_effect=AssertionError("Fee lookup should not call an LLM")),
        ):
            events = [event async for event in self.service.events(1, "MCA fees in LDRP")]
        result = events[-1][1]
        self.assertEqual(result["answer"], fees.UNKNOWN_CURRENT_FEE)
        self.assertEqual(result["sources"][0]["url"], fees.MCA_FAQ)
        search.assert_awaited_once()

    async def test_search_snippets_are_not_authoritative_fee_records(self):
        local = SimpleNamespace(chunks=[])
        fake_search = [{**ACPC_SOURCE, "snippet": "LDRP MCA tuition fee for academic year 2026–27: Rs. 51,000 per semester."}]
        with (
            patch.object(answering, "_snapshot", return_value=local),
            patch.object(self.service, "_search", new_callable=AsyncMock, return_value=fake_search),
            patch.object(self.service, "_read_fee_page", new_callable=AsyncMock, return_value=[]) as fetch,
        ):
            events = [event async for event in self.service.events(1, "MCA fees in LDRP for 2026–27")]
        self.assertIn("couldn't verify the exact fee for 2026–27", events[-1][1]["answer"])
        fetch.assert_any_await(ACPC_SOURCE["url"])

    async def test_verified_official_notice_answers_directly(self):
        notice = "LDRP MCA tuition fee for academic year 2026–27: Rs. 51,000 per semester."

        async def read(url):
            return fees.fee_records(notice, ACPC_SOURCE) if url == ACPC_SOURCE["url"] else []

        with (
            patch.object(answering, "_snapshot", return_value=SimpleNamespace(chunks=[])),
            patch.object(self.service, "_search", new_callable=AsyncMock, return_value=[ACPC_SOURCE]),
            patch.object(self.service, "_read_fee_page", side_effect=read),
            patch.object(answering, "stream_answer", side_effect=AssertionError("Fee lookup should not call an LLM")),
        ):
            events = [event async for event in self.service.events(1, "MCA fees in LDRP for 2026–27")]
        self.assertEqual(events[-1][1]["sources"], [ACPC_SOURCE])
        self.assertIn("₹51,000 per semester", events[-1][1]["answer"])
