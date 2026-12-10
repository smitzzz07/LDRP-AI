import asyncio
import json
import os
import tempfile
import unittest
from contextlib import aclosing
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from rag import answering, llm
from rag.conversation import prepare_message, query_route


class CacheAndRoutingTests(unittest.TestCase):
    def test_gemini_then_groq_provider_priority(self):
        with patch.dict(os.environ, {
            "GEMINI_API_KEY": "gemini-test",
            "GROQ_API_KEY": "groq-test",
            "OPENROUTER_API_KEY": "openrouter-test",
        }, clear=True):
            self.assertEqual(
                [provider.name for provider in llm.configured_providers()],
                ["gemini", "groq", "openrouter"],
            )

    def test_casual_and_substantive_messages_route_differently(self):
        _, greeting = prepare_message("hii!")
        self.assertEqual(greeting["answer"], "Hi! What can I do for you today?")
        self.assertEqual(prepare_message("Hi, explain Python lists"), ("explain Python lists", None))
        self.assertEqual(query_route("Explain Python lists"), "general")
        self.assertEqual(query_route("give me information about mca in ldrp"), "institutional")
        self.assertEqual(query_route("What is the latest Python release?"), "web")
        self.assertEqual(query_route("Who is prime minister of India?"), "web")

    def test_cache_expiration_and_capacity(self):
        cache = answering.ResponseCache(capacity=2, ttl=5)
        result = answering.result_data("Cached answer")
        with patch.object(answering, "monotonic", return_value=100) as clock:
            cache.put("first", result)
            cache.put("second", result)
            self.assertEqual(cache.get("first"), result)
            cache.put("third", result)
            self.assertIsNone(cache.get("second"))
            clock.return_value = 106
            self.assertIsNone(cache.get("first"))

    def test_snapshot_keeps_matching_index_and_chunks(self):
        import faiss
        import numpy as np

        from rag import retriever

        with tempfile.TemporaryDirectory() as directory:
            chunks = Path(directory) / "chunks.json"
            index = Path(directory) / "index.faiss"

            def write_index(value):
                store = faiss.IndexFlatL2(2)
                store.add(np.array([[value, 0]], dtype="float32"))
                faiss.write_index(store, str(index))

            with (
                patch.object(retriever, "CHUNKS_PATH", chunks),
                patch.object(retriever, "INDEX_PATH", index),
                patch.object(retriever, "_knowledge_base", None),
            ):
                chunks.write_text(json.dumps([{"text": "Old text", "metadata": {}}]))
                write_index(0)
                original = retriever.get_knowledge_base()
                chunks.write_text(json.dumps([{"text": "Published replacement", "metadata": {}}]))
                self.assertIs(retriever.get_knowledge_base(), original)
                write_index(1)
                stamp = index.stat().st_mtime_ns + 1_000_000_000
                os.utime(index, ns=(stamp, stamp))
                updated = retriever.get_knowledge_base()
                self.assertNotEqual(updated.version, original.version)
                self.assertEqual(updated.chunks[0]["text"], "Published replacement")


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_department_overview_bypasses_semantic_search_and_generation(self):
        service = answering.AnswerService(None, generation_available=False)
        self.addCleanup(service.close)
        with (
            patch.object(answering, "_snapshot", side_effect=AssertionError("Unexpected FAISS load")),
            patch.object(answering, "_web", side_effect=AssertionError("Unexpected web search")),
        ):
            events = [event async for event in service.events(1, "LDRP department information")]
        [(kind, result)] = events
        self.assertEqual(kind, "result")
        for name in ("Computer Engineering", "Civil Engineering", "MBA", "MCA"):
            self.assertIn(name, result["answer"])
        self.assertIn("https://ldrp.ac.in/computer-3/index.html", [item["url"] for item in result["sources"]])
        self.assertFalse(result["needs_web_search"])

    async def test_contact_typo_uses_official_campus_contact_and_keeps_scopes_distinct(self):
        service = answering.AnswerService(None, generation_available=False)
        self.addCleanup(service.close)
        with (
            patch.object(answering, "_snapshot", side_effect=AssertionError("Unexpected FAISS load")),
            patch.object(answering, "_web", side_effect=AssertionError("Unexpected web search")),
        ):
            events = [event async for event in service.events(1, "contect number of ldrp")]
            further = [event async for event in service.events(1, "What are the Computer Engineering fees at LDRP?")]
        self.assertIn("079 2324 1492", events[-1][1]["answer"])
        self.assertEqual(events[-1][1]["sources"][0]["url"], "https://ldrp.ac.in/")
        self.assertIn("couldn't verify", further[-1][1]["answer"])

    async def test_department_contacts_use_published_numbers_and_dated_extensions(self):
        service = answering.AnswerService(None)
        self.addCleanup(service.close)
        with (
            patch.object(answering, "_snapshot", side_effect=AssertionError("Contact lookup should be local")),
            patch.object(service, "_search", side_effect=AssertionError("Unexpected web lookup")),
        ):
            mca = [result async for _, result in service.events(1, "mca ldrp contect number")][-1]
            mba = [result async for _, result in service.events(1, "MBA contact number")][-1]
            cse = [result async for _, result in service.events(1, "CSE contact number at lfrp")][-1]
            all_branches = [result async for _, result in service.events(1, "LDRP all branch contacts")][-1]

        self.assertIn("9274750098", mca["answer"])
        self.assertIn("ldrpmca_admission@ldrp.ac.in", mca["answer"])
        self.assertIn("https://ldrp.ac.in/mca/index.html", [source.get("url") for source in mca["sources"]])
        self.assertIn("ext. 399", mba["answer"])
        self.assertIn("September 2025", mba["answer"])
        self.assertEqual(next(source for source in mba["sources"] if source["source_type"] == "pdf")["page"], 7)
        self.assertIn("Shared engineering admissions", cse["answer"])
        self.assertIn("7863085614", cse["answer"])
        self.assertNotIn("ext. 330", cse["answer"])
        for branch in ("MCA", "MBA", "Science and Humanities", "Information Technology", "Civil Engineering", "Mechanical Engineering"):
            self.assertIn(branch, all_branches["answer"])

    def test_contact_lookup_does_not_use_ldrp_for_another_institute(self):
        self.assertIsNone(answering.contact_directory("CSE contact number at IIT Bombay"))
        self.assertIsNone(answering.contact_directory("MCA LDRP intake number"))
        self.assertIn("Grievance", answering.contact_directory("LDRP complete contact directory")[0])
        self.assertNotIn("MBA", answering.contact_directory("contact directory for MCA")[0])

    async def test_official_prime_minister_answer_needs_no_provider(self):
        from rag.web_search import PM_PROFILE

        def response(request):
            self.assertEqual(str(request.url), PM_PROFILE)
            return httpx.Response(200, text="<p>Shri Narendra Modi was sworn-in as India’s Prime Minister in 2024.</p>",
                                  headers={"content-type": "text/html; charset=utf-8"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
            service = answering.AnswerService(client, generation_available=False)
            self.addCleanup(service.close)
            with patch.object(service, "_search", side_effect=AssertionError("Unexpected second lookup")):
                events = [event async for event in service.events(1, "who is prime minister of india")]
        self.assertEqual(events[-1][1]["answer"], "**Narendra Modi** is the Prime Minister of India.")
        self.assertEqual(events[-1][1]["sources"][0]["url"], PM_PROFILE)

    async def test_outside_questions_use_a_short_web_answer_or_browser_link(self):
        service = answering.AnswerService(None, generation_available=False)
        self.addCleanup(service.close)
        source = {"title": "Python", "url": "https://www.python.org/",
                  "snippet": "Python is a high-level programming language. More information is available on the site."}
        with patch.object(service, "_search", new_callable=AsyncMock, side_effect=[[source], []]) as search:
            answer = [value async for _, value in service.events(1, "What is Python?")][-1]
            missing = [value async for _, value in service.events(1, "Latest Python release")][-1]
            private = [value async for _, value in service.events(1, "What is my password?")][-1]
        self.assertEqual(answer["answer"], "Python is a high-level programming language. [1]")
        self.assertEqual(answer["sources"][0]["url"], source["url"])
        self.assertIn("q=Latest+Python+release", missing["search_link"]["url"])
        self.assertEqual(private["sources"], [])
        self.assertEqual(search.await_count, 2)

    async def test_explicit_and_stable_factual_questions_search_before_model_fallback(self):
        service = answering.AnswerService(None)
        self.addCleanup(service.close)
        source = {"title": "Python", "url": "https://www.python.org/",
                  "snippet": "Python is a high-level programming language."}

        async def provider(client, prompt, max_tokens):
            if source["url"] in prompt:
                yield "Python is a high-level programming language. [1]"
            else:
                self.assertIn("multiple common meanings", prompt)
                self.assertNotIn(source["url"], prompt)
                yield "A vector has magnitude and direction."

        with (
            patch.object(service, "_search", new_callable=AsyncMock, side_effect=[[{**source, "published": "2026-12-09"}], []]) as search,
            patch.object(answering, "stream_answer", provider),
        ):
            sourced = [value async for _, value in service.events(1, "Search online for what Python is")][-1]
            fallback = [value async for _, value in service.events(1, "Explain vectors")][-1]
        self.assertEqual(sourced["sources"][0]["url"], source["url"])
        self.assertEqual(search.await_count, 2)
        self.assertFalse(fallback["grounded"])
        self.assertIn("magnitude and direction", fallback["answer"])
        self.assertEqual(fallback["sources"], [])

    async def test_web_evidence_miss_uses_model_without_presenting_rejected_citations(self):
        service = answering.AnswerService(None)
        self.addCleanup(service.close)
        source = {"title": "Unrelated result", "url": "https://example.com/", "snippet": "A general introduction to databases."}

        async def provider(client, prompt, max_tokens):
            if source["url"] in prompt:
                yield "NO_LOCAL"
                yield "_EVIDENCE"
            else:
                yield "An index is a data structure that speeds up lookups."

        with (
            patch.object(service, "_search", new_callable=AsyncMock, return_value=[{**source, "published": "2026-12-09"}]),
            patch.object(answering, "stream_answer", provider),
        ):
            events = [event async for event in service.events(1, "Search online for what an index is in a database")]
        self.assertEqual([kind for kind, _ in events], ["progress", "progress", "result"])
        result = events[-1][1]
        self.assertIn("speeds up lookups", result["answer"])
        self.assertEqual(result["sources"], [])
        self.assertNotIn("search_link", result)

    async def test_institutional_index_failure_still_searches_official_site(self):
        service = answering.AnswerService(None, generation_available=False)
        self.addCleanup(service.close)
        source = {"title": "LDRP campus labs", "url": "https://ldrp.ac.in/mechanical/index.html",
                  "snippet": "The robotics lab at LDRP supports automation projects."}
        question = "What is the robotics lab at LDRP?"
        with (
            patch.object(service, "_knowledge_snapshot", side_effect=OSError("index unavailable")),
            patch.object(service, "_search", new_callable=AsyncMock, return_value=[source]) as search,
        ):
            result = [value async for _, value in service.events(1, question)][-1]
        search.assert_awaited_once_with(f"{question} site:ldrp.ac.in")
        self.assertEqual(result["sources"][0]["url"], source["url"])

    async def test_pdf_gap_searches_public_question_without_using_document_content(self):
        service = answering.AnswerService(object())
        self.addCleanup(service.close)
        python_source = {"title": "Python", "url": "https://www.python.org/",
                         "snippet": "Python is a high-level programming language."}

        async def provider(client, prompt, max_tokens):
            if "PDF excerpts" in prompt:
                yield "NO_LOCAL"
                yield "_EVIDENCE"
            else:
                self.assertNotIn("Example document contents", prompt)
                yield "Python is a high-level programming language. [1]"

        with (
            patch.object(answering, "_pdf", return_value=[{"page": 4, "text": "Example document contents"}]),
            patch.object(answering, "stream_answer", side_effect=provider),
            patch.object(service, "_search", new_callable=AsyncMock, return_value=[python_source]) as search,
        ):
            events = [event async for event in service.events(1, "What is Python?", document_id="demo")]
        search.assert_awaited_once_with("What is Python?")
        self.assertEqual(events[-2], ("delta", "Python is a high-level programming language. [1]"))
        self.assertEqual(events[-1][1]["sources"][0]["url"], python_source["url"])

    async def test_document_specific_pdf_gap_does_not_search_the_web(self):
        service = answering.AnswerService(object(), generation_available=False)
        self.addCleanup(service.close)
        with (
            patch.object(answering, "_pdf", return_value=[]),
            patch.object(service, "_search", side_effect=AssertionError("Document question must stay private")),
        ):
            events = [event async for event in service.events(1, "What does the uploaded PDF say?", document_id="demo")]
        self.assertIn("uploaded PDF", events[-1][1]["answer"])
        self.assertEqual(events[-1][1]["sources"], [])

    async def test_historical_placement_lookup_uses_live_public_pages(self):
        from rag.knowledge_evidence import detect_gap

        question, _ = prepare_message("higest package in ldrp history")
        self.assertIsNone(detect_gap(question).year)

        def serve(request):
            html = ("<p>Couple of students placed with package of Rs. 6,00,000</p>"
                    if "/computer-3/" in request.url.path
                    else "<h1>Year 2020-2024</h1><p>Average Package</p><p>4.2 LPA</p>")
            return httpx.Response(200, text=html)

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            service = answering.AnswerService(client)
            self.addCleanup(service.close)
            events = [event async for event in service._check_knowledge(detect_gap(question), question, question, None)]
        result = events[-1][1]
        self.assertIn("couldn't verify", result["answer"])
        self.assertIn("₹6,00,000", result["answer"])
        self.assertIn("average of ₹4.2", result["answer"])
        self.assertTrue(result["needs_web_search"])

    async def test_dated_institutional_gap_checks_web_before_returning(self):
        from types import SimpleNamespace
        from rag.knowledge_evidence import detect_gap

        knowledge = SimpleNamespace(version=1)
        enrichment = SimpleNamespace(
            has_pending_conflict=lambda gap: False,
            covered_rows=lambda gap, snapshot: [],
            enqueue=lambda gap: None,
        )
        service = answering.AnswerService(object(), enrichment, generation_available=False)
        self.addCleanup(service.close)
        question = "LDRP placement rate for 2026–27"
        source = {"title": "LDRP placement report", "url": "https://ldrp.ac.in/placement/index.html",
                  "snippet": "LDRP published its placement rate of 80% for 2026–27."}
        with (
            patch.object(service, "_knowledge_snapshot", return_value=knowledge),
            patch.object(service, "_institutional_search", new_callable=AsyncMock, return_value=[source]) as search,
        ):
            events = [event async for event in service._check_knowledge(detect_gap(question), question, question, knowledge)]
        search.assert_awaited_once()
        self.assertIn("80%", events[-1][1]["answer"])
        self.assertEqual(events[-1][1]["sources"][0]["url"], source["url"])

    async def test_official_snapshot_expires_during_a_network_outage(self):
        from rag import web_search

        def unavailable(request):
            raise httpx.ConnectError("offline", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(unavailable)) as client:
            with patch.object(web_search, "_PM_VERIFIED", date.today()):
                answer = await web_search.official_officeholder(client, "who is prime minister of india")
                self.assertIn("As of", answer[0])
            with patch.object(web_search, "_PM_VERIFIED", date.today() - timedelta(days=9)):
                self.assertIsNone(await web_search.official_officeholder(client, "who is prime minister of india"))

    async def test_unconfigured_institutional_lookup_uses_indexed_evidence(self):
        from types import SimpleNamespace
        from rag import retriever
        from rag.retrieval_index import CorpusCatalog

        source = {"title": "Campus labs", "url": "https://ldrp.ac.in/mechanical/index.html", "source_type": "website"}
        text = "The robotics lab supports automation projects at LDRP."
        rows = [{"text": text, "metadata": source}, *[
            {"text": "Unrelated campus notices.", "metadata": {}} for _ in range(3)
        ]]
        snapshot = SimpleNamespace(version=1, chunks=rows, catalog=CorpusCatalog(rows))
        service = answering.AnswerService(None, generation_available=False)
        self.addCleanup(service.close)
        with (patch.object(answering, "_snapshot", return_value=snapshot),
              patch.object(retriever, "encode_query", side_effect=AssertionError("Unexpected embeddings"))):
            result = [value async for _, value in service.events(1, "What is the robotics lab at LDRP?")][-1]
        self.assertEqual(result["answer"], text)
        self.assertEqual(result["sources"], [source])

    async def test_interrupted_pdf_generation_finishes_with_page_evidence(self):
        service = answering.AnswerService(None)
        self.addCleanup(service.close)

        async def interrupted(*_):
            yield "Partial output"
            raise llm.GenerationUnavailable("Interrupted")

        sentence = "The review deadline is 15 January."
        with (patch.object(answering, "_pdf", return_value=[{"text": sentence, "page": 4}]) as search,
              patch.object(answering, "stream_answer", interrupted),
              patch.object(service, "_search", side_effect=AssertionError("PDF should stay private"))):
            events = [item async for item in service.events(1, "What is the review deadline?", document_id="file")]
        search.assert_called_once_with("file", "What is the review deadline?", 1)
        self.assertEqual(events[0], ("delta", "Partial output"))
        self.assertEqual(events[-1][1]["answer"], sentence)
        self.assertEqual(events[-1][1]["sources"][0]["page"], 4)

    async def test_provider_authentication_and_rate_limit_logs_are_sanitized(self):
        providers = [
            llm.Provider("openrouter", "fixture", "hidden-first-key", "https://first.invalid/chat"),
            llm.Provider("groq", "fixture", "hidden-second-key", "https://second.invalid/chat"),
        ]

        def transport(request):
            return httpx.Response(401 if request.url.host == "first.invalid" else 429, text="private upstream body")

        with patch.object(llm, "configured_providers", return_value=providers):
            async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
                with self.assertLogs(llm.logger.name, level="WARNING") as records:
                    with self.assertRaises(llm.GenerationUnavailable):
                        async with aclosing(llm.stream_answer(client, "private user question")) as tokens:
                            await anext(tokens)
        logs = " ".join(records.output)
        self.assertIn("reason=authentication_or_permission status=401", logs)
        self.assertIn("reason=rate_limit status=429", logs)
        for private in ("hidden-first-key", "hidden-second-key", "private upstream body", "private user question"):
            self.assertNotIn(private, logs)

    async def test_repeated_work_is_coalesced_per_user(self):
        service = answering.AnswerService(None)
        started = []

        async def provider(client, prompt, max_tokens):
            started.append(prompt)
            await asyncio.sleep(0.02)
            yield "An answer"

        async def collect(user_id):
            return [event async for event in service.events(user_id, "Explain vectors")]

        with patch.object(answering, "stream_answer", provider), patch.object(service, "_search", new_callable=AsyncMock, return_value=[]):
            first, repeated, other_user = await asyncio.gather(collect(1), collect(1), collect(2))
        self.assertEqual(len(started), 2)
        self.assertEqual(first[-1], repeated[-1])
        self.assertEqual(first[-1], other_user[-1])

    async def test_institutional_cache_changes_with_revision(self):
        service = answering.AnswerService(None)

        class Snapshot:
            version = 1

        def institutional(question, knowledge):
            return {"prompt": str(knowledge.version), "sources": [{"title": "Test"}], "passages": ["Evidence"]}

        async def provider(client, prompt, max_tokens):
            yield prompt

        async def ask():
            events = [event async for event in service.events(1, "What are the fees at LDRP?")]
            return events[-1][1]["answer"]

        with (
            patch.object(answering, "_snapshot", return_value=Snapshot),
            patch.object(answering, "_institutional", institutional),
            patch.object(answering, "stream_answer", provider),
        ):
            self.assertEqual(await ask(), "1")
            Snapshot.version = 2
            self.assertEqual(await ask(), "2")

    async def test_provider_fails_over_before_first_token(self):
        calls = []
        providers = [
            llm.Provider("openrouter", "fixture", "placeholder", "https://first.invalid/chat"),
            llm.Provider("gemini", "fixture", "placeholder", "https://second.invalid"),
        ]

        def transport(request):
            calls.append(request.url.host)
            if request.url.host == "first.invalid":
                return httpx.Response(503)
            body = {"candidates": [{"content": {"parts": [{"text": "Answer"}]}, "finishReason": "STOP"}]}
            return httpx.Response(200, text=f"data: {json.dumps(body)}\n\n")

        with patch.object(llm, "configured_providers", return_value=providers):
            async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
                async with aclosing(llm.stream_answer(client, "test")) as tokens:
                    self.assertEqual([token async for token in tokens], ["Answer"])
        self.assertEqual(calls, ["first.invalid", "second.invalid"])

    async def test_provider_interruption_does_not_start_duplicate_generation(self):
        calls = []
        providers = [
            llm.Provider("openrouter", "fixture", "placeholder", "https://first.invalid/chat"),
            llm.Provider("groq", "fixture", "placeholder", "https://second.invalid/chat"),
        ]

        def transport(request):
            calls.append(request.url.host)
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"Partial"}}]}\n\n')

        with patch.object(llm, "configured_providers", return_value=providers):
            async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
                async with aclosing(llm.stream_answer(client, "test")) as tokens:
                    self.assertEqual(await anext(tokens), "Partial")
                    with self.assertRaises(llm.GenerationUnavailable):
                        await anext(tokens)
        self.assertEqual(calls, ["first.invalid"])
