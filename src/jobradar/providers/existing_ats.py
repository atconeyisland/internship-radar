from __future__ import annotations

from typing import Sequence

import requests

from jobradar.models import Job
from jobradar.normalization import (
    extract_ctc_lpa,
    extract_notice_period,
    infer_work_mode,
)
from jobradar.providers.base import ProviderError

SUPPORTED_SOURCES = {"greenhouse", "lever", "simplify"}


class ExistingATSProvider:
    """Adapt the existing radar fetchers to the modular provider interface."""

    def __init__(
        self,
        source: str,
        targets: Sequence[str],
        session: requests.Session | None = None,
    ):
        if source not in SUPPORTED_SOURCES:
            raise ValueError(f"unsupported existing ATS source: {source}")
        self.name = source
        self.targets = tuple(targets)
        self.session = session or requests.Session()
        self.failures: list[str] = []

    def fetch(self, query: str, cities: Sequence[str]) -> list[Job]:
        del query, cities
        from radar import FETCHERS

        fetcher = FETCHERS[self.name]
        jobs: list[Job] = []
        for target in self.targets:
            try:
                legacy_jobs = fetcher(self.session, target)
                for legacy_job in legacy_jobs:
                    source_job_id = str(legacy_job.job_id)
                    jobs.append(
                        Job(
                            id=(
                                f"{self.name}:{legacy_job.company}:"
                                f"{source_job_id}"
                            ),
                            title=legacy_job.title,
                            company=legacy_job.company,
                            location=legacy_job.location,
                            work_mode=infer_work_mode(
                                legacy_job.location, legacy_job.description
                            ),
                            ctc_lpa=extract_ctc_lpa(legacy_job.description),
                            notice_period=extract_notice_period(
                                legacy_job.description
                            ),
                            source=self.name,
                            url=legacy_job.url,
                            description=legacy_job.description,
                            posted_at=legacy_job.posted_at,
                            source_job_id=source_job_id,
                        )
                    )
            except Exception as exc:
                self.failures.append(f"{target}: {exc}")
        if self.failures and not jobs:
            raise ProviderError("; ".join(self.failures))
        return jobs
