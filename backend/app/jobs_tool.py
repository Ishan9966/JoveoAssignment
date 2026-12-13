from __future__ import annotations

import json
import math
import time
from typing import Any

import httpx
from langchain_core.tools import tool

from .config import get_settings


@tool
def search_adzuna_jobs(
    what: str,
    where: str,
    country: str = "in",
    what_or: str = "",
    distance_km: int = 25,
    max_results: int = 100,
    max_days_old: int = 30,
    full_time: bool = False,
    part_time: bool = False,
    permanent: bool = False,
    contract: bool = False,
) -> str:
    """Search real job advertisements in Adzuna for a role and location.

    Use the requested role terms and location from the approved search plan. what_or holds alternate role terms.
    max_results is clamped to 20-500 and results are paginated.
    """
    settings = get_settings()
    if country.lower() != "in":
        raise ValueError("This first release supports Adzuna India only.")
    if not settings.adzuna_app_id or not settings.adzuna_app_key:
        raise ValueError("Adzuna credentials are missing. Set ADZUNA_APP_ID and ADZUNA_APP_KEY in .env.")

    limit = max(20, min(int(max_results), 500))
    age_limit = max(1, min(int(max_days_old), 365))
    distance = max(1, min(int(distance_km), 100))
    per_page = 50
    pages = math.ceil(limit / per_page)
    postings: list[dict[str, Any]] = []
    base = f"{settings.adzuna_base_url.rstrip('/')}/jobs/in/search"
    try:
        with httpx.Client(timeout=httpx.Timeout(20.0, connect=8.0)) as client:
            for page in range(1, pages + 1):
                params = {
                        "app_id": settings.adzuna_app_id,
                        "app_key": settings.adzuna_app_key,
                        "results_per_page": per_page,
                        "what": what[:180],
                        "where": where[:120],
                        "distance": distance,
                        "max_days_old": age_limit,
                        "content-type": "application/json",
                        "sort_by": "date",
                    }
                if what_or.strip():
                    params["what_or"] = what_or[:180]
                if full_time:
                    params["full_time"] = "1"
                if part_time:
                    params["part_time"] = "1"
                if permanent:
                    params["permanent"] = "1"
                if contract:
                    params["contract"] = "1"
                response = None
                for attempt in range(3):
                    response = client.get(
                        f"{base}/{page}",
                        params=params,
                        headers={"Accept": "application/json"},
                    )
                    if response.status_code != 429 or attempt == 2:
                        break
                    retry_after = response.headers.get("Retry-After", "1")
                    try:
                        wait_seconds = min(max(float(retry_after), 1.0), 5.0)
                    except ValueError:
                        wait_seconds = 1.0
                    time.sleep(wait_seconds)
                response.raise_for_status()
                payload = response.json()
                postings.extend(item for item in payload.get("results", []) if isinstance(item, dict))
                if len(postings) >= limit or not payload.get("results"):
                    break
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == 429:
            raise RuntimeError("Adzuna rate limit reached after bounded retries. Wait before retrying this search.") from exc
        if status in {401, 403, 410}:
            raise RuntimeError("Adzuna did not accept the credentials or the app is not activated for this request.") from exc
        raise RuntimeError(f"Adzuna returned HTTP {status} while searching.") from exc
    except httpx.TimeoutException as exc:
        raise RuntimeError("Adzuna did not respond before the request timed out.") from exc
    except httpx.HTTPError as exc:
        raise RuntimeError("Could not connect to the Adzuna API.") from exc

    result = {"postings": postings[:limit], "retrieved": min(len(postings), limit)}
    return json.dumps(result, ensure_ascii=False)
