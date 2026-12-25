# ✦ AI Career Copilot

A multi-agent AI career assistant — FastAPI + React + **Gemini** with an automatic **Groq fallback**, a built-in **MCP server**, and a second product surface for recruiters: **AI candidate search** (web app + Chrome extension).

Uploads your resume, reads your GitHub (deep: pinned repos, README, contributions) and LinkedIn profile, searches for **real, recent jobs** matching your preferences, then generates tailored resumes and cover letters that **reproduce your original document's visual style** as downloadable PDF and Word files.

---

## Capstone Submission

Built for the **AI Agents Intensive — Vibe Coding Capstone Project**.

- 🎥 **Demo video:** https://www.youtube.com/watch?v=ZRK2SVwSP8Y
- ✍️ **Kaggle writeup:** kaggle.com/competitions/vibecoding-agents-capstone-project/writeups/new-writeup-1783344655560
- 🌐 **Live demo:** https://career-copilot-ui.onrender.com
- 💻 **Source:** https://github.com/ajaykesarwani/ai-career-copilot

---

## Architecture

```mermaid
flowchart TD
    subgraph UI["Frontend (React + Vite)"]
        U1[📄 Resume upload\nPDF · DOCX · TXT]
        U2[🔗 LinkedIn URL\n+ paste text]
        U3[🐙 GitHub URL]
        U4[📍 Location preferences\nstrict · worldwide · recency]
        U5[📋 Application queue\nPDF · DOCX download]
        U6[🤖 AI Coach\n4 modes · streaming]
    end

    subgraph API["FastAPI Backend"]
        R1[POST /api/profile/parse]
        R2[POST /api/profile/socials]
        R3[POST /api/profile/analyse]
        R4[POST /api/jobs/search]
        R5[POST /api/applications/generate]
        R6[POST /api/applications/export]
        R7[POST /api/coach/chat\nGET  /api/coach/stream]
        R8[GET /api/ops/traces\nGET /api/ops/graph/*\nGET /api/ops/llm-check]
        R9[POST /api/recruiter/upload · rank · clarify\nGET · DELETE /api/recruiter/pool]
    end

    subgraph PIPELINE["LangGraph Pipeline Orchestrator"]
        direction LR
        LG1([parse_resume]) --> LG2([enrich_github])
        LG2 --> LG3([merge_profile])
        LG3 --> END1([END])
    end

    subgraph AGENTS["Agent Layer"]
        direction TB
        A1["🔵 ADK LlmAgent\nAdkResumeParserAgent\n(InMemoryRunner + sessions)"]
        A2["🔵 ADK LlmAgent\nAdkProfileMergerAgent\n(+ google_search tool)"]
        A3["🐙 GitHubAgent\nREST + GraphQL\n(repos · pinned · README · contributions)"]
        A4["🔗 LinkedInAgent\n3-tier: API → HTML → paste\n(linkedin-api)"]
        A5["🟢 LangChain ToolNode\nLCJobRanker\n(@tool: Adzuna + estimate)"]
        A6["🔵 ADK LlmAgent\nAdkJobSearchAgent\n(AgentTool + ToolContext)"]
        A7["📝 DocumentGeneratorAgent\nGemini\n(resume · cover · notes)"]
        A8["💬 LangGraph Coach Graph\nChatGoogleGenerativeAI\n(+ get_interview_tips tool)"]
        A9["🔵 ADK EvalAgent\n(BuiltInCodeExecutor)"]
    end

    subgraph UTILS["Utilities & Tools"]
        direction TB
        T1["📄 resume_parser.py\nPyPDF2 → Gemini Vision OCR\n(scanned PDF fallback)"]
        T2["🎨 layout_analyser.py\nGemini Vision detects:\ncolumns · accent · header style"]
        T3["🌐 job_search_tool.py\nAdzuna API\n(real · recent · location-filtered)"]
        T4["📐 doc_export.py\nLayout-aware rendering\nReportLab PDF + python-docx DOCX"]
        T5["🛡️ guardrails.py\nPrompt-injection screening\n(input + output)"]
        T6["📊 observability.py\n@traced decorator\nring buffer + stats"]
        T7["🧪 eval_harness.py\nRubric scoring:\ncover-letter · resume · jobs"]
    end

    subgraph EXT["External APIs"]
        E1["🤖 Gemini (+ Groq fallback)\ngoogle-generativeai\ngoogle-adk · google-genai\nmodel configurable via GEMINI_MODEL"]
        E2["🐙 GitHub REST API\n+ GraphQL (pinned repos)"]
        E3["🔗 LinkedIn\nlinkedin-api (unofficial)\n+ public HTML scrape"]
        E4["💼 Adzuna Jobs API\nFree: 250 calls/month\n20+ country endpoints"]
    end

    U1 --> R1
    U2 --> R2
    U3 --> R2
    U4 --> R4
    U5 --> R5
    U5 --> R6
    U6 --> R7

    R1 --> T1
    R1 --> T2
    R1 --> A1
    R2 --> A3
    R2 --> A4
    R3 --> PIPELINE
    PIPELINE --> A1
    PIPELINE --> A3
    PIPELINE --> A2
    R3 --> A2
    R4 --> A5
    R4 --> A6
    R5 --> A7
    R6 --> T4
    R7 --> A8
    R8 --> A9

    A1 --> E1
    A2 --> E1
    A3 --> E2
    A4 --> E3
    A5 --> T3
    A5 --> E1
    A6 --> T3
    A6 --> E1
    A7 --> E1
    A8 --> E1
    A9 --> E1
    T1 --> E1
    T2 --> E1
    T3 --> E4

    T5 -.->|screens| R1
    T5 -.->|screens| R2
    T5 -.->|screens| R7
    T6 -.->|traces| A1
    T6 -.->|traces| A2
    T6 -.->|traces| A3
    T6 -.->|traces| A4
    T6 -.->|traces| A5
    T6 -.->|traces| A7
    T7 -.->|evaluates| R8
```

---

## Agent Framework Map

| Agent | Framework | Key capability |
|---|---|---|
| **AdkResumeParserAgent** | `google.adk` `LlmAgent` + `InMemoryRunner` | Session-isolated resume parsing |
| **AdkProfileMergerAgent** | `google.adk` `LlmAgent` + `google_search` tool | Market-aware career analysis |
| **AdkJobSearchAgent** | `google.adk` `LlmAgent` + `AgentTool` + `ToolContext` | Adzuna as formal ADK tool |
| **AdkEvalAgent** | `google.adk` + `BuiltInCodeExecutor` | Runs Python to check output quality |
| **LCJobRanker** | `langgraph` `StateGraph` + `langchain` `@tool` + `ToolNode` | `AIMessage`/`ToolMessage` tool loop |
| **LangGraph Coach** | `langgraph` + `ChatGoogleGenerativeAI` + `ToolNode` | Stateful conversation with `add_messages` |
| **Profile Pipeline** | `langgraph` `StateGraph` (`TypedDict` + `Annotated`) | Typed parse→enrich→merge graph |
| **GitHubAgent** | `google.adk` base + GitHub REST + GraphQL | Pinned repos, README, contributions |
| **LinkedInAgent** | `linkedin-api` + HTML scrape + Gemini | 3-tier enrichment, always has a fallback |
| **DocumentGeneratorAgent** | `google-generativeai` direct | 380+ word cover letters, placeholder rules |

---

## Feature Status

| Feature | Status |
|---|---|
| Resume upload (PDF · DOCX · TXT · scanned) | ✅ Full — OCR fallback via Gemini Vision |
| Resume layout detection (columns · colour · header) | ✅ Gemini Vision analyses visual design on upload |
| Generated docs reproduce original layout | ✅ PDF + DOCX honour detected accent colour, columns, header style |
| PDF download | ✅ ReportLab, layout-aware |
| Word (.docx) download | ✅ python-docx, layout-aware |
| Contact placeholders when data missing | ✅ `[Your Phone Number]` etc. — never invented |
| GitHub enrichment | ✅ Deep: repos + languages + **pinned** + **README** + **contributions** |
| LinkedIn auto-read by URL | ✅ 3-tier: linkedin-api → public HTML → paste fallback |
| Real, recent job listings | ✅ Adzuna API (needs free keys) — live, dated, location-filtered |
| Strict location mode | ✅ Drops postings not matching requested location |
| Recency control | ✅ 3 days → 1 month selector |
| Live vs estimated job badge | ✅ ✓ Live (Adzuna) or ~ Estimated clearly labelled |
| Full-length cover letter (380+ words) | ✅ Prompt-enforced + auto-expansion retry |
| Agent guardrails | ✅ Prompt-injection screening on every untrusted input |
| Agent observability | ✅ `@traced` on all agents → `/api/ops/traces` |
| Agent evaluation | ✅ Rubric + ADK BuiltInCodeExecutor → `/api/ops/eval/*` |
| LangGraph pipeline | ✅ Typed `StateGraph` — `ProfilePipelineState`, `JobSearchState`, `CoachState` |
| Graph topology inspection | ✅ Mermaid via `/api/ops/graph/{profile\|jobs\|coach}` |
| MCP server | ✅ `mcp_server.py` exposes parse/search/coach as MCP tools over stdio |
| Automatic Gemini→Groq fallback | ✅ On **any** Gemini failure — quota, timeout, 5xx, blocked, empty or unparseable output — via one shared layer (`utils/llm.py`) with a per-provider circuit breaker |
| Never-blank profile form | ✅ Regex extracts email / phone / LinkedIn / GitHub when the model leaves them empty; works even if every LLM is down |
| Deadlines on slow AI calls | ✅ Every step has a time budget below the UI's timeout; slow GitHub/LinkedIn return a notice instead of hanging |
| Honest failures | ✅ No fabricated fallback data: failures show the real reason with **Retry** / **Continue without analysis** |
| LLM diagnostics | ✅ `GET /api/ops/llm-check` makes one tiny live call per provider and reports the real error (quota / auth / model retired / timeout) |
| **Recruiter candidate search** | ✅ Upload résumés → dedupe → hybrid search (BM25 + embeddings + skill coverage) → batched LLM rerank with explanations |
| Chrome extension (recruiter) | ✅ Manifest V3, TypeScript — grab a job description from the active tab and rank your pool |
| Ranking evaluation | ✅ nDCG / MRR / P@1 / keyword-trap rate on the production code (`scripts/eval_ranking.py`) |

---

## Quick Start

### Prerequisites
- Python 3.11+, Node.js 22+ (Active/Maintenance LTS — Node 18 and 20 have both reached end-of-life)
- A **Gemini API key** (free): https://aistudio.google.com/app/apikey

```bash
git clone https://github.com/ajaykesarwani/ai-career-copilot.git
cd ai-career-copilot
cp .env.example .env
# Edit .env — add GEMINI_API_KEY (required) + optional keys below
```

### Optional keys (all free)

| Variable | Where to get | What it unlocks |
|---|---|---|
| `GROQ_API_KEY` | https://console.groq.com/keys | Automatic fallback when Gemini returns a 429 (quota exceeded) |
| `ADZUNA_APP_ID` + `ADZUNA_APP_KEY` | https://developer.adzuna.com/ | Real, live job listings (250 calls/month free) |
| `GITHUB_TOKEN` | https://github.com/settings/tokens | 60 → 5,000 req/hr; **pinned repos** (requires auth) |
| `LINKEDIN_EMAIL` + `LINKEDIN_PASSWORD` | Your LinkedIn account | Full profile scrape via linkedin-api |

Provider order and all time budgets are tunable (`LLM_PROVIDERS`, `LLM_TIMEOUT_S`, `ANALYSE_BUDGET_S`, `RERANK_BLEND`, …) — see the commented section of `.env.example`.

Both `GEMINI_MODEL` and `GROQ_MODEL` are also configurable in `.env` — both providers retire model IDs periodically, so check `.env.example` for the current defaults and links to each provider's deprecation page if a call starts failing.

### Verify your setup

With the backend running, check that your keys and models actually work:

```bash
curl http://localhost:8000/api/ops/llm-check
```

It makes one tiny call to Gemini and one to Groq and reports `ok`, the latency, and — if a provider fails — the real error kind (`quota`, `auth`, `timeout`, `other`). Never returns your keys.

### Run with Docker (easiest)

```bash
docker-compose up --build
# Frontend: http://localhost:5173
# API docs: http://localhost:8000/docs
# Agent traces: http://localhost:8000/api/ops/traces
# Pipeline graphs: http://localhost:8000/api/ops/graph/profile
```

### Run without Docker

```bash
# Backend
cd backend
pip install -r requirements.txt
uvicorn main:app --reload --port 8000

# Frontend (separate terminal)
cd frontend
npm install && npm run dev
```

### Run the MCP server (optional)

`backend/mcp_server.py` exposes resume parsing, job search, and the career
coach as MCP tools over stdio, so any MCP-compatible client (e.g. Claude
Desktop) can call into this app directly:

```bash
cd backend
python mcp_server.py
```

Then point your MCP client's config at that command, e.g. for Claude Desktop's
`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "ai-career-copilot": {
      "command": "python",
      "args": ["/absolute/path/to/backend/mcp_server.py"]
    }
  }
}
```

---

## User Flow

```mermaid
sequenceDiagram
    actor User
    participant UI as React Frontend
    participant API as FastAPI
    participant Agents as Agent Pipeline
    participant Ext as External APIs

    User->>UI: Upload resume (PDF/DOCX)
    UI->>API: POST /api/profile/parse
    API->>Agents: layout_analyser (Gemini Vision)
    API->>Agents: ResumeParserAgent / AdkResumeParserAgent
    API-->>UI: Profile + resume_layout

    User->>UI: Enter GitHub + LinkedIn URLs
    UI->>API: POST /api/profile/socials
    API->>Ext: GitHub REST + GraphQL (pinned, README, contributions)
    API->>Ext: LinkedIn (linkedin-api → public HTML → paste)
    API-->>UI: Enriched profile (pinned repos, LinkedIn skills/experience)

    User->>UI: Set preferences (location, recency, role)
    UI->>API: POST /api/profile/analyse
    API->>Agents: LangGraph ProfilePipeline → ADK ProfileMerger
    API-->>UI: Analysis, strength score, skill gaps

    User->>UI: Click "Search Jobs"
    UI->>API: POST /api/jobs/search
    API->>Agents: LCJobRanker (LangChain ToolNode)
    Agents->>Ext: Adzuna API (real listings, location+recency filtered)
    Agents->>Agents: Gemini scores each posting (0-100 match)
    API-->>UI: Ranked jobs with Live/Estimated badges

    User->>UI: Select jobs → "Generate docs"
    UI->>API: POST /api/applications/generate
    API->>Agents: DocumentGeneratorAgent (tailored resume + 380w cover)
    API-->>UI: Text preview (resume · cover letter · notes)

    User->>UI: Click "📄 PDF" or "📝 Word"
    UI->>API: POST /api/applications/export (with resume_layout)
    API->>API: doc_export reproduces original layout
    API-->>User: Download file matching original style
```

---

## Recruiter Search & Chrome Extension

A second product surface on the same backend: recruiters upload a pool of resumes, then find the best match for a job description — from the web app (`/recruiter`) or straight from any job page via the Chrome extension.

```
resumes ─▶ extract text ─▶ strip injected lines ─▶ LLM parse ─▶ normalise ─▶ dedupe ─▶ batch-embed ─▶ index
           (concurrent · per-file errors · identical files skipped before the LLM call · append or replace)

JD / query ─▶ filters (min years, must-have skills)
           ─▶ score ALL candidates: BM25 (stemmed) + dense (numpy) + evidence-weighted skill coverage
           ─▶ shortlist (+ per-signal recall guard) ─▶ LLM rerank in batches of 8, grounded in coverage facts
           ─▶ blend 75 % LLM / 25 % retrieval ─▶ results with matched / missing skills, strengths, gaps
              └─ a batch fails → keeps retrieval score (partial) · all fail → stage-1 ranking (degraded)
```

| Concern | What it does | Where |
|---|---|---|
| **Requirement analysis** | Splits a JD into must-have / nice-to-have skills and min years; scores *demonstrated* skills 1.0 vs *only-listed* 0.25 | `backend/utils/jd_analysis.py` |
| **Dense retrieval** | Weighted multi-field cosine as numpy matrices (≈ 0.5 s for 5,000 candidates); batched embedding calls; cached query vectors | `utils/vector_index.py`, `utils/embeddings.py` |
| **Dedup** | Hash-blocked on email / LinkedIn slug / order-insensitive name; never merges on *name + title* alone | `utils/candidate_index.py` |
| **Retrieval** | Immutable inverted-index BM25 with light stemming; evidence fields weighted over self-reported skills | same |
| **Ranking pipeline** | Filters, fused scoring, recall guard, batched grounded rerank, blend, result cache | `utils/recruiter_ranker.py` |
| **LLM layer** | `utils/llm.py`: Gemini → Groq on *any* failure, circuit breaker, regex last resort; `GET /api/ops/llm-check` | `backend/utils/llm.py` |
| **Evaluation** | nDCG / MRR / P@1 / keyword-trap rate on the production code: `python scripts/eval_ranking.py --detail` | `backend/evaluation/` |
| **Web UI** | Filters, append-or-replace uploads, pool restored after refresh, cancel-stale searches, skill chips, strengths/gaps, contact links, CSV export (formula-injection-safe) | `frontend/src/pages/RecruiterSearch.jsx` |
| **Extension** | MV3, TypeScript, on-demand injection under `activeTab`, `JobPosting` JSON-LD first | `extension/` |

API: `POST /api/recruiter/upload?mode=replace|append` · `POST /rank` (`min_years`, `must_have`, `top_n`, `ranker_mode: llm | hybrid_no_llm`) · `POST /clarify` · `GET|DELETE /pool`. Responses carry `requirements`, `meta` (`stages`, `cache_hit`, `partial`, `degraded`, `filtered_out`) and, per candidate, `score`, `llm_score`, `retrieval_score`, `matched_skills`, `missing_skills`, `claimed_only_skills`, `strengths`, `gaps`, contact fields.

**Ranking modes.** *LLM* (default) shortlists with the deterministic signals, then reranks with Gemini→Groq. *Rank (No LLM)* returns the deterministic ranking only — free and fast, but scores are pool-relative match signals, not AI judgements. If both providers fail the LLM mode degrades to the deterministic ranking and says so (`meta.degraded`).

**Why skills count as "demonstrated" vs "listed only".** A project manager who *lists* React must not outrank an engineer who *does* React work. Skills found in a role title, summary or projects count fully; skills only in the skills list count a quarter; skills implied by the work (Next.js ⇒ React, Helm ⇒ Kubernetes, Apex ⇒ Salesforce) count as demonstrated. The offline evaluation includes this exact case.

Design trade-offs, measurements and the scale path to ~1M records: [`ARCHITECTURE_DECISIONS.md`](ARCHITECTURE_DECISIONS.md).

### Chrome extension

```bash
cd extension
npm ci
npm run build          # typecheck + bundle → dist/popup.js
```

Then `chrome://extensions` → enable *Developer mode* → *Load unpacked* → select the `extension/` folder.
Open a job posting, click the icon, **Grab from page**, **Find top N**.

- The backend URL defaults to `http://localhost:8000`. For a hosted backend enter its `https://` URL; Chrome will ask you to approve *that origin* the first time (least privilege — the manifest only ships `localhost`).
- Upload candidates in the web app first; the extension ranks against the current pool.

---

## Development & Testing

```bash
# Backend (Python 3.11+)
cd backend
pip install -r requirements.txt -r requirements-dev.txt
ruff check .
pytest                      # 179 tests — no API keys or network needed
cd .. && python scripts/eval_ranking.py --detail   # ranking-quality report

# Extension (29 tests)
cd extension
npm ci && npm run typecheck && npm test && npm run build

# Frontend (helper unit tests + production build)
cd frontend && npm ci && npm test && npm run build
```

CI (`.github/workflows/ci.yml`) runs all three on every push and PR. Tests never call a real LLM: the provider functions are stubbed, so the suite covers the Gemini→Groq fallback chain, the degraded mode, and **stalled-provider** scenarios (a hung Gemini must not push any endpoint past its deadline) deterministically. The CI job also runs the ranking-quality evaluation.

> Not covered by automated tests: live Gemini/Groq calls and a real Chrome session. Use `/api/ops/llm-check` and the manual extension steps above to verify those on your machine.

---

## Project Structure

```
ai-career-copilot/
├── backend/
│   ├── main.py                      FastAPI app + CORS + router mounting
│   ├── mcp_server.py                Exposes parse/search/coach as MCP tools over stdio
│   ├── requirements.txt             All Python deps (incl. google-adk, langgraph)
│   ├── agents/
│   │   ├── base.py                  Provider call functions (Gemini w/ SDK deadline + no hidden retry, Groq) + BaseAgent
│   │   ├── resume_parser.py         Agent 1: text extraction + contact parsing
│   │   ├── github_agent.py          Agent 2: REST + GraphQL + README + contributions
│   │   ├── linkedin_agent.py        Agent 3: 3-tier LinkedIn enrichment
│   │   ├── merger_agent.py          Agent 4: multi-source merge + strength score
│   │   ├── job_ranker.py            Agent 5: Adzuna tool + Gemini ranking
│   │   ├── doc_generator.py         Agent 6: tailored resume/cover/notes
│   │   ├── coach_agent.py           Agent 7: interview coach (streaming)
│   │   ├── adk_agents.py            ADK: LlmAgent, InMemoryRunner, BuiltInCodeExecutor
│   │   ├── pipeline_graph.py        LangGraph: ProfilePipeline, JobPipeline, CoachGraph
│   │   └── lc_job_ranker.py         LangChain: @tool, ToolNode, AIMessage, ToolMessage
│   ├── routers/
│   │   ├── profile.py               /api/profile — parse + socials + analyse
│   │   ├── jobs.py                  /api/jobs — 3-tier search
│   │   ├── applications.py          /api/applications — generate + layout-aware export
│   │   ├── coach.py                 /api/coach — LangGraph primary + streaming fallback
│   │   ├── ops.py                   /api/ops — traces, stats, graphs, eval
│   │   └── recruiter.py             /api/recruiter — upload, clarify, rank (thin HTTP layer)
│   ├── tests/                       179 pytest tests: search core, ranker, LLM layer, timeouts, API (LLMs stubbed)
│   ├── evaluation/                  Golden set + harness: nDCG / MRR / P@1 on the production ranker
│   ├── pyproject.toml               pytest + ruff config
│   ├── requirements-dev.txt         pytest, pytest-asyncio, ruff
│   ├── models/
│   │   └── schemas.py               Pydantic: CandidateProfile, ResumeLayout, Job, …
│   └── utils/
│       ├── resume_parser.py         PyPDF2 + Gemini Vision OCR fallback
│       ├── layout_analyser.py       Gemini Vision → ResumeLayout detection
│       ├── doc_export.py            Layout-aware PDF (ReportLab) + DOCX (python-docx)
│       ├── job_search_tool.py       Adzuna API — country routing, recency, location
│       ├── llm.py                   Provider-agnostic LLM chain: error classification, circuit breaker, JSON fall-through
│       ├── heuristic_parser.py      Regex extraction of contacts / name / skills (no LLM, no quota)
│       ├── candidate_index.py       Pure search core: normalise, blocked dedup, stemmed BM25, implied skills
│       ├── candidate_store.py       Atomic immutable pool + index snapshots (BM25 + vectors + skill terms)
│       ├── jd_analysis.py           JD → must/nice skills + min years; evidence-weighted skill coverage
│       ├── vector_index.py          numpy dense retrieval (multi-field cosine)
│       ├── embeddings.py            Batched embedding client, query cache, model pinning
│       ├── recruiter_ranker.py      Filters, fused scoring, recall guard, batched grounded LLM rerank, cache
│       ├── ranking_metrics.py       nDCG / MRR / precision / trap-rate
│       ├── guardrails.py            Prompt-injection screening (input + output)
│       ├── observability.py         @traced + ring buffer + stats
│       └── eval_harness.py          Rubric scoring for cover letters, resumes, jobs
├── frontend/
│   └── src/
│       ├── pages/
│       │   ├── ProfilePage.jsx      4-step onboarding with OCR + layout badges
│       │   ├── RecruiterSearch.jsx  Upload pool, filters, ranked results with explanations, CSV export
│       │   ├── JobsPage.jsx         Live/Estimated badges, location/recency header
│       │   ├── ApplicationsPage.jsx Queue + PDF/DOCX download buttons
│       │   └── CoachPage.jsx        Streaming coach, 4 modes, quick prompts
│       ├── components/
│       │   ├── Sidebar.jsx          Pinned repos, LinkedIn status, layout badge
│       │   ├── Pipeline.jsx         5-step agent progress visualiser
│       │   └── UI.jsx               Shared primitives (Card, Btn, Tabs, AgentMsg…)
│       ├── lib/recruiterUtils.js    Pure helpers (skill parsing, CSV export, funnel text) + node:test tests
│       └── hooks/
│           ├── useStore.jsx          Global state (layout, pinned repos, li_structured)
│           └── useApi.js             API client (exportDoc passes resume_layout)
├── extension/                       MV3 Chrome extension (TypeScript, esbuild, vitest)
│   └── src/                         jd-extractor.ts · api.ts · popup.ts · types.ts
├── scripts/eval_ranking.py          Offline ranking-quality report (real code, golden set)
├── ARCHITECTURE_DECISIONS.md        Trade-offs, measurements, scale path
├── .github/workflows/ci.yml         backend + extension + frontend
├── deployment/
│   ├── deploy.sh                    Cloud Run one-command deploy
│   ├── render.yaml                  Render.com blueprint
│   └── README.md                    Detailed deploy guide
├── Dockerfile
├── docker-compose.yml
├── .dockerignore                    Keeps node_modules/.git/.env out of build contexts
└── .env.example                     All env vars documented
```

---

## Troubleshooting

| Symptom | Likely cause → what to do |
|---|---|
| Profile fields come back blank | Check the backend log for `LLM provider … failed`. Run `GET /api/ops/llm-check` to see whether Gemini and/or Groq are failing and why. Contact details are still filled by regex even if both are down. |
| `503 … high demand` / `429 quota` in the log | Gemini is overloaded or out of quota. The app falls back to Groq automatically (`LLM answered via fallback provider groq`) and pauses Gemini briefly. Requests are slower, not broken. |
| "GitHub enrichment timed out" | The server hit its time budget (`GITHUB_BUDGET_S`) and returned your profile unchanged with a notice. Retry; add `GITHUB_TOKEN` for higher GitHub rate limits. |
| "The AI analysis couldn't be completed" | Both AI paths failed or ran out of the `ANALYSE_BUDGET_S` budget. Your profile is saved — use **Retry analysis** or **Continue without analysis**. The log lines starting `analysis path` say why. |
| Groq returns empty output | `openai/gpt-oss-*` are *reasoning* models and can spend their token budget thinking. Set `GROQ_MODEL` to a non-reasoning model (e.g. `llama-3.3-70b-versatile`) if `llm-check` shows empty content. |
| A model call starts failing with "model not found" | Providers retire model IDs. Update `GEMINI_MODEL` / `GROQ_MODEL` (see `.env.example`). |
| Extension says it can't reach the server | Enter the backend URL (`https://…` for hosted, `http://localhost:8000` locally) and approve the permission prompt. Upload résumés in the web app first. |

---

## Known limitations

Stated plainly, so nobody discovers them in a demo:

- **Single-tenant, in-memory candidate pool.** One upload replaces (or appends to) the pool for *everyone* using the server, and it is lost on restart. Fine for a demo or a single recruiter; a multi-user deployment needs per-organisation storage (Postgres + pgvector / OpenSearch). The seam is `utils/candidate_store.py`.
- **No authentication** on the API; candidate data (including contact details) is returned to any caller.
- **Skill matching is vocabulary-based.** Requirements are detected from a ~130-term seed list plus skills seen in the uploaded pool. A skill outside both is not extracted from a JD, so it cannot be reported as "missing". Skills written as phrases or with separators (e.g. `Compensation/payroll`, `ADP Payroll System`) are matched as whole strings, so they may not satisfy a bare requirement like `payroll`. Treat the matched / missing chips as a guide, not ground truth.
- **Domain bias of the seed vocabulary:** it is technology-heavy. Non-tech domains rely on skills present in the pool.
- **"No LLM" scores are pool-relative match signals**, not absolute grades; with a very homogeneous pool the semantic component contributes little.
- **Anonymised résumé datasets have no names**, so candidates appear as "Unnamed candidate" with their title and file name.
- **Ranking quality is measured on a small golden set** (22 candidates, 4 scenarios) as a regression guard — not a claim about accuracy on your data. The embedding variant in that harness uses hand-made vectors. Measure on real, recruiter-labelled data before relying on it.
- **`google-generativeai` is end-of-life** upstream; migrating to `google-genai` is future work.
- No consent / retention / deletion workflow and no bias audit for candidate data — required before processing real candidates in production.

---

## Deploy

### Google Cloud Run
```bash
export GCP_PROJECT_ID=your-project
export GEMINI_API_KEY=AIza-...
export ADZUNA_APP_ID=...  ADZUNA_APP_KEY=...
chmod +x deployment/deploy.sh && ./deployment/deploy.sh
```

### Render.com
Push to GitHub → New Blueprint → point to repo → add env vars → Deploy.
Free tier available; both services deploy in ~3 minutes.