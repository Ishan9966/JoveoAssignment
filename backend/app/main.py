from __future__ import annotations

import logging
from typing import Any
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .config import PROJECT_ROOT, get_settings
from .graph import get_run_state, invoke_new, resume_run
from .schemas import ResearchResume, ResearchStart

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("talent_market_scout")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
settings = get_settings()

app = FastAPI(
    title="Joveo Talent Market Scout",
    description="Evidence-backed talent market research with human review checkpoints.",
    version="0.1.0",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


def _find_interrupt(result: dict[str, Any], snapshot: Any) -> dict[str, Any] | None:
    entries = result.get("__interrupt__", [])
    if entries:
        value = getattr(entries[0], "value", None)
        if isinstance(value, dict):
            return value
    for task in getattr(snapshot, "tasks", []):
        for item in getattr(task, "interrupts", []):
            value = getattr(item, "value", None)
            if isinstance(value, dict):
                return value
    return None


def _run_response(run_id: str, result: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        snapshot = get_run_state(run_id)
    except Exception as exc:
        logger.info("Run state lookup failed (%s).", type(exc).__name__)
        raise HTTPException(status_code=404, detail="Research run was not found.") from None
    values = dict(snapshot.values or {})
    if not values:
        raise HTTPException(status_code=404, detail="Research run was not found.")
    interrupt_value = _find_interrupt(result or {}, snapshot)
    status = str(values.get("run_status", "running"))
    if interrupt_value:
        if interrupt_value.get("type") == "clarification":
            status = "awaiting_clarification"
        elif interrupt_value.get("type") == "search_plan_approval":
            status = "awaiting_plan_approval"
    elif not getattr(snapshot, "next", ()):
        status = "completed" if values.get("brief") else status
    return {
        "run_id": run_id,
        "status": status,
        "interrupt": interrupt_value,
        "request": values.get("hiring_request"),
        "search_plan": values.get("search_plan"),
        "report": values.get("brief"),
        "report_markdown": values.get("markdown_report"),
        "error": values.get("error"),
    }


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "talent-market-scout"}


@app.post("/research", status_code=202)
def start_research(body: ResearchStart) -> dict[str, Any]:
    run_id = str(uuid4())
    try:
        result = invoke_new(body.request, run_id)
        return _run_response(run_id, result)
    except HTTPException:
        raise
    except Exception as exc:
        # Do not return exception text: provider errors can contain request details.
        logger.error(
            "Research run failed (%s, upstream_status=%s).",
            type(exc).__name__, getattr(exc, "status_code", None),
        )
        raise HTTPException(status_code=502, detail="The research run failed. Check server logs and configuration.") from None


@app.get("/research/{run_id}/status")
def research_status(run_id: str) -> dict[str, Any]:
    try:
        UUID(run_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Research run was not found.") from None
    return _run_response(run_id)


@app.post("/research/{run_id}/resume")
def resume_research(run_id: str, body: ResearchResume) -> dict[str, Any]:
    try:
        UUID(run_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Research run was not found.") from None
    try:
        snapshot = get_run_state(run_id)
    except Exception as exc:
        logger.info("Run state lookup failed (%s).", type(exc).__name__)
        raise HTTPException(status_code=404, detail="Research run was not found.") from None
    if not snapshot.values or not snapshot.next:
        raise HTTPException(status_code=409, detail="This research run is not waiting for a response.")
    try:
        result = resume_run(run_id, body.response)
        return _run_response(run_id, result)
    except Exception as exc:
        logger.error(
            "Research resume failed (%s, upstream_status=%s).",
            type(exc).__name__, getattr(exc, "status_code", None),
        )
        raise HTTPException(status_code=502, detail="The research run could not be resumed.") from None


@app.get("/research/{run_id}/report")
def research_report(run_id: str) -> dict[str, Any]:
    payload = research_status(run_id)
    if payload.get("report") is None:
        raise HTTPException(status_code=409, detail="The research brief is not ready yet.")
    return {"report": payload["report"], "markdown": payload["report_markdown"]}


frontend_dist = PROJECT_ROOT / "frontend" / "dist"
if frontend_dist.is_dir():
    app.mount("/", StaticFiles(directory=frontend_dist, html=True), name="frontend")
