# Architecture and graph design

## Layers

```mermaid
flowchart LR
  UI[React + Vite] --> API[FastAPI]
  API --> G[LangGraph StateGraph]
  G --> L[Groq GPT OSS 20B]
  G --> T[LangChain Adzuna tool]
  T --> A[Adzuna API]
  G --> C[InMemorySaver]
```

React owns the hiring-request form and the two review screens. FastAPI owns run IDs and maps start, status, resume, and report requests to graph operations. LangGraph owns workflow state and pause/resume. Groq produces typed plans and analysis, while Python computes numeric aggregates.

## Graph path

```mermaid
flowchart TD
  S([Start]) --> I[intake_request]
  I --> C[check_clarity]
  C -->|unclear| H{{clarification interrupt}}
  C -->|clear| P[plan_search]
  H --> P
  P --> A{{search plan approval interrupt}}
  A -->|cancel| X([End])
  A -->|approved or edited| F[fetch_jobs]
  F --> Q{Enough relevant postings?}
  Q -->|no, fewer than 2 retries| B[broaden_search]
  B --> F
  Q -->|yes or retries exhausted| D[prepare_batches]
  D -->|Send per batch| W[analyse_batch]
  W --> R[aggregate_results]
  R --> M[generate_brief]
  M --> E([End])
```

Clarification and search-plan approval are distinct human pauses. The node that calls `interrupt()` performs no API calls before pausing. LangGraph restarts that node when it resumes, so the code after the interrupt applies the human response; side effects remain in later nodes.

## Typed state fields

`ResearchState` keeps the working data needed across nodes:

- `hiring_request`: validated role, location, seniority, work mode, currency, and context.
- `clarity`, `questions_asked`, `answers`: ambiguity decision and human clarification trail.
- `search_plan`, `approval_status`: proposed and approved Adzuna search parameters.
- `retry_count`, `search_history`: broadening limit and search audit trail.
- `raw_postings`, `postings`, `relevant_postings`, `posting_count`: source payloads and normalized, deduplicated, role-matched jobs.
- `batches`, `batch_results`: analysis work; batch results use an append reducer so `Send` workers can return independently.
- `aggregate`: Python-calculated volume, recency, employer, salary, and skill metrics.
- `brief`, `markdown_report`: validated Pydantic report and rendered Markdown.
- `run_status`, `assumptions`, `error`: lifecycle and limitations shown to the caller.

## Human pause and resume

FastAPI creates a UUID when `POST /research` is called and supplies it as the graph's `thread_id`. If LangGraph interrupts, the API returns the interrupt payload and status. The frontend collects clarification answers or an approved/edited plan and sends it to `POST /research/{id}/resume`. The API invokes `Command(resume=...)` with the same `thread_id`, retrieving the checkpoint from `InMemorySaver`.

## Parallel batches and evidence

When there are more than 200 relevant postings, `prepare_batches` divides them into groups of 100 and dispatches each group to `analyse_batch` with `Send`. Each structured result contains canonical skill names and the posting IDs supporting each mention. Python unions those IDs per skill, which counts a skill no more than once per posting. Python also calculates salary medians, percentiles, disclosure share, counts, and recency. The LLM writes narrative only from those supplied metrics.

Confidence tags are assigned in Python from supporting-posting counts: High requires at least 50 postings and at least 30% of the analysed sample; Medium requires at least 15 postings and at least 10%; thinner evidence is Low. This is a simple, explainable prototype rubric, not a calibrated statistical confidence interval.

## Deployment and failure limits

Local development uses `InMemorySaver`; a restart loses pending runs. The Render Blueprint is for a small prototype. Persistent multi-user deployment needs a database-backed LangGraph checkpointer and session/authentication controls. The Adzuna client applies request timeouts, handles rate-limit and HTTP failures with sanitized errors, and has a maximum search of 500 postings per pass. Broadening is limited to two attempts. Groq/schema failures stop the run with a generic API error and a backend log entry; raw credentials are not included in returned error text.
