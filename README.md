# 🎓 LDRP RAG Assistant

See [Hybrid assistant deployment and architecture](docs/hybrid-assistant.md) for provider setup, privacy controls, routing, benchmark commands, and operational limits.

## Login verification

Local runs use the “I'm not a robot” checkbox and a math challenge verified by the backend. To enable Google's reCAPTCHA v2 checkbox, register the app's domain with Google, add both `RECAPTCHA_SITE_KEY` and `RECAPTCHA_SECRET_KEY` to the backend's `.env`, and restart the backend. The backend sends only the public site key to the browser.

## Administration panel

With the backend running on port 8000, run `npm run dev:admin` from `frontend` and open `http://127.0.0.1:5174`. The chatbot uses port 5173. The admin frontend proxies API requests to the backend, which checks `LDRP_KB_ADMIN_IDS` on every protected request.

The panel includes user search and suspension, the institutional PDF library, active PDF upload sessions, knowledge review and crawl jobs, reports, and activity logs. After adding, archiving, or restoring a library PDF, use **Knowledge base → Rebuild index** to apply the change to search. The current index serves requests while the new index is built. Chat operation totals and logs cover the current backend session. Administrator activity is saved in SQLite.

Administrators can change their password in the panel. Email-based password recovery is disabled for allowlisted accounts. Use `npm run build:admin` from `frontend` to build the panel into `admin/dist`.

## Institutional knowledge enrichment

The campus and branch contact directory is in `data/raw/ldrp_contacts.json`. The chatbot answers contact questions from that directory before using retrieval or an external model. The entries identify shared admissions contacts and cite the dated campus intercom directory for internal extensions.

Start the existing FastAPI app as usual. Public institutional questions with missing or stale evidence enqueue a bounded crawl. A later question can use verified additions directly. The worker stores approved public documents, versions and vectors in `data/processed/knowledge.db` by default. The original FAISS index, raw collection and user database remain separate.

| Setting | Default | Purpose |
| --- | --- | --- |
| `LDRP_KB_ENABLED` | `1` | Set `0` to disable the enrichment worker and overlay. |
| `LDRP_KB_DB` | `data/processed/knowledge.db` | Store path. |
| `LDRP_KB_ADMIN_IDS` | Empty | Comma-separated numeric IDs of existing users authorized to manage institutional knowledge. |
| `LDRP_KB_CRAWL_PAGES` | `8` | Pages attempted per job, capped at 20. |
| `LDRP_KB_CHUNK_TOKENS` | `384` | Target chunk size from 300 to 500 tokens. |
| `LDRP_KB_OVERLAP_TOKENS` | `64` | Target overlap from 50 to 80 tokens. |
| `LDRP_KB_REFRESH_HOURS` | `0` | Optional refresh interval. Zero disables scheduled runs. |
| `LDRP_KB_FRESH_<CATEGORY>_DAYS` | Category-specific | Override freshness, for example `LDRP_KB_FRESH_FEES_DAYS=30`. |

### Review and recovery

Sign in as an authorized administrator. Through `/docs`, authorize with the existing bearer token and open **Knowledge administration**. Queue crawls and add URLs within the official source allowlist. Inspect job status, saved originals, chunks, review reasons and update history. The API supports reviewing, rejecting, withdrawing, restoring and reindexing individual documents.

Documents with conflicting facts remain in review. Withdrawing a document removes it from retrieval, and its original and prior versions remain available for audit. The worker takes a rolling SQLite backup before the first publication each day at `knowledge.backup.db`. To recover the whole store, stop workers and point `LDRP_KB_DB` at a copy of a known-good backup. Restart the app to load that revision.

The worker honors supported robots directives and checks same-site policy links on HTML entry pages. Rate limits, unavailable policy files, unsupported content and ambiguous facts appear in the job history. Review ambiguous information against its original source before approving it.

Run the regression suite with `python -m unittest discover -s tests -v`.

### Retrieval performance

The three research PDFs in `data/raw` are part of the institutional index. Run `python -m rag.build_knowledge_base` from the project directory to regenerate the chunk metadata and FAISS vectors after adding or updating sources. Research chunks preserve headings, table rows, and PDF page numbers. Startup warms the local embedding model in the background, and matching research passages are available through keyword retrieval during warmup. Answers drawn from the supplied research PDFs are assembled on the backend from the cited passages without calling an external model.

When local evidence is insufficient, chat looks up public sources in the same request and cites what it finds. Uploaded PDF contents are excluded from public search queries, and questions that refer to a specific upload stay on the document path.

The retrieval pipeline keeps snapshot-specific metadata and keyword lookups in memory. It caches public institutional query embeddings and ranked evidence rows. Evidence cache keys include the snapshot revision. Scanned PDFs and uploaded files retain their existing request paths and ownership rules.

MiniLM loads from the local Hugging Face cache first. A fresh installation can download the model on first use. Department overview questions use the project's saved official department pages directly. The backend can use Gemini, Groq, OpenRouter, OpenAI, Anthropic, and a local Ollama instance. Configure the providers you intend to use in `.env` and restart the backend.

`LDRP_EMBEDDING_CACHE_SIZE` and `LDRP_EMBEDDING_CACHE_TTL` default to 512 entries and 900 seconds. `LDRP_RETRIEVAL_CACHE_SIZE` and `LDRP_RETRIEVAL_CACHE_TTL` default to 256 entries and 180 seconds. Set either value for a cache to zero to bypass it. Restart the backend after changing these settings.

From the project directory, run `python -m rag.benchmark_retrieval` for local cold, warm, concurrent, and top-k measurements. The benchmark uses a temporary enrichment store and measures retrieval without LLM calls or web search.

An AI-powered Retrieval-Augmented Generation (RAG) system for querying LDRP/KSV academic documents.

The system allows students to ask questions about academic syllabus documents and retrieves relevant information before generating an answer.

---

## 🚀 Features

- 📄 PDF document loading
- 🧹 Text cleaning
- ✂️ Intelligent document chunking
- 🧠 Text embeddings
- 🔎 Semantic vector search
- ⚡ FAISS vector database
- 🤖 LLM-based answer generation
- 📚 Source-aware answers
- 🔐 Authentication
- 💬 Chat interface
- 📊 Admin document management

---

# 🏗️ RAG Architecture

```text
                PDF DOCUMENT
                     │
                     ▼
              ┌─────────────┐
              │ PDF Loader  │
              │  PyMuPDF    │
              └──────┬──────┘
                     │
                     ▼
              Extracted Text
                     │
                     ▼
              ┌─────────────┐
              │   Cleaner   │
              └──────┬──────┘
                     │
                     ▼
                Clean Text
                     │
                     ▼
              ┌─────────────┐
              │   Chunker   │
              └──────┬──────┘
                     │
                     ▼
                  Chunks
                     │
                     ▼
              ┌─────────────┐
              │  Embedding  │
              │    Model    │
              └──────┬──────┘
                     │
                     ▼
                 Vectors
                     │
                     ▼
              ┌─────────────┐
              │    FAISS    │
              │ Vector Store│
              └──────┬──────┘
                     │
                     │
USER QUESTION ────────┘
      │
      ▼
Question Embedding
      │
      ▼
Similarity Search
      │
      ▼
Relevant Chunks
      │
      ▼
     LLM
      │
      ▼
Final Answer
