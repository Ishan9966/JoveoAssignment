# Talent Market Scout — assessment write-up

## Architecture

The application has a React + Vite frontend, a FastAPI service, and a LangGraph `StateGraph`. FastAPI starts and resumes a graph run, while LangGraph owns the workflow and its typed `ResearchState`. The graph calls Groq GPT OSS 20B for clarification, search planning, skill extraction, and evidence-based narrative. A LangChain `@tool` wraps Adzuna job search and is bound to the Groq model for tool calling. Python performs deduplication, salary statistics, employer counts, recency, and skill-frequency aggregation.

## Human review and state

The graph checks whether the request is specific enough. If it is unclear, it interrupts with up to three questions. The frontend submits the answers to the same run ID, and FastAPI resumes it with `Command(resume=...)` and the same LangGraph `thread_id`. A second, separate interrupt presents the search plan before Adzuna is called. The user can approve the plan or edit its JSON. A checkpointer is required for these pauses; local development uses `InMemorySaver`.

## Robustness and limits

Search results are normalized and deduplicated. If fewer than the configured minimum are found, the graph broadens the date window and removes optional refinements, with no more than two retries. More than 200 relevant postings are split into 100-posting batches and analysed concurrently via LangGraph `Send`. Salary, employer, volume, and recency statistics are deterministic. LLM-generated skill mentions cite posting IDs, and the aggregator counts each skill once per posting. Reports preserve the questions, answers, assumptions, evidence counts, and Adzuna attribution.

Adzuna returns only a snippet of the job description. Its salary fields may lack a pay-period label; unlabelled values are treated as annual, explicitly hourly values are annualized at 2,080 hours, and Adzuna-predicted salaries are excluded from salary percentiles. India/INR is the only configured market. Job-posting data describes advertised demand and does not directly measure candidate supply, so hiring outlook is directional. `InMemorySaver` loses runs on process restart; deployed persistent sessions need a database-backed checkpointer, plus authentication and multi-user protections.

## Next steps with more time

Add a persistent checkpointer, authentication, structured operational logging, richer Adzuna filters, and a second market with explicit currency conversion. Run live sample searches, review skills against source postings, and save the resulting JSON and Markdown under `samples/`. Add automated tests for interrupt/resume, search broadening, deduplication, salary calculations, and large-batch aggregation before production use.
