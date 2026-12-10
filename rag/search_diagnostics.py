"""Run public provider probes with python -m rag.search_diagnostics."""

import asyncio
import json
import logging
from time import perf_counter

from rag.answering import AnswerService
from rag.llm import create_client, provider_health
from rag.retriever import CHUNKS_PATH, INDEX_PATH
from rag.search_providers import enabled, overview_answer
from rag.web_search import extract_public_page


async def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    question = "How do satellites stay in orbit?"
    async with create_client() as client:
        service = AnswerService(client)
        providers = service.web_providers
        try:
            async def timed(operation):
                start = perf_counter()
                result = await operation
                return result, round((perf_counter() - start) * 1000)

            async def google():
                if not providers.key:
                    return {"status": "missing_key"}
                response, elapsed = await timed(providers._serp(engine="google", q=question, gl="in", hl="en"))
                if not response:
                    return {"status": "unavailable", "elapsed_ms": elapsed}
                overview = response.get("ai_overview")
                answer = overview_answer(overview, providers.limit)
                if providers.overview and isinstance(overview, dict) and overview.get("page_token"):
                    extra, token_elapsed = await timed(providers._serp(
                        engine="google_ai_overview", page_token=overview["page_token"],
                    ))
                    elapsed += token_elapsed
                    if extra:
                        answer = overview_answer(extra.get("ai_overview", extra), providers.limit) or answer
                return {"status": "responded", "elapsed_ms": elapsed,
                        "overview": "available" if answer and providers.overview else "unavailable",
                        "organic_sources": len(providers.organic_results(response))}

            async def grounding():
                if not providers.gemini:
                    return {"status": "disabled_or_missing_key"}
                result, elapsed = await timed(providers.ground(question))
                return {"status": "cited_answer" if result else "no_cited_answer", "elapsed_ms": elapsed}

            async def extraction():
                if not enabled("ENABLE_WEB_EXTRACTION"):
                    return {"status": "disabled"}
                item = {"url": "https://science.nasa.gov/solar-system/", "title": "NASA Solar System", "snippet": ""}
                result, elapsed = await timed(asyncio.to_thread(extract_public_page, "solar system", item))
                return {"status": "extracted" if result.get("content") else "unavailable", "elapsed_ms": elapsed}

            search, gemini, page = await asyncio.gather(google(), grounding(), extraction())
            print(json.dumps({
                "google_search": search, "gemini_grounding": gemini, "website_extraction": page,
                "faiss": {"index": INDEX_PATH.is_file(), "metadata": CHUNKS_PATH.is_file()},
                "public_search_enabled": service.web_enabled,
                "generation_providers": provider_health(),
                "public_provider_health": providers.health(),
            }, indent=2))
        finally:
            await providers.close()
            service.close()


if __name__ == "__main__":
    asyncio.run(main())
