from __future__ import annotations

import logging
from typing import Sequence

import requests

from jobradar.models import Job
from jobradar.normalization import (
    ASHBY_DESCRIPTION_LIMIT,
    clean_text,
    extract_ctc_lpa,
    extract_notice_period,
    infer_work_mode,
)
from jobradar.providers.base import ProviderError

log = logging.getLogger(__name__)


class AshbyProvider:
    name = "ashby"

    def __init__(
        self, slugs: Sequence[str], session: requests.Session | None = None
    ):
        self.slugs = tuple(slugs)
        self.session = session or requests.Session()
        self.failures: list[str] = []

    def fetch(self, query: str, cities: Sequence[str]) -> list[Job]:
        del query, cities
        jobs = []
        for slug in self.slugs:
            try:
                jobs.extend(fetch_ashby(self.session, slug))
            except (requests.RequestException, ValueError) as exc:
                self.failures.append(f"{slug}: {exc}")
        if self.failures and not jobs:
            raise ProviderError("; ".join(self.failures))
        return jobs


def fetch_ashby(session: requests.Session, slug: str) -> list[Job]:
    """Fetch an Ashby board using the existing public posting API and field mapping."""
    response = session.get(
        f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout=30
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ValueError("unexpected Ashby response")

    jobs = []
    for item in payload["jobs"]:
        if not isinstance(item, dict) or item.get("isListed") is False:
            continue
        try:
            url = str(item.get("jobUrl") or item.get("applyUrl") or "")
            source_job_id = item.get("id") or url
            title = item.get("title")
            if source_job_id is None or not isinstance(title, str):
                continue
            location = str(item.get("location") or "")
            description = clean_text(
                item.get("descriptionPlain") or item.get("descriptionHtml"),
                limit=ASHBY_DESCRIPTION_LIMIT,
            )
            jobs.append(
                Job(
                    id=f"ashby:{slug}:{source_job_id}",
                    title=title,
                    company=slug,
                    location=location,
                    work_mode=infer_work_mode(location, description),
                    ctc_lpa=extract_ctc_lpa(description),
                    notice_period=extract_notice_period(description),
                    source="ashby",
                    url=url,
                    description=description,
                    posted_at=(
                        str(item.get("publishedAt"))
                        if item.get("publishedAt") is not None
                        else None
                    ),
                    source_job_id=str(source_job_id),
                )
            )
        except (AttributeError, TypeError, ValueError) as exc:
            log.warning("skipping malformed Ashby item: %s", exc)
    return jobs
