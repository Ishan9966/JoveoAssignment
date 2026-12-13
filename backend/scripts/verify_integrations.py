"""Make one minimal live request to each configured provider without printing secrets or response data."""

from __future__ import annotations

import logging
import sys
from typing import Literal

import httpx
from langchain_groq import ChatGroq
from pydantic import BaseModel

from backend.app.config import get_settings


class Ping(BaseModel):
    status: Literal["ok"]


def check_adzuna() -> bool:
    settings = get_settings()
    if not settings.adzuna_app_id or not settings.adzuna_app_key:
        print("Adzuna: missing credentials (expected ADZUNA_APP_ID/APP_ID and ADZUNA_APP_KEY/ADZUNA_API_KEY).")
        return False
    try:
        response = httpx.get(
            f"{settings.adzuna_base_url.rstrip('/')}/jobs/in/search/1",
            params={
                "app_id": settings.adzuna_app_id,
                "app_key": settings.adzuna_app_key,
                "results_per_page": 1,
                "what": "software engineer",
                "where": "Bangalore",
                "distance": 25,
                "max_days_old": 30,
                "content-type": "application/json",
            },
            headers={"Accept": "application/json"},
            timeout=httpx.Timeout(15.0, connect=8.0),
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise ValueError("Unexpected Adzuna response shape")
        print(f"Adzuna: OK (one request; {len(payload['results'])} result(s) returned).")
        return True
    except Exception as exc:  # Never print exception text, request URLs, or response bodies.
        print(f"Adzuna: FAILED ({type(exc).__name__}); check network, credentials, and account activation.")
        return False


def check_groq() -> bool:
    settings = get_settings()
    if not settings.groq_api_key:
        print("Groq: missing GROQ_API_KEY.")
        return False
    try:
        model = ChatGroq(model=settings.groq_model, api_key=settings.groq_api_key, temperature=0)
        result = model.with_structured_output(Ping, method="json_schema").invoke(
            "Return the status value 'ok'."
        )
        if isinstance(result, dict):
            result = Ping.model_validate(result)
        if result.status != "ok":
            raise ValueError("Unexpected structured response")
        print(f"Groq: OK (model {settings.groq_model}; structured output works).")
        return True
    except Exception as exc:  # Never print exception text, which can contain request details.
        print(f"Groq: FAILED ({type(exc).__name__}); check network, model access, and credentials.")
        return False


def main() -> int:
    logging.disable(logging.CRITICAL)
    checks = [check_adzuna(), check_groq()]
    return 0 if all(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
