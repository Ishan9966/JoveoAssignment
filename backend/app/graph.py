from __future__ import annotations

import json
import math
import os
import operator
import re
from collections import Counter
from statistics import median
from typing import Annotated, Any, Literal, TypedDict

from langchain_groq import ChatGroq
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, Send, interrupt
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from .config import get_settings
from .jobs_tool import search_adzuna_jobs
from .postings import JobPosting, annualized_salary, normalize_and_deduplicate, recency_summary, relevant_postings
from .schemas import BatchAnalysis, ClarityAssessment, HiringRequest, Insight, MarketBrief, SearchPlan


class ResearchState(TypedDict, total=False):
    hiring_request: dict[str, Any]
    clarity: dict[str, Any]
    questions_asked: list[str]
    pending_clarification_questions: list[str]
    clarification_attempts: int
    answers: list[str]
    search_plan: dict[str, Any]
    approval_status: str
    retry_count: int
    search_history: list[dict[str, Any]]
    raw_postings: list[dict[str, Any]]
    postings: list[dict[str, Any]]
    relevant_postings: list[dict[str, Any]]
    posting_count: int
    batches: list[list[dict[str, Any]]]
    batch_results: Annotated[list[dict[str, Any]], operator.add]
    aggregate: dict[str, Any]
    brief: dict[str, Any]
    markdown_report: str
    run_status: str
    assumptions: list[str]
    error: str


class BatchInput(TypedDict):
    batch: list[dict[str, Any]]


ANALYSIS_BATCH_SIZE = 20
ANALYSIS_DESCRIPTION_LIMIT = 600


class NarrativeInsight(BaseModel):
    finding: str
    evidence_metric: Literal["relevant_postings", "salary_disclosure_count", "top_employer", "top_skill", "recent_postings"]


class MarketNarrative(BaseModel):
    summary: str = Field(description="Two or three evidence-led sentences about this role and location.")
    insights: list[NarrativeInsight] = Field(description="Findings grounded only in supplied metrics; cite the corresponding evidence metric.")
    outlook_label: Literal["Favourable", "Competitive", "Hard to fill"]
    outlook_reason: str


def _llm() -> ChatGroq:
    settings = get_settings()
    if not settings.groq_api_key:
        raise ValueError("Groq credentials are missing. Set GROQ_API_KEY in .env.")
    return ChatGroq(model=settings.groq_model, api_key=settings.groq_api_key, temperature=0)


def _parse_tool_result(result: str) -> dict[str, Any]:
    parsed = json.loads(result)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("postings"), list):
        raise ValueError("The Adzuna tool returned an unexpected response.")
    return parsed


def intake_request(state: ResearchState) -> dict[str, Any]:
    request = HiringRequest.model_validate(state["hiring_request"])
    assumptions = list(state.get("assumptions", []))
    if request.work_mode == "remote":
        assumptions.append("Remote was included as a search keyword; Adzuna's basic search does not provide a structured remote-work filter.")
    elif request.work_mode == "hybrid":
        assumptions.append("Hybrid was included as a search keyword; Adzuna's basic search does not provide a structured hybrid-work filter.")
    elif request.work_mode == "on_site":
        assumptions.append("Adzuna's basic search does not provide a structured on-site filter, so results may include other work modes.")
    return {"hiring_request": request.model_dump(), "assumptions": assumptions, "run_status": "checking_clarity", "retry_count": 0}


def check_clarity(state: ResearchState) -> dict[str, Any]:
    request = HiringRequest.model_validate(state["hiring_request"])
    assessor = _llm().with_structured_output(ClarityAssessment, method="json_schema")
    result = assessor.invoke([
        SystemMessage(content=(
            "Assess whether a talent market search can be scoped. Ask only if role or location is materially ambiguous, "
            "or the user supplied a contradiction. Ask at most three short questions. Missing optional seniority or work "
            "mode alone is not ambiguous; use reasonable defaults. Return clear=true when role and location identify a usable search."
        )),
        HumanMessage(content=request.model_dump_json()),
    ])
    if isinstance(result, dict):
        result = ClarityAssessment.model_validate(result)
    questions = result.questions[:3] if not result.is_clear else []
    if not result.is_clear and not questions:
        questions = ["What specific role or specialization should I search for?"]
    attempts = int(state.get("clarification_attempts", 0))
    pending = questions if not result.is_clear and attempts < 2 else []
    prior_questions = list(state.get("questions_asked", []))
    assumptions = list(state.get("assumptions", []))
    if not result.is_clear and not pending:
        assumptions.append("The request remained partly ambiguous after two clarification attempts; the search uses only the information confirmed by the user.")
    return {
        "clarity": result.model_dump(),
        "questions_asked": prior_questions + [item for item in pending if item not in prior_questions],
        "pending_clarification_questions": pending,
        "assumptions": assumptions,
        "run_status": "awaiting_clarification" if pending else "planning_search",
    }


def route_clarity(state: ResearchState) -> str:
    return "clarification" if state.get("pending_clarification_questions") else "plan_search"


def clarification(state: ResearchState) -> dict[str, Any]:
    # Keep this node side-effect free: LangGraph re-runs it when an interrupt resumes.
    response = interrupt({
        "type": "clarification",
        "questions": state.get("pending_clarification_questions", []),
        "request": state.get("hiring_request", {}),
    })
    if isinstance(response, str):
        answers = [response]
        updated_request: dict[str, Any] = {}
    else:
        response = response if isinstance(response, dict) else {}
        raw_answers = response.get("answers", [])
        answers = [str(item) for item in raw_answers] if isinstance(raw_answers, list) else [str(raw_answers)]
        updated_request = response.get("updated_request", {}) if isinstance(response.get("updated_request", {}), dict) else {}
    request = {**state.get("hiring_request", {}), **updated_request}
    if answers:
        updater = _llm().with_structured_output(HiringRequest, method="json_schema")
        revised = updater.invoke([
            SystemMessage(content=(
                "Update the hiring request using the user's clarification answers. Preserve existing information unless the answer changes it. "
                "Do not invent seniority, work mode, or requirements. The market is India and currency is INR."
            )),
            HumanMessage(content=json.dumps({
                "request": request,
                "questions": state.get("pending_clarification_questions", []),
                "answers": answers,
            }, ensure_ascii=False)),
        ])
        if isinstance(revised, dict):
            revised = HiringRequest.model_validate(revised)
        request = revised.model_dump()
    return {
        "hiring_request": HiringRequest.model_validate(request).model_dump(),
        "answers": list(state.get("answers", [])) + answers,
        "clarification_attempts": int(state.get("clarification_attempts", 0)) + 1,
        "run_status": "planning_search",
    }


def plan_search(state: ResearchState) -> dict[str, Any]:
    request = HiringRequest.model_validate(state["hiring_request"])
    planner = _llm().with_structured_output(SearchPlan, method="json_schema")
    plan = planner.invoke([
        SystemMessage(content=(
            "Create a practical Adzuna search plan for the hiring request. Use a small, relevant set of title variants, "
            "keywords, and filters. Use only these supported filter names: full_time, part_time, permanent, contract. "
            "Select a filter only if the user requested it. India is the only configured market (country code in). Default target is 100 postings; "
            "never exceed 500. The location should be the requested location. Do not invent market findings."
        )),
        HumanMessage(content=request.model_dump_json()),
    ])
    if isinstance(plan, dict):
        plan = SearchPlan.model_validate(plan)
    plan.country = "in"
    plan.location = request.location
    return {"search_plan": plan.model_dump(), "run_status": "awaiting_plan_approval"}


def approve_plan(state: ResearchState) -> dict[str, Any]:
    # The plan was generated in the prior node, so resumption does not repeat model work.
    response = interrupt({"type": "search_plan_approval", "plan": state.get("search_plan", {})})
    response = response if isinstance(response, dict) else {"action": "approve"}
    action = str(response.get("action", "approve")).lower()
    if action == "cancel":
        return {"approval_status": "cancelled", "run_status": "cancelled"}
    candidate = response.get("plan")
    plan = SearchPlan.model_validate(candidate) if isinstance(candidate, dict) else SearchPlan.model_validate(state["search_plan"])
    plan.country = "in"
    return {
        "search_plan": plan.model_dump(),
        "approval_status": "approved" if action == "approve" else "edited_and_approved",
        "run_status": "fetching_postings",
    }


def route_approval(state: ResearchState) -> str:
    return "fetch_jobs" if state.get("approval_status") != "cancelled" else "finish_cancelled"


def fetch_jobs(state: ResearchState) -> dict[str, Any]:
    plan = SearchPlan.model_validate(state["search_plan"])
    request = HiringRequest.model_validate(state["hiring_request"])
    query = plan.title_variants[0]
    alternatives = plan.title_variants[1:8] + plan.keywords[:6]
    if request.work_mode in {"remote", "hybrid"}:
        alternatives.append(request.work_mode)
    what_or = " ".join(alternatives)[:180]
    model = _llm().bind_tools([search_adzuna_jobs], tool_choice="required")
    answer = model.invoke([
        SystemMessage(content=(
            "Use the search_adzuna_jobs tool exactly once. Search the approved role and location only. "
            "Do not search another country. Set max_results to the approved target count."
        )),
        HumanMessage(content=json.dumps({
            "what": query, "what_or": what_or, "where": plan.location,
            "max_results": plan.target_count, "max_days_old": plan.date_range_days,
        })),
    ])
    calls = getattr(answer, "tool_calls", [])
    if not calls:
        raise RuntimeError("Groq did not request the required Adzuna search tool.")
    call_args = calls[0].get("args", {})
    # Constrain model-generated arguments to the approved plan before the network call.
    safe_what = query[:180]
    safe_what_or = what_or
    safe_where = plan.location[:120]
    safe_limit = plan.target_count
    safe_days = plan.date_range_days
    filter_names = {item.casefold() for item in plan.filters}
    if isinstance(call_args, dict):
        proposed = str(call_args.get("what", ""))
        allowed = {item.casefold() for item in plan.title_variants + plan.keywords}
        if proposed and proposed.casefold() in allowed:
            safe_what = proposed[:180]
        if str(call_args.get("where", "")).casefold() == plan.location.casefold():
            safe_where = plan.location[:120]
    tool_output = search_adzuna_jobs.invoke({
        "what": safe_what, "where": safe_where, "country": "in", "what_or": safe_what_or,
        "max_results": safe_limit, "max_days_old": safe_days,
        "full_time": "full_time" in filter_names,
        "part_time": "part_time" in filter_names,
        "permanent": "permanent" in filter_names,
        "contract": "contract" in filter_names,
    })
    fetched = _parse_tool_result(str(tool_output))
    currency = request.currency
    all_raw = list(state.get("raw_postings", [])) + fetched["postings"]
    postings = normalize_and_deduplicate(all_raw, currency)
    relevant = relevant_postings(postings, plan.title_variants)
    history = list(state.get("search_history", []))
    history.append({"query": safe_what, "alternatives": safe_what_or, "location": safe_where, "retrieved": fetched["retrieved"], "unique": len(postings)})
    return {
        "raw_postings": all_raw,
        "postings": [item.model_dump() for item in postings],
        "relevant_postings": [item.model_dump() for item in relevant],
        "posting_count": len(relevant),
        "search_history": history,
        "run_status": "checking_search_coverage",
    }


def route_sufficiency(state: ResearchState) -> str:
    plan = SearchPlan.model_validate(state["search_plan"])
    count = int(state.get("posting_count", 0))
    minimum = min(20, max(5, math.ceil(plan.target_count * 0.2)))
    if count >= minimum or int(state.get("retry_count", 0)) >= 2:
        return "prepare_batches"
    return "broaden_search"


def broaden_search(state: ResearchState) -> dict[str, Any]:
    plan = SearchPlan.model_validate(state["search_plan"])
    request = HiringRequest.model_validate(state["hiring_request"])
    attempt = int(state.get("retry_count", 0)) + 1
    # Broaden the time window first, then remove optional refinements while preserving role and place.
    if attempt == 1:
        plan.date_range_days = max(plan.date_range_days, 90)
        plan.keywords = []
    else:
        plan.date_range_days = 365
        plan.title_variants = [request.role]
        plan.keywords = []
        plan.filters = []
    return {
        "search_plan": plan.model_dump(),
        "retry_count": attempt,
        "run_status": "broadening_search",
        "assumptions": list(state.get("assumptions", [])) + [f"Search broadened automatically (attempt {attempt} of 2) because too few relevant postings were found."],
    }


def prepare_batches(state: ResearchState) -> dict[str, Any]:
    postings = state.get("relevant_postings", [])
    batches = [
        postings[index:index + ANALYSIS_BATCH_SIZE]
        for index in range(0, len(postings), ANALYSIS_BATCH_SIZE)
    ]
    if not batches:
        batches = [[]]
    return {"batches": batches, "batch_results": [], "run_status": "analysing_market"}


def _compact_batch(batch: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": posting.get("id"),
            "title": posting.get("title"),
            "description": (posting.get("description") or "")[:ANALYSIS_DESCRIPTION_LIMIT],
        }
        for posting in batch
    ]


def dispatch_batches(state: ResearchState) -> list[Send]:
    return [Send("analyse_batch", {"batch": batch}) for batch in state.get("batches", [[]])]


def analyse_batch(state: BatchInput) -> dict[str, Any]:
    batch = state.get("batch", [])
    if not batch:
        return {"batch_results": [{"skill_mentions": [], "notable_patterns": []}]}
    compact = _compact_batch(batch)
    extractor = _llm().with_structured_output(BatchAnalysis, method="json_schema")
    result = extractor.invoke([
        SystemMessage(content=(
            "Extract skill requirements and recurring patterns from these job postings. Merge obvious aliases "
            "(for example Postgres/PostgreSQL). A skill mention must cite posting IDs that actually contain it. "
            "Count a skill at most once for a given posting. Ignore generic words such as communication unless clearly required."
        )),
        HumanMessage(content=json.dumps(compact, ensure_ascii=False)),
    ])
    if isinstance(result, dict):
        result = BatchAnalysis.model_validate(result)
    valid_ids = {str(item.get("id")) for item in batch}
    cleaned_mentions = [
        mention.model_copy(update={"posting_ids": [pid for pid in mention.posting_ids if pid in valid_ids]})
        for mention in result.skill_mentions
    ]
    return {"batch_results": [{
        "skill_mentions": [item.model_dump() for item in cleaned_mentions],
        "notable_patterns": result.notable_patterns,
    }]}


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def aggregate_results(state: ResearchState) -> dict[str, Any]:
    request = HiringRequest.model_validate(state["hiring_request"])
    postings = [JobPosting.model_validate(item) for item in state.get("relevant_postings", [])]
    salary_pairs = [
        annualized_salary(item) for item in postings
        if item.salary_currency == request.currency and item.salary_is_predicted is False
    ]
    salaries = [((low + high) / 2) for pair in salary_pairs if pair is not None for low, high in [pair]]
    salary_records = [
        item for item in postings
        if annualized_salary(item) is not None and item.salary_currency == request.currency and item.salary_is_predicted is False
    ]
    predicted_salary_count = sum(
        1 for item in postings if annualized_salary(item) is not None and item.salary_currency == request.currency and item.salary_is_predicted is True
    )
    unknown_salary_flag_count = sum(
        1 for item in postings if annualized_salary(item) is not None and item.salary_currency == request.currency and item.salary_is_predicted is None
    )
    employers = Counter(item.company for item in postings if item.company)
    skills: dict[str, set[str]] = {}
    patterns: list[str] = []
    for batch_result in state.get("batch_results", []):
        patterns.extend(batch_result.get("notable_patterns", []))
        for mention in batch_result.get("skill_mentions", []):
            normalized = re.sub(r"\s+", " ", str(mention.get("skill", "")).strip()).title()
            if not normalized:
                continue
            key = normalized.casefold()
            key = {"postgres": "postgresql", "nodejs": "node.js", "js": "javascript"}.get(key, key)
            skills.setdefault(key, set()).update(str(pid) for pid in mention.get("posting_ids", []))
    skill_counts = sorted(
        ({"skill": key.title(), "count": len(posting_ids)} for key, posting_ids in skills.items()),
        key=lambda item: (-item["count"], item["skill"]),
    )
    count = len(postings)
    total = len(state.get("postings", []))
    recency = recency_summary(postings)
    metrics = {
        "relevant_postings": count,
        "unique_postings_fetched": total,
        "salary_disclosure_count": len(salary_records),
        "salary_disclosure_share": round(len(salary_records) / count, 4) if count else 0.0,
        "predicted_salary_count": predicted_salary_count,
        "unknown_salary_prediction_flag_count": unknown_salary_flag_count,
        "salary_currency": request.currency,
        "salary_period": "annual",
        "salary_min": min((pair[0] for pair in salary_pairs if pair is not None), default=None),
        "salary_p25": _percentile(salaries, 0.25),
        "salary_median": median(salaries) if salaries else None,
        "salary_p75": _percentile(salaries, 0.75),
        "salary_max": max((pair[1] for pair in salary_pairs if pair is not None), default=None),
        "top_employers": [{"name": name, "count": count} for name, count in employers.most_common(10)],
        "top_skills": skill_counts[:15],
        "recency": recency,
        "recent_postings": recency["last_7_days"] + recency["last_30_days"],
        "analysis_batches": len(state.get("batches", [])),
        "batch_parallelism_used": count > 200,
        "notable_patterns": list(dict.fromkeys(patterns))[:12],
    }
    assumptions = list(state.get("assumptions", []))
    salary_values = [item for item in postings if annualized_salary(item) is not None and item.salary_currency == request.currency]
    if salary_values:
        assumptions.append("Salary share includes only postings explicitly marked non-predicted by Adzuna; predicted or unflagged values are excluded. Salary values with no explicit period were treated as annual; explicitly hourly values use 2,080 hours per year.")
    return {"aggregate": metrics, "assumptions": assumptions, "run_status": "writing_market_brief"}


def _confidence(count: int, total: int) -> str:
    if total >= 50 and count / max(total, 1) >= 0.3:
        return "High"
    if total >= 15 and count / max(total, 1) >= 0.1:
        return "Medium"
    return "Low"


def _markdown(brief: MarketBrief) -> str:
    metrics = brief.metrics
    salary_low = metrics.get("salary_p25")
    salary_high = metrics.get("salary_p75")
    salary_line = "Salary data was not disclosed in enough postings to calculate a band."
    if isinstance(salary_low, (int, float)) and isinstance(salary_high, (int, float)):
        salary_line = f"Middle 50%: {brief.recommendations.salary_currency} {salary_low:,.0f}–{salary_high:,.0f} per year."
    skills = ", ".join(item for item in brief.recommendations.top_skills) or "No skill pattern was strong enough to report."
    lines = [
        f"# Talent Market Brief: {brief.role} — {brief.location}",
        "",
        "## Summary",
        brief.summary,
        "",
        "## Market snapshot",
        f"- Relevant postings analysed: {metrics.get('relevant_postings', 0)}",
        f"- Employers hiring: {len(metrics.get('top_employers', []))}",
        f"- Salary disclosed: {metrics.get('salary_disclosure_count', 0)} postings ({metrics.get('salary_disclosure_share', 0):.0%})",
        f"- {salary_line}",
        "",
        "## Insights",
    ]
    lines.extend(
        f"- **{insight.confidence}** ({insight.supporting_postings} postings): {insight.finding}"
        for insight in brief.insights
    )
    lines += [
        "",
        "## Recommendations",
        f"- Suggested title: {brief.recommendations.suggested_job_title}",
        f"- Salary band: {salary_line}",
        f"- Emphasize these skills: {skills}",
        "",
        "## Hiring outlook",
        f"**{brief.hiring_outlook.label}** — {brief.hiring_outlook.reason}",
        "",
        "## Run notes",
        f"- Postings analysed: {brief.run_notes.postings_analysed}",
    ]
    if brief.run_notes.questions_asked:
        lines.append("- Questions asked: " + " | ".join(brief.run_notes.questions_asked))
        lines.append("- Answers: " + " | ".join(brief.run_notes.answers))
    if brief.run_notes.assumptions:
        lines.extend(f"- Assumption: {item}" for item in brief.run_notes.assumptions)
    lines += ["", "## Data source", "Job posting data: [The Adzuna API](https://www.adzuna.com/)."]
    return "\n".join(lines)


def generate_brief(state: ResearchState) -> dict[str, Any]:
    request = HiringRequest.model_validate(state["hiring_request"])
    plan = SearchPlan.model_validate(state["search_plan"])
    metrics = state.get("aggregate", {})
    narrative_model = _llm().with_structured_output(MarketNarrative, method="json_schema")
    narrative = narrative_model.invoke([
        SystemMessage(content=(
            "Write a concise market narrative from the supplied data only. Do not invent numbers, employers, skills, or salary claims. "
            "Every insight must select the single metric that directly supports it. "
            "Do not include numeric counts in finding text; the app adds the exact support count. Relevant posting volume is a one-run snapshot; "
            "salary reporting counts non-predicted Adzuna salary fields; top employer and top skill counts are posting counts; recent postings are those "
            "created within 30 days. Do not claim a market trend, candidate shortage, or candidate supply from a single posting sample. "
            "Use exactly one outlook label: Favourable, Competitive, or Hard to fill, and give a short directional reason grounded in posting volume, "
            "employer concentration, or salary coverage. State limitations when evidence is thin."
        )),
        HumanMessage(content=json.dumps({
            "request": request.model_dump(), "metrics": metrics,
            "search_history": state.get("search_history", []),
        }, ensure_ascii=False)),
    ])
    if isinstance(narrative, dict):
        narrative = MarketNarrative.model_validate(narrative)
    count = int(metrics.get("relevant_postings", 0))
    insights = []
    top_employer_count = int(metrics["top_employers"][0]["count"]) if metrics.get("top_employers") else 0
    top_skill_count = int(metrics["top_skills"][0]["count"]) if metrics.get("top_skills") else 0
    evidence_counts = {
        "relevant_postings": count,
        "salary_disclosure_count": int(metrics.get("salary_disclosure_count", 0)),
        "top_employer": top_employer_count,
        "top_skill": top_skill_count,
        "recent_postings": int(metrics.get("recent_postings", 0)),
    }
    evidence_counts = {key: value for key, value in evidence_counts.items() if value > 0}
    for item in narrative.insights[:6]:
        metric_key = item.evidence_metric
        if metric_key not in evidence_counts:
            continue
        support = evidence_counts[metric_key]
        insights.append(Insight(
            finding=item.finding,
            confidence=_confidence(support, count),
            supporting_postings=support,
        ).model_dump())
    if metrics.get("top_employers") and not any(item.evidence_metric == "top_employer" for item in narrative.insights):
        top = metrics["top_employers"][0]
        insights.append(Insight(
            finding=f"{top['name']} appears most frequently among employers in this sample.",
            confidence=_confidence(int(top["count"]), count),
            supporting_postings=int(top["count"]),
        ).model_dump())
    skills = [item["skill"] for item in metrics.get("top_skills", [])[:5]]
    currency = request.currency
    brief = MarketBrief(
        role=request.role,
        location=request.location,
        summary=narrative.summary,
        insights=insights,
        recommendations={
            "suggested_job_title": plan.title_variants[0],
            "salary_band_low": metrics.get("salary_p25"),
            "salary_band_high": metrics.get("salary_p75"),
            "salary_currency": currency,
            "top_skills": skills,
        },
        hiring_outlook={"label": narrative.outlook_label, "reason": narrative.outlook_reason},
        run_notes={
            "questions_asked": state.get("questions_asked", []),
            "answers": state.get("answers", []),
            "postings_analysed": count,
            "assumptions": state.get("assumptions", []),
        },
        metrics=metrics,
    )
    return {"brief": brief.model_dump(), "markdown_report": _markdown(brief), "run_status": "completed"}


def finish_cancelled(state: ResearchState) -> dict[str, Any]:
    return {"run_status": "cancelled"}


def build_graph(checkpointer=None):
    builder = StateGraph(ResearchState)
    builder.add_node("intake_request", intake_request)
    builder.add_node("check_clarity", check_clarity)
    builder.add_node("clarification", clarification)
    builder.add_node("plan_search", plan_search)
    builder.add_node("approve_plan", approve_plan)
    builder.add_node("fetch_jobs", fetch_jobs)
    builder.add_node("broaden_search", broaden_search)
    builder.add_node("prepare_batches", prepare_batches)
    builder.add_node("analyse_batch", analyse_batch)
    builder.add_node("aggregate_results", aggregate_results)
    builder.add_node("generate_brief", generate_brief)
    builder.add_node("finish_cancelled", finish_cancelled)

    builder.add_edge(START, "intake_request")
    builder.add_edge("intake_request", "check_clarity")
    builder.add_conditional_edges("check_clarity", route_clarity, {"clarification": "clarification", "plan_search": "plan_search"})
    builder.add_edge("clarification", "check_clarity")
    builder.add_edge("plan_search", "approve_plan")
    builder.add_conditional_edges("approve_plan", route_approval, {"fetch_jobs": "fetch_jobs", "finish_cancelled": "finish_cancelled"})
    builder.add_conditional_edges("fetch_jobs", route_sufficiency, {"broaden_search": "broaden_search", "prepare_batches": "prepare_batches"})
    builder.add_edge("broaden_search", "fetch_jobs")
    builder.add_conditional_edges("prepare_batches", dispatch_batches)
    builder.add_edge("analyse_batch", "aggregate_results")
    builder.add_edge("aggregate_results", "generate_brief")
    builder.add_edge("generate_brief", END)
    builder.add_edge("finish_cancelled", END)
    return builder.compile(checkpointer=checkpointer or InMemorySaver())


def _configured_checkpointer():
    database_url = get_settings().checkpoint_database_url
    if not database_url:
        if os.environ.get("VERCEL") == "1":
            raise RuntimeError("CHECKPOINT_DATABASE_URL must be set for Vercel deployments.")
        return InMemorySaver()
    pool = ConnectionPool(
        conninfo=database_url,
        min_size=1,
        max_size=4,
        kwargs={"autocommit": True, "prepare_threshold": 0},
        open=True,
    )
    saver = PostgresSaver(pool)
    saver.setup()
    return saver


graph = build_graph(_configured_checkpointer())


def invoke_new(request: HiringRequest, thread_id: str) -> dict[str, Any]:
    return graph.invoke(
        {"hiring_request": request.model_dump(), "raw_postings": [], "postings": [], "relevant_postings": [],
         "search_history": [], "answers": [], "questions_asked": [], "pending_clarification_questions": [],
         "clarification_attempts": 0, "assumptions": [], "batch_results": []},
        config={"configurable": {"thread_id": thread_id}},
    )


def resume_run(thread_id: str, response: dict[str, Any]) -> dict[str, Any]:
    return graph.invoke(
        Command(resume=response),
        config={"configurable": {"thread_id": thread_id}},
    )


def get_run_state(thread_id: str):
    return graph.get_state({"configurable": {"thread_id": thread_id}})
