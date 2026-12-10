from __future__ import annotations

import re

from jobradar.models import Job

DEFAULT_CITIES = (
    "Bengaluru",
    "Hyderabad",
    "Pune",
    "NCR",
    "Mumbai",
    "Remote-India",
)

CITY_ALIASES = {
    "ncr": ("ncr", "delhi", "gurgaon", "gurugram", "noida", "new delhi"),
    "bengaluru": ("bengaluru", "bangalore"),
    "remote-india": ("remote india", "india remote", "remote - india", "remote, india"),
}


def matches_city(job: Job, cities: tuple[str, ...] | list[str]) -> bool:
    location = job.location.casefold()
    work_mode = (job.work_mode or "").casefold()
    for city in cities:
        normalized = city.casefold().strip()
        if normalized == "remote-india":
            if "india" in location and (work_mode == "remote" or "remote" in location):
                return True
            if any(alias in location for alias in CITY_ALIASES["remote-india"]):
                return True
            continue
        aliases = CITY_ALIASES.get(normalized, (normalized,))
        if any(re.search(rf"\b{re.escape(alias)}\b", location) for alias in aliases):
            return True
    return False


def meets_min_ctc(job: Job, minimum: float | None) -> bool:
    return minimum is None or job.ctc_lpa is None or job.ctc_lpa >= minimum


def meets_notice(job: Job, candidate_notice: str | None) -> bool:
    if not candidate_notice:
        return True
    candidate_is_immediate = candidate_notice.casefold().strip() in {
        "immediate",
        "immediate joiner",
        "0",
        "0 days",
    }
    if candidate_is_immediate:
        return True
    job_requires_immediate = bool(
        re.search(
            r"\b(only immediate joiners?|immediate joiners? only|"
            r"must be an immediate joiner|must join immediately|"
            r"join immediately only|immediate start required)\b",
            f"{job.notice_period or ''} {job.description}",
            re.IGNORECASE,
        )
    )
    return not job_requires_immediate


def matches_query(job: Job, query: str) -> bool:
    if re.search(r"\bintern(ship)?\b", query, re.IGNORECASE) and not re.search(
        r"\bintern(ship)?\b", job.title, re.IGNORECASE
    ):
        return False
    ignored = {"intern", "internship", "job", "role", "position"}
    tokens = [
        token.casefold()
        for token in re.findall(r"[a-zA-Z0-9+#.]+", query)
        if token.casefold() not in ignored and len(token) > 2
    ]
    if not tokens:
        return True
    haystack = f"{job.title} {job.description}".casefold()
    return any(token in haystack for token in tokens)


def filter_job(
    job: Job,
    cities: tuple[str, ...] | list[str],
    minimum_ctc: float | None = None,
    candidate_notice: str | None = None,
    query: str = "",
) -> bool:
    return (
        matches_city(job, cities)
        and meets_min_ctc(job, minimum_ctc)
        and meets_notice(job, candidate_notice)
        and matches_query(job, query)
    )
