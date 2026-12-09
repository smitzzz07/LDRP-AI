# Hybrid assistant deployment and architecture

The existing FastAPI answer service orchestrates local reference lookups, FAISS and keyword retrieval, public research, and model generation. The React chatbot and admin panel continue to use the existing API.

```mermaid
flowchart LR
    Chat["Chat or private PDF session"] --> API["Authenticated FastAPI request"]
    API --> Plan["Query and conversation routing"]
    Plan --> Direct["Greetings, arithmetic, official references"]
    Plan --> Local["Structured records, lexical search and FAISS"]
    Local -->|Sufficient| Cite["Answer with evidence"]
    Local -->|Public evidence needed| Web["Public search and official page extraction"]
    Plan --> Web
    Web -->|Relevant evidence| Cite
    Web -->|Insufficient evidence| Models["Configured model providers"]
    Plan --> Models
    Models --> Result["Creative output or labeled general guidance"]
    Models -->|Unavailable| Link["Search link or next step"]
    Web -->|Allowlisted institutional discovery| Review["Background re-fetch, staging and review"]
    Review --> Local
```

## Retrieval and resolution

- **Routing** recognizes institutional, document, technical, academic, mathematical, writing, conversation, research, and follow-up requests. Local arithmetic uses a bounded parser. Direct official references and routine greetings bypass generation. Follow-ups can reuse the current institution and replace a previous semester.
- **Memory** selects recent turns and optionally one relevant older turn from the authenticated user's selected conversation. Saved messages provide context. They do not become verified evidence or enter the shared knowledge base. Institutional answer caches include knowledge revision and user ID. Current, private, and context-dependent requests bypass response caching.
- **Internal evidence** keeps the current scope checks, structured records, official directories, FAISS ranking, lexical evidence, and extracted PDF pages. Time-sensitive facts are checked against the requested scope and verification rules. The lookup can continue through public search if the index is unavailable.
- **Public research** can use the configured Brave API and the optional DDGS fallback. Institutional searches first target official domains, and cross-institution comparisons can look up LDRP and KSV concurrently. Up to two allowlisted results are opened through the existing HTTPS, DNS-pinned, robots-aware crawler. It extracts relevant HTML sections or PDF pages when available. Other results use search snippets. Use a Brave API plan appropriate for application usage and check its terms for caching or storage before deployment.
- **Public answers** cite actual result records. The web answer is checked for valid citation indices before delivery. Conflicting scoped official records, such as fee notices for the same programme and year, are shown as conflicts. Unverified guidance is labeled, and a search link remains available when neither evidence nor a provider is available.
- **Knowledge discovery** can queue up to two allowlisted URLs from an institutional search. The existing worker re-fetches originals, screens the material, stages versioned passages, and follows the approval policy. User history and model-generated text stay out of that pipeline.

## Answer-first routing

Stable general questions go to a configured model first and include a request to distinguish common meanings. Current or explicit research queries use public evidence first. The Wikimedia Action API can supply reference extracts for stable general questions if a model is unavailable. Live news and institution-specific questions continue through the appropriate search or official-source paths. Search links appear only as supplementary actions and are returned separately from supporting citations.

The chat response includes a request ID, route, resolution status, answer mode, grounded flag, and supporting sources. Search sources include an excerpt and retrieval timestamp when available. Authenticated request logs correlate these IDs with lookup and provider outcomes.

## Provider and search setup

Copy `.env.example` to `.env` on a fresh installation. Keep an existing `.env` and add the required settings by name. Generate an authentication secret with `python -c "import secrets; print(secrets.token_urlsafe(48))"` and save it as `AUTH_SECRET_KEY`. Put provider API keys in the backend's `.env`.

| Provider | Settings | Setup |
|---|---|---|
| Gemini | `GEMINI_API_KEY`, optional `GEMINI_MODEL` | Enable the Gemini API and use a model available to its key. [Gemini API](https://ai.google.dev/gemini-api/docs) |
| Groq | `GROQ_API_KEY`, optional `GROQ_MODEL` | Use the API key and model from your Groq project. [Groq API docs](https://console.groq.com/docs/quickstart) |
| OpenRouter | `OPENROUTER_API_KEY`, optional `OPENROUTER_MODEL` | Supply a provider-qualified model if the project default is unavailable. [OpenRouter quickstart](https://openrouter.ai/docs/quickstart) |
| OpenAI | `OPENAI_API_KEY` and `OPENAI_MODEL` | Choose a Chat Completions model enabled for your API project. [OpenAI quickstart](https://developers.openai.com/api/docs/quickstart) · [Chat Completions reference](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) |
| Anthropic | `ANTHROPIC_API_KEY` and `ANTHROPIC_MODEL` | Choose a Messages API model enabled for your project. [Claude streaming reference](https://platform.claude.com/docs/en/build-with-claude/streaming) |
| Ollama | `OLLAMA_MODEL`, optional `OLLAMA_BASE_URL` | Run Ollama on the backend host, pull your chosen model, then set its exact name. The adapter accepts loopback endpoints. [Ollama chat API](https://docs.ollama.com/api/chat) |
| Brave Search | `BRAVE_SEARCH_API_KEY` | The secret stays on the backend. DDGS is disabled by default. [Brave Search API](https://api-dashboard.search.brave.com/documentation/services/web-search) |
| Wikimedia references | `LDRP_WIKIMEDIA_SEARCH`, `LDRP_WIKIMEDIA_USER_AGENT` | General-reference search uses the Action API. Set a descriptive user agent with operator contact details for a deployment. Set `LDRP_WIKIMEDIA_SEARCH=0` to disable it. [MediaWiki search API](https://www.mediawiki.org/wiki/API:Search) · [User agent policy](https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy) |

`LDRP_PROVIDER_ORDER` sets primary and secondary order. Configured providers missing from the list remain available after the named providers. `LDRP_FAST_PROVIDER_ORDER` applies to writing, academic, and technical requests. `LDRP_REASONING_PROVIDER_ORDER` applies to reasoning requests. Set `<PROVIDER>_FAST_MODEL` or `<PROVIDER>_REASONING_MODEL` for task-specific cost and latency trade-offs. For example, `OPENAI_FAST_MODEL` overrides `OPENAI_MODEL` for the fast tier. Retries use exponential delay for supported transient failures on the last eligible provider. Authentication errors, rate limits, and repeated failures can open a temporary circuit. A stream that has already emitted output completes or reports an interruption through the answer service.

`LDRP_EXTERNAL_MODEL_SCOPE=public` is the default. Detection of sensitive prompts and private PDF context limits eligible generation to local Ollama. `off` keeps generation local for every request. `all` permits sending private document excerpts to configured cloud models and is an operator decision. To disable public search providers, leave the Brave key empty and set both `LDRP_WEB_SEARCH_DDGS=0` and `LDRP_WIKIMEDIA_SEARCH=0`. The app still uses its configured official-source crawler and dedicated public lookups where applicable.

Set `LDRP_KB_REQUIRE_REVIEW=1` for manual approval of newly staged documents. `LDRP_KB_REFRESH_HOURS` controls revalidation, and the existing topic-specific freshness settings control whether verified information can answer a current question. Monitor **Reports** in the admin panel for provider attempts, failure rates, cooldowns, and recent request performance. Rate windows, circuit state, metrics, and search caches are per worker.

## Start and test on Windows

Use the existing Python requirements and frontend lockfile. The adapters use the current `httpx`, `ddgs`, Beautiful Soup, and PyMuPDF dependencies. No new packages, database migrations, or FAISS rebuild are required for this upgrade. If installing on a fresh checkout, generate the initial base index once the raw corpus and embedding model are available.

```powershell
# From the repository root after installing requirements with the project venv
.\.venv\Scripts\python.exe -X utf8 -m uvicorn rag.api:app --host 127.0.0.1 --port 8000
```

```powershell
# In separate terminals, each from the repository root
cd frontend
npm.cmd run dev
```

```powershell
cd frontend
npm.cmd run dev:admin
```

```powershell
# From the repository root
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests
.\.venv\Scripts\python.exe -X utf8 -m rag.benchmark_retrieval --rounds 6 --output reports/hybrid_retrieval_benchmark.json
cd frontend
npm.cmd run build
npm.cmd run build:admin
```

The chatbot is at `http://127.0.0.1:5173`, the admin panel at `http://127.0.0.1:5174`, and the API at `http://127.0.0.1:8000`.

## Operational limits

- A search result can be wrong or incomplete. Citation validation checks source identity and citation indices. It cannot independently establish every factual statement in generated prose.
- Full-page and PDF extraction are limited to the institutional allowlist. Some pages fail DNS, network, access, robots, or content checks. Current figures and private student records still require an authorized, up-to-date source.
- Private documents are searchable by their owning upload session. Conversation memory is scoped to the selected conversation. The service does not grant access to an institution's student systems.
- Multi-worker production deployments need shared rate limits, provider health, and observability if those controls must apply across replicas. Use a secured reverse proxy and deployment-managed secrets for public hosting.
- The retrieval benchmark measures local retrieval and index behavior, including model warmup. It excludes external service latency.
