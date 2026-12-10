from __future__ import annotations

import hashlib
import os
from typing import Any, Sequence

import requests

from jobradar.models import Job
from jobradar.normalization import (
    clean_text,
    extract_ctc_lpa,
    extract_notice_period,
    infer_work_mode,
)
from jobradar.providers.base import ProviderError

SERPAPI_URL = "https://serpapi.com/search.json"

class GoogleJobsProvider:
    name = "google_jobs"

    def __init__(
        self, api_key: str | None = None, session: requests.Session | None = None
    ):
        self.api_key = api_key or os.environ.get("SERPAPI_API_KEY")
        self.session = session or requests.Session()
        self.failures: list[str] = []
        if not self.api_key:
            raise ProviderError(
                "SERPAPI_API_KEY is required for Google Jobs. "
                "Configure it in the environment; this provider is optional."
            )

    def search(self, query: str, city: str) -> list[Job]:
        params = {
            "engine": "google_jobs",
            "q": query,
            "gl": "in",
            "hl": "en",
            "location": "India" if city.casefold() == "remote-india" else city,
            "api_key": self.api_key,
        }
        if city.casefold() == "remote-india":
            params["q"] = f"{query} remote India"
        try:
            response = self.session.get(SERPAPI_URL, params=params, timeout=45)
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            status = exc.response.status_code if exc.response is not None else "network error"
            raise ProviderError(f"Google Jobs request failed ({status}).") from exc
        if not isinstance(payload, dict):
            raise ProviderError("unexpected Google Jobs response")
        if payload.get("error"):
            raise ProviderError(
                "Google Jobs API returned an error; verify API key and quota."
            )
        results = payload.get("jobs_results", [])
        if not isinstance(results, list):
            raise ProviderError("Google Jobs response has no jobs_results list")
        return [job for item in results if (job := self._to_job(item)) is not None]

    def fetch(self, query: str, cities: Sequence[str]) -> list[Job]:
        jobs = []
        for city in cities:
            try:
                jobs.extend(self.search(query, city))
            except (requests.RequestException, ProviderError, ValueError) as exc:
                self.failures.append(f"{city}: {exc}")
        if self.failures and not jobs:
            raise ProviderError("; ".join(self.failures))
        return jobs

    @staticmethod
    def _to_job(item: Any) -> Job | None:
        if not isinstance(item, dict):
            return None
        title = item.get("title")
        company = item.get("company_name")
        if not isinstance(title, str) or not isinstance(company, str):
            return None

        extensions = item.get("detected_extensions")
        extensions = extensions if isinstance(extensions, dict) else {}
        location = str(item.get("location") or "")
        description = clean_text(item.get("description"))
        raw_id = item.get("job_id") or item.get("share_link")
        if not raw_id:
            raw_id = hashlib.sha256(
                f"{company}|{title}|{location}".casefold().encode("utf-8")
            ).hexdigest()

        apply_options = item.get("apply_options")
        url = ""
        if isinstance(apply_options, list):
            url = next(
                (
                    option["link"]
                    for option in apply_options
                    if isinstance(option, dict) and isinstance(option.get("link"), str)
                ),
                "",
            )
        url = url or str(item.get("share_link") or "")

        work_mode = infer_work_mode(location, description)
        if extensions.get("work_from_home") is True:
            work_mode = "remote"
        salary = str(extensions.get("salary") or "")
        return Job(
            id=f"google_jobs:{raw_id}",
            title=title,
            company=company,
            location=location,
            work_mode=work_mode,
            ctc_lpa=extract_ctc_lpa(salary) or extract_ctc_lpa(description),
            notice_period=extract_notice_period(description),
            source="google_jobs",
            url=url,
            description=description,
            posted_at=str(extensions.get("posted_at") or "") or None,
            source_job_id=str(raw_id),
        )
