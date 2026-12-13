# Joveo Talent Market Scout

A research prototype that turns a hiring request into an evidence-backed talent market brief for India. It uses Adzuna postings for source data, Groq for clarification/search planning and language analysis, and LangGraph to coordinate the work and human review steps.

## What it does

- Accepts a role and location, with optional seniority, work mode, currency, and context.
- Asks up to three clarification questions when the request is materially ambiguous.
- Shows a search plan for review before calling Adzuna.
- Fetches and deduplicates real postings, then broadens the date window and query scope at most twice when results are sparse.
- Computes salary percentiles, posting counts, recency, and employer counts in Python. Groq extracts normalized skill mentions and writes evidence-bound narrative.
- Uses LangGraph `Send` to analyse batches in parallel when more than 200 relevant postings are found.
- Returns a typed JSON brief and a readable Markdown report.

## Requirements

- Python 3.11 or newer
- Node.js 20 or newer
- A Groq API key
- Adzuna API app ID and key

The app targets Adzuna's India market and reports INR. Adzuna's free credentials are intended for evaluation; review [Adzuna's API terms](https://developer.adzuna.com/docs/terms_of_service) before using or publishing research outputs. Reports attribute the source to the Adzuna API.

## Local setup

1. Copy `.env.example` to `.env` and fill in `GROQ_API_KEY`, `ADZUNA_APP_ID`, and `ADZUNA_APP_KEY`. The settings also accept `APP_ID` and `ADZUNA_API_ID` for the ID, or `ADZUNA_API_KEY` for the Adzuna key. Keep `.env` private; it is ignored by Git.
2. Create and activate a virtual environment, then install the backend dependencies:

   ```powershell
   py -3.11 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

3. Start the API from the repository root:

   ```powershell
   uvicorn backend.app.main:app --reload
   ```

   The API is at `http://localhost:8000`; interactive endpoint documentation is at `http://localhost:8000/docs`.

4. In another terminal, start the React interface:

   ```powershell
   cd frontend
   npm install
   npm run dev
   ```

   Open the Vite URL shown in the terminal (usually `http://localhost:5173`).

## Provider smoke check

To verify the `.env` credentials without running a full market search, run:

```powershell
.\.venv\Scripts\python.exe -m backend.scripts.verify_integrations
```

This makes one Adzuna request for at most one result and one Groq structured-output request. It prints provider status only, not credentials or posting details.

## API shape

- `POST /research` starts a run and returns its ID, status, and any pending human-review payload.
- `GET /research/{run_id}/status` returns the current run state.
- `POST /research/{run_id}/resume` accepts `{"response": {...}}` for a clarification or approved search plan.
- `GET /research/{run_id}/report` returns the completed JSON and Markdown reports.
- `GET /health` is the deployment health check.

The same run ID is used as LangGraph's `thread_id`, so `Command(resume=...)` resumes its checkpoint rather than starting another research run.

## State and graph

See [the architecture notes](docs/architecture.md) for the graph flow, state fields, and interrupt lifecycle. `InMemorySaver` is used for local development; runs are lost when the backend process restarts. Before a multi-instance or restart-safe deployment, replace it with a persistent checkpointer and configure the deployment origin.

## Samples and write-up

The `samples/` folder contains the two example request inputs. Final JSON and Markdown reports should be saved there after real Adzuna runs. See [samples/README.md](samples/README.md) and [the one-page write-up](docs/one-page-writeup.md).

## Deployment

The repository supports a single-origin Vercel deployment through `index.py` and `vercel.json`. Vercel builds the React client and serves it from the FastAPI app. Set `GROQ_API_KEY` and the Adzuna app ID/key in Vercel's project environment settings, and connect a Neon database for persistent state. Neon supplies `DATABASE_URL`; the app also accepts `CHECKPOINT_DATABASE_URL`. The app uses LangGraph's PostgreSQL checkpointer when configured, and falls back to `InMemorySaver` only for local development. The run state then survives function restarts and can be resumed across instances.

The `backend/render.yaml` Blueprint remains available for a Render deployment. It uses Render's free web-service plan and static site, with service URLs linked through Blueprint references.

## Known limitations

- Only the India (`in`) Adzuna market and INR reporting are enabled in this release; no foreign-exchange conversion is performed.
- Adzuna supplies a description snippet rather than a complete job description, so skill extraction can miss requirements from the full listing.
- Salary fields marked as predicted are excluded from salary percentiles and salary reporting share. When the source omits a pay period, the prototype treats the value as annual; hourly values explicitly labelled as hourly use 2,080 hours per year. These assumptions are included in run notes.
- A job-posting sample measures advertised demand, not the number of available candidates. Hiring outlook is directional and should not be read as a direct measure of talent supply.
- Search results and job availability change over time. A report is a snapshot of the postings returned for that run.
- Authentication, persistent storage, and multi-user deployment hardening are not included.
