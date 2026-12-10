from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass


APPLICATION_STATUSES = ("NEW", "SHORTLISTED", "APPLIED", "INTERVIEW", "REJECTED")


def _key_part(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


@dataclass(slots=True)
class Job:
    id: str
    title: str
    company: str
    location: str
    work_mode: str | None
    ctc_lpa: float | None
    notice_period: str | None
    source: str
    url: str
    description: str = ""
    posted_at: str | None = None
    source_job_id: str | None = None
    score: int | None = None
    missing_skills: tuple[str, ...] = ()
    score_reason: str | None = None

    @property
    def dedupe_key(self) -> str:
        identity = "|".join(
            _key_part(part) for part in (self.company, self.title, self.location)
        )
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    @property
    def short_id(self) -> str:
        return f"job_{self.dedupe_key[:8]}"


def job_from_row(row: dict) -> Job:
    missing_skills = row["missing_skills"] or "[]"
    if isinstance(missing_skills, str):
        missing_skills = json.loads(missing_skills)
    return Job(
        id=row["id"],
        title=row["title"],
        company=row["company"],
        location=row["location"] or "",
        work_mode=row["work_mode"],
        ctc_lpa=row["ctc_lpa"],
        notice_period=row["notice_period"],
        source=row["source"],
        url=row["url"] or "",
        description=row["description"] or "",
        posted_at=row["posted_at"],
        source_job_id=row["source_job_id"],
        score=row["score"],
        missing_skills=tuple(missing_skills),
        score_reason=row["score_reason"],
    )
