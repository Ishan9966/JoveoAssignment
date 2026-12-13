from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field


class JobPosting(BaseModel):
    id: str
    title: str
    company: str | None = None
    location: str
    description: str = ""
    created: str | None = None
    url: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str = "annual"
    salary_is_predicted: bool | None = None
    contract_type: str | None = None
    contract_time: str | None = None


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def normalize_posting(raw: dict[str, Any], currency: str) -> JobPosting | None:
    title = str(raw.get("title") or "").strip()
    if not title:
        return None
    company_data = raw.get("company") or {}
    location_data = raw.get("location") or {}
    company = company_data.get("display_name") if isinstance(company_data, dict) else None
    location = location_data.get("display_name") if isinstance(location_data, dict) else None
    raw_id = raw.get("id")
    identity = str(raw_id) if raw_id else "|".join(
        [title.lower(), str(company or "").lower(), str(location or "").lower(), str(raw.get("created") or "")]
    )
    posting_id = hashlib.sha1(identity.encode("utf-8")).hexdigest()[:16]
    period = str(raw.get("salary_period") or raw.get("period") or "annual").lower()
    if period in {"year", "yearly", "per annum", "pa"}:
        period = "annual"
    if period in {"month", "monthly"}:
        period = "monthly"
    if period in {"hour", "hourly"}:
        period = "hourly"
    if period not in {"annual", "monthly", "hourly"}:
        period = "unknown"
    return JobPosting(
        id=posting_id,
        title=title,
        company=str(company).strip() if company else None,
        location=str(location).strip() if location else "Unspecified",
        description=str(raw.get("description") or "").strip(),
        created=raw.get("created"),
        url=raw.get("redirect_url") or raw.get("url"),
        salary_min=_number(raw.get("salary_min")),
        salary_max=_number(raw.get("salary_max")),
        salary_currency=str(raw.get("salary_currency") or currency).upper(),
        salary_period=period,
        salary_is_predicted=(
            str(raw.get("salary_is_predicted")).lower() in {"1", "true", "yes"}
            if raw.get("salary_is_predicted") is not None
            else None
        ),
        contract_type=raw.get("contract_type"),
        contract_time=raw.get("contract_time"),
    )


def normalize_and_deduplicate(raw_postings: list[dict[str, Any]], currency: str) -> list[JobPosting]:
    unique: dict[str, JobPosting] = {}
    for raw in raw_postings:
        posting = normalize_posting(raw, currency)
        if posting is not None:
            unique.setdefault(posting.id, posting)
    return list(unique.values())


def relevant_postings(postings: list[JobPosting], variants: list[str]) -> list[JobPosting]:
    terms = [set(re.findall(r"[a-z0-9]+", variant.lower())) for variant in variants if variant.strip()]
    terms = [tokens for tokens in terms if tokens]
    if not terms:
        return postings
    relevant: list[JobPosting] = []
    for posting in postings:
        title = set(re.findall(r"[a-z0-9]+", posting.title.lower()))
        if any(len(tokens & title) / len(tokens) >= 0.5 for tokens in terms):
            relevant.append(posting)
    return relevant


def annualized_salary(posting: JobPosting) -> tuple[float, float] | None:
    if posting.salary_min is None and posting.salary_max is None:
        return None
    low = posting.salary_min if posting.salary_min is not None else posting.salary_max
    high = posting.salary_max if posting.salary_max is not None else posting.salary_min
    assert low is not None and high is not None
    if posting.salary_period == "monthly":
        low, high = low * 12, high * 12
    elif posting.salary_period == "hourly":
        low, high = low * 2080, high * 2080
    elif posting.salary_period == "unknown":
        return None
    return min(low, high), max(low, high)


def recency_summary(postings: list[JobPosting]) -> dict[str, int]:
    now = datetime.now(timezone.utc)
    buckets = {"last_7_days": 0, "last_30_days": 0, "older_or_unknown": 0}
    for posting in postings:
        try:
            created = datetime.fromisoformat((posting.created or "").replace("Z", "+00:00"))
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            age = (now - created).days
            if age <= 7:
                buckets["last_7_days"] += 1
            elif age <= 30:
                buckets["last_30_days"] += 1
            else:
                buckets["older_or_unknown"] += 1
        except ValueError:
            buckets["older_or_unknown"] += 1
    return buckets
