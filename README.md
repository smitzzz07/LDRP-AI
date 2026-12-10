# LDRP AI Assistant

LDRP AI is a retrieval-augmented generation (RAG) assistant for LDRP Institute of Technology and Research and Kadi Sarva Vishwavidyalaya (KSV). Students can ask about courses, admissions, fees, scholarships, and campus services, or upload a PDF and ask questions about its contents. Answers can cite institutional records, PDF pages, and public web sources.

[Quick start](#quick-start) · [How it works](#how-it-works) · [What we built](#what-we-built) · [Provider configuration](#provider-configuration) · [Testing](#testing) · [Troubleshooting](#troubleshooting)

| Component | Stack |
| --- | --- |
| Chat and administration | React, Vite, Markdown with clickable citations |
| API and storage | FastAPI, SQLAlchemy, SQLite |
| Retrieval | FAISS, Sentence Transformers (MiniLM), keyword search |
| PDF processing | PyMuPDF |
| Public research | SerpApi, Gemini Google Search Grounding, Brave Search, Wikimedia |

## What you can do

- **Ask about LDRP and KSV.** Find programme information, MCA syllabus details, admissions guidance, campus contacts, and published fee notices.
- **Chat with a PDF.** Upload a PDF, ask follow-up questions, and inspect the cited pages. Upload sessions are scoped to the signed-in user.
- **Research public topics.** Get a Google AI Overview, a Gemini-grounded answer, or an attributed excerpt when the corresponding public evidence is available.
- **Maintain the knowledge base.** Use the separate admin panel to manage library PDFs, review crawl results, rebuild the index, and view activity and provider diagnostics.

## Quick start

These instructions use Windows PowerShell, Python 3.11, Node.js 22, and Git. Run commands from the repository root.

```powershell
git clone https://github.com/smitzzz07/RAG_based_LDRP_chatbox-.git ldrp-rag
cd ldrp-rag

py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd --prefix frontend ci
```

On a fresh checkout, copy the environment template and generate a local authentication secret. Put the generated value in `AUTH_SECRET_KEY` in `.env`. Keep provider keys in this backend file.

```powershell
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
```

Build the institutional index from the bundled corpus. The generated FAISS index and chunk metadata are stored in `data/processed/`. The first build may need internet access to download the embedding model.

```powershell
.\.venv\Scripts\python.exe -m rag.build_knowledge_base
```

Start each service in a separate PowerShell terminal from the repository root.

| Service | Command | Local URL |
| --- | --- | --- |
| Backend | `.\.venv\Scripts\python.exe -m uvicorn rag.api:app --host 127.0.0.1 --port 8000` | [API docs](http://127.0.0.1:8000/docs) |
| User panel | `npm.cmd --prefix frontend run dev -- --host 127.0.0.1 --port 5173 --strictPort` | [Open chat](http://127.0.0.1:5173/) |
| Admin panel | `npm.cmd --prefix frontend run dev:admin` | [Open admin](http://127.0.0.1:5174/) |

Register in the user panel, then try **“What courses are available at LDRP?”** or **“What are the MCA fees at LDRP?”**. For a public search test, try **“What is the latest stable Python version?”** after configuring a search provider.

## How it works

```mermaid
flowchart TD
    UI["React chat"] --> API["FastAPI · authentication and chat"]
    API --> Route{"Query routing"}
    Route -->|Institutional| Local["Campus records, FAISS and keyword retrieval"]
    Route -->|PDF question| PDF["User-scoped PDF retrieval"]
    Route -->|Public factual question| Web["Google AI Overview, Gemini grounding, organic search"]
    Route -->|Greeting, arithmetic or writing| Direct["Direct response or configured model"]
    Local -->|More evidence needed| Official["Official institutional sources"]
    Web --> Evidence["Cited synthesis or attributed excerpts"]
    Local --> Reply["Answer and citations"]
    Official --> Reply
    PDF --> Reply
    Evidence --> Reply
    Direct --> Reply
    Reply --> UI
```

An available Google AI Overview can be displayed directly without a second model call. If grounded search is unavailable, the assistant can use public search results and relevant page excerpts. For time-sensitive questions, the response shows when available evidence cannot establish the latest status. Uploaded PDF contents stay out of public search queries.

### 1. Prepare the institutional knowledge base

The build starts with the PDFs and prepared website data in `data/raw/`. The ingestion code extracts readable text, cleans it, and splits it into passages. Each passage carries source metadata such as its document title, page number, or website address when available. MiniLM converts the passages into vectors, and FAISS indexes those vectors for similarity search. The generated files include `data/processed/all_chunks.json`, which holds passage text and metadata, and `data/processed/faiss.index`, which holds the searchable vector index.

### 2. Receive and route a question

After sign-in, the React chat sends the question and bearer token to FastAPI. An ordinary chat turn can include the conversation ID so a follow-up like “What about semester 2?” can reuse the earlier subject. PDF chat includes a document session ID so the backend can verify ownership and search the right upload. Greetings and supported arithmetic can be handled directly. Writing requests use a configured answer model when available.

### 3. Retrieve the evidence

For an institutional question, the assistant first checks structured campus references and searches the local corpus. Vector search finds passages with related meaning, while keyword search helps match exact terms such as course codes or programme names. The backend checks whether the evidence covers the question. If a current fee, admission rule, or deadline needs more evidence, it can consult official institutional sources and return a qualified answer when the records are incomplete.

Public factual questions use the web research path. SerpApi can return a Google AI Overview in its first response or provide a page token for a second request. If there is no usable overview, Gemini Google Search Grounding can return an answer with source links. Structured results, approved public-page extraction, and attributed excerpts provide additional fallback paths. Cached search responses, request deadlines, and provider cooldowns help control repeated requests and upstream failures.

### 4. Compose and display the answer

The streaming API sends progress events while it routes the request, retrieves evidence, and prepares a response. The final message contains the answer, available sources, and metadata about the answer path. The chat renders Markdown, tables, code blocks, and clickable citations. The **Copy answer** control includes source details. Ordinary conversations and their messages are stored in SQLite so users can reopen them. Gemini-grounded answers are displayed in the open chat, with a placeholder in saved history.

### 5. Maintain the knowledge base

The administrator reviews newly discovered institutional material, checks sources and crawl jobs, and manages the PDF library. The enrichment worker can stage public institutional material separately from the base index. After changing the library, rebuild the base index and try a sample question about the updated topic.

## What we built

| Area | Implementation |
| --- | --- |
| User accounts | Registration, sign-in, verification challenges, password recovery, and conversation history. |
| Institutional retrieval | PDF and website ingestion, source metadata, MiniLM embeddings, FAISS similarity search, and keyword matching. |
| PDF chat | User-scoped upload sessions, passage retrieval, and page-level references when evidence is found. PDF uploads are limited to 40 MiB. |
| Hybrid public search | SerpApi Google AI Overview with page-token handling, Gemini grounding with source attribution, organic search, bounded web extraction, and extractive fallback. |
| Chat presentation | Streamed progress, Markdown answers, tables, syntax highlighting, source links, and answer copying. |
| Administration | User search and suspension, library uploads and archives, index rebuilds, crawl jobs, review controls, reports, and activity logs. |
| Testing and diagnostics | Backend regression tests, mocked provider tests, a Chrome browser test, and a CLI for live provider checks. |

## Example walkthrough

| Step | Try this | What to look for |
| --- | --- | --- |
| 1. Institutional lookup | Ask “What courses are available at LDRP?” | A campus answer with supporting institutional sources. |
| 2. Follow-up | Ask “What about the MCA programme?” | The assistant can use the preceding conversation to resolve the subject. |
| 3. Document lookup | Upload a readable PDF and ask “What does this document say about eligibility?” | A response based on the selected upload, with page references where available. |
| 4. Public research | Ask “How do satellites stay in orbit?” with a public search provider configured. | A public answer with sources when available, plus a provider label for AI Overview or Gemini grounding. |
| 5. Maintenance | In the admin panel, open **Knowledge base** and inspect the index and crawl status. | The index state, reviewable records, and any active jobs. |

## Provider configuration

Set the variables for the providers you want to use and restart the backend after changing `.env`. Institutional reference lookups and other local features can run without a paid API key.

| Variable | Purpose |
| --- | --- |
| `AUTH_SECRET_KEY` | Required backend secret for signing authentication tokens. |
| `SERPAPI_KEY` | Enables structured Google Search and AI Overview retrieval when Google returns an overview. |
| `GEMINI_API_KEY` | Enables Gemini where the account and model support the requested feature. |
| `GEMINI_GROUNDING_MODEL` | Model for Gemini Google Search Grounding. The template sets `gemini-3.8-flash`. |
| `BRAVE_SEARCH_API_KEY` | Adds an independent public search fallback. |
| `LDRP_PROVIDER_ORDER` | Controls ordinary answer generation across configured Gemini, Groq, OpenRouter, OpenAI, Anthropic, and Ollama providers. |
| `LDRP_KB_ADMIN_IDS` | Comma-separated numeric IDs of existing users authorized to administer the application. |

Local development uses a checkbox and a backend-verified math challenge. Set both `RECAPTCHA_SITE_KEY` and `RECAPTCHA_SECRET_KEY` to enable Google reCAPTCHA v2. The complete list of search switches, timeouts, cache settings, and provider credentials lives in [`.env.example`](.env.example).

Check provider connectivity with the diagnostic command. Live probes can consume provider quota.

```powershell
.\.venv\Scripts\python.exe -m rag.search_diagnostics
```

## Admin panel

Create a user through the user panel, obtain its numeric ID from the authenticated `GET /api/auth/me` response, and add that ID to `LDRP_KB_ADMIN_IDS`. Restart the backend and sign in at [localhost:5174](http://127.0.0.1:5174/). FastAPI's [interactive API docs](http://127.0.0.1:8000/docs) also expose the protected administrative routes.

After adding, archiving, or restoring a library PDF, select **Knowledge base → Rebuild index** to apply the change to retrieval. The previous index can serve requests while the new index builds. The protected `GET /api/admin/providers` endpoint reports provider configuration, recent failure state, and FAISS index availability.

## API at a glance

| Endpoint | Use |
| --- | --- |
| `GET /health` | Check whether the backend is responding. |
| `GET /api/auth/me` | Get the profile and numeric ID of the signed-in user. |
| `POST /api/chat` or `POST /api/chat/stream` | Send a chat question. The streaming route also returns progress and response events. |
| `GET /api/chat/history` | List the signed-in user's conversations. |
| `POST /api/upload-pdf` | Upload and index a PDF for the signed-in user's session. |
| `POST /api/pdf-chat` or `POST /api/pdf-chat/stream` | Ask a question about an indexed upload. |
| `GET /api/admin/providers` | Inspect provider status with an administrator account. |

Use the [interactive API docs](http://127.0.0.1:8000/docs) for request bodies, response formats, and authentication requirements.

## Repository layout

| Path | Contents |
| --- | --- |
| [`rag/`](rag/) | API, authentication, retrieval, answer routing, web providers, PDF processing, and admin routes |
| [`frontend/`](frontend/) | User chat and shared frontend dependencies |
| [`admin/`](admin/) | Separate administrative interface |
| [`data/raw/`](data/raw/) | Institutional documents and reference data |
| [`tests/`](tests/) | Backend regression tests, mocked search integration, and browser verification |
| [`docs/`](docs/) | Architecture and operational guidance |

## Testing

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
npm.cmd --prefix frontend run build
npm.cmd --prefix frontend run build:admin
```

The optional Chrome test runs against the built chat UI and a mocked SerpApi response with answer models disabled. Live provider behavior depends on credentials, quotas, and connectivity. See the [architecture and deployment guide](docs/hybrid-assistant.md) for the browser test, retrieval benchmark, privacy settings, and operational limits.

### Build and stop

The production builds write the user interface to `frontend/dist/` and the admin interface to `admin/dist/`. The backend runs separately and serves the API. For a local development session, press **Ctrl+C** in each service terminal to stop it. Your SQLite conversation history and generated institutional index persist on disk. User PDF upload sessions expire and may need to be recreated after a restart.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| The chat page opens but sign-in fails | Open [the backend health endpoint](http://127.0.0.1:8000/health), verify `AUTH_SECRET_KEY` is set, and use the local URLs from the quick start. |
| Institutional answers are missing | Confirm that `data/raw/` contains the corpus and that the index build created both `all_chunks.json` and `faiss.index`. |
| The admin panel denies access | Verify the account's numeric ID in `LDRP_KB_ADMIN_IDS` and restart the backend after updating `.env`. |
| Google AI Overview does not appear | Run the provider diagnostics and check `SERPAPI_KEY`. Google may return ordinary results for a query without an overview. |
| A PDF question finds no relevant text | Try a PDF with selectable text, or check the OCR setup for scanned pages. Confirm that the upload finished before sending a question. |
| A recent change is missing from answers | Check the source date and index rebuild status. Rebuild the institutional index after changing the library. |

## Before pushing to GitHub

Before pushing, review the staged files with `git diff --cached --stat`. Keep `.env`, provider credentials, database files, uploads, generated indexes, and local server logs out of the commit.
