from __future__ import annotations

import hashlib
import os
from typing import Any, Sequence
from urllib.parse import urlparse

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

        url = GoogleJobsProvider._select_apply_url(
            item.get("apply_options"), item.get("share_link")
        )
        if not url:
            return None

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

    @staticmethod
    def _select_apply_url(
        apply_options: Any, share_link: Any
    ) -> str:
        options = list(apply_options) if isinstance(apply_options, list) else []
        if isinstance(share_link, str):
            options.append({"title": "", "link": share_link})

        candidates: list[tuple[int, int, str]] = []
        for index, option in enumerate(options):
            if not isinstance(option, dict):
                continue
            link = option.get("link")
            if not isinstance(link, str):
                continue
            parsed = urlparse(link)
            host = (parsed.hostname or "").casefold().rstrip(".")
            if parsed.scheme not in {"http", "https"} or not host:
                continue

            title = str(option.get("title") or "").casefold()
            if _is_domain(host, "linkedin.com"):
                priority = 1
            elif _is_domain(host, "indeed.com") or _is_domain(
                host, "indeed.co.in"
            ):
                priority = 2
            elif _is_company_site_option(title):
                priority = 0
            else:
                continue
            candidates.append((priority, index, link))

        return min(candidates)[2] if candidates else ""


def _is_domain(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")


def _is_company_site_option(title: str) -> bool:
    company_site_labels = (
        "company",
        "company site",
        "company website",
        "employer site",
        "employer website",
        "career site",
        "careers site",
        "career page",
        "careers page",
        "official site",
        "official website",
    )
    return any(label in title for label in company_site_labels)
