import json

import requests
import pytest
from typer.testing import CliRunner

from jobradar.applications import build_referral_message
from jobradar import cli
from jobradar.filters import filter_job
from jobradar.models import Job
from jobradar.providers.ashby import fetch_ashby
from jobradar.providers.base import ProviderError
from jobradar.providers.existing_ats import ExistingATSProvider
from jobradar.providers.google_jobs import GoogleJobsProvider
from jobradar.scoring import GeminiFitScorer
from jobradar.storage import JobStore


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


def test_ashby_provider_maps_existing_posting_fields():
    class Session:
        def get(self, url, timeout):
            assert url.endswith("/job-board/atlan")
            return FakeResponse(
                {
                    "jobs": [
                        {
                            "id": "role-1",
                            "title": "Backend Intern",
                            "location": "Bengaluru, India",
                            "jobUrl": "https://jobs.ashbyhq.com/atlan/role-1",
                            "descriptionHtml": "<p>Python, 8-12 LPA</p>",
                            "publishedAt": "2026-12-01",
                            "isListed": True,
                        },
                        {"id": "hidden", "isListed": False},
                        None,
                    ]
                }
            )

    jobs = fetch_ashby(Session(), "atlan")

    assert len(jobs) == 1
    job = jobs[0]
    assert job.id == "ashby:atlan:role-1"
    assert job.title == "Backend Intern"
    assert job.source == "ashby"
    assert job.work_mode is None
    assert job.ctc_lpa == 10
    assert job.description == "Python, 8-12 LPA"


def test_existing_ats_adapter_reuses_legacy_fetcher(monkeypatch):
    import radar

    legacy_job = radar.Job(
        source="greenhouse",
        company="Acme",
        job_id="role-1",
        title="SWE Intern",
        location="Hyderabad, India",
        url="https://example.com/job",
        description="Python intern role",
    )
    monkeypatch.setitem(
        radar.FETCHERS,
        "greenhouse",
        lambda session, target: [legacy_job],
    )

    jobs = ExistingATSProvider("greenhouse", ["acme"]).fetch(
        "SWE internship", ["Hyderabad"]
    )

    assert len(jobs) == 1
    assert jobs[0].id == "greenhouse:Acme:role-1"
    assert jobs[0].source == "greenhouse"
    assert jobs[0].location == "Hyderabad, India"


def test_google_jobs_maps_salary_remote_and_apply_url():
    job = GoogleJobsProvider._to_job(
        {
            "job_id": "g-1",
            "title": "Python Intern",
            "company_name": "Example",
            "location": "Remote, India",
            "description": "Work with Python. Immediate joiners only.",
            "apply_options": [
                {"title": "Company website", "link": "https://example.com/apply"}
            ],
            "detected_extensions": {
                "salary": "₹ 8-12 LPA",
                "work_from_home": True,
                "posted_at": "2 days ago",
            },
        }
    )

    assert job is not None
    assert job.work_mode == "remote"
    assert job.ctc_lpa == 10
    assert job.notice_period == "Immediate joiners"
    assert job.url == "https://example.com/apply"


def test_google_jobs_prefers_company_site_over_linkedin_and_indeed():
    job = GoogleJobsProvider._to_job(
        {
            "job_id": "g-2",
            "title": "SWE Intern",
            "company_name": "Acme",
            "location": "Bengaluru, India",
            "apply_options": [
                {"title": "Apply on JobDekho", "link": "https://jobdekho.com/role"},
                {"title": "Apply on Indeed", "link": "https://in.indeed.com/role"},
                {"title": "Company website", "link": "https://careers.acme.example/role"},
                {"title": "Apply on LinkedIn", "link": "https://www.linkedin.com/jobs/view/1"},
            ],
        }
    )

    assert job is not None
    assert job.url == "https://careers.acme.example/role"


@pytest.mark.parametrize(
    "apply_option",
    [
        {"title": "Apply on LinkedIn", "link": "https://www.linkedin.com/jobs/view/1"},
        {"title": "Apply on Indeed", "link": "https://in.indeed.com/viewjob?jk=1"},
    ],
)
def test_google_jobs_accepts_linkedin_and_indeed(apply_option):
    job = GoogleJobsProvider._to_job(
        {
            "job_id": "g-4",
            "title": "SWE Intern",
            "company_name": "Acme",
            "location": "India",
            "apply_options": [apply_option],
        }
    )

    assert job is not None
    assert job.url == apply_option["link"]


@pytest.mark.parametrize(
    "apply_option",
    [
        {"title": "Apply on JobDekho", "link": "https://jobdekho.com/role"},
        {"title": "Apply on LinkedIn", "link": "https://careers.example.com/role"},
        {"title": "Apply on Indeed", "link": "https://jobs.example.com/role"},
    ],
)
def test_google_jobs_drops_unapproved_apply_links(apply_option):
    job = GoogleJobsProvider._to_job(
        {
            "job_id": "g-3",
            "title": "SWE Intern",
            "company_name": "Acme",
            "location": "India",
            "apply_options": [apply_option],
        }
    )

    assert job is None


def test_google_jobs_errors_do_not_expose_api_key():
    class BrokenSession:
        def get(self, *args, **kwargs):
            raise requests.ConnectionError("request failed with api_key=secret-value")

    provider = GoogleJobsProvider(api_key="secret-value", session=BrokenSession())
    with pytest.raises(ProviderError) as error:
        provider.search("intern", "Bengaluru")

    assert "secret-value" not in str(error.value)


def test_gemini_fit_scorer_parses_missing_skills():
    class ScoringSession:
        def post(self, url, json, headers, timeout):
            assert "<resume>" in json["contents"][0]["parts"][0]["text"]
            return FakeResponse(
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": (
                                            '{"score":8,"missing_skills":["Kubernetes"],'
                                            '"reason":"Strong Python match"}'
                                        )
                                    }
                                ]
                            }
                        }
                    ]
                }
            )

    job = Job(
        id="g-1",
        title="Python Intern",
        company="Example",
        location="Pune",
        work_mode=None,
        ctc_lpa=None,
        notice_period=None,
        source="google_jobs",
        url="https://example.com",
        description="Build Python services.",
    )
    scorer = GeminiFitScorer(api_key="test-key", session=ScoringSession())

    assert scorer.score(job, "Python developer") == (
        8,
        ["Kubernetes"],
        "Strong Python match",
    )


def test_sqlite_deduplicates_and_tracks_application_status(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite3")
    first = Job(
        id="ashby:acme:1",
        title="Backend Intern",
        company="Acme",
        location="Bengaluru",
        work_mode="onsite",
        ctc_lpa=None,
        notice_period=None,
        source="ashby",
        url="https://example.com/ashby",
        source_job_id="1",
    )
    duplicate = Job(
        id="google_jobs:g-1",
        title="backend intern",
        company=" ACME ",
        location="Bengaluru",
        work_mode="onsite",
        ctc_lpa=8,
        notice_period=None,
        source="google_jobs",
        url="https://example.com/google",
        source_job_id="g-1",
    )

    canonical_id, inserted = store.upsert_job(first)
    duplicate_id, duplicate_inserted = store.upsert_job(duplicate)
    assert inserted is True
    assert duplicate_inserted is False
    assert duplicate_id == canonical_id
    assert store.list_jobs(source="google_jobs")[0]["sources"] == "ashby,google_jobs"
    assert store.get_job(f"job_{first.dedupe_key[:8]}")["id"] == canonical_id

    store.set_status(f"job_{first.dedupe_key[:8]}", "SHORTLISTED", "Review")
    row = store.get_job(canonical_id)
    assert row["status"] == "SHORTLISTED"
    assert row["ctc_lpa"] == 8
    assert row["url"] == "https://example.com/google"


def test_legacy_email_status_is_not_migrated_as_applied(tmp_path):
    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps(
            {
                "jobs": {
                    "ashby:acme:role-1": {
                        "company": "Acme",
                        "title": "SWE Intern",
                        "location": "Pune",
                        "url": "https://example.com/job",
                        "status": "sent",
                        "sent_at": "2026-12-10T12:00:00+00:00",
                        "score": 90,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    store = JobStore(tmp_path / "jobs.sqlite3")

    assert store.import_legacy_state(state_path) == 1
    assert store.import_legacy_state(state_path) == 0
    row = store.get_job("ashby:acme:role-1")
    assert row["status"] == "NEW"
    assert row["legacy_status"] == "sent"
    assert row["notified_at"] == "2026-12-10T12:00:00+00:00"
    assert row["legacy_score"] == 90


def test_india_filters_and_unknown_salary_behavior():
    job = Job(
        id="g-1",
        title="Python Intern",
        company="Example",
        location="Remote, India",
        work_mode="remote",
        ctc_lpa=None,
        notice_period="Immediate joiners",
        source="google_jobs",
        url="https://example.com",
        description="Immediate joiners only.",
    )

    assert filter_job(job, ["Remote-India"], minimum_ctc=10, query="Python Intern")
    assert not filter_job(
        job, ["Remote-India"], candidate_notice="30 days", query="Python Intern"
    )
    assert not filter_job(job, ["Mumbai"], query="Python Intern")


def test_internship_query_excludes_full_time_roles():
    job = Job(
        id="g-2",
        title="Software Engineer",
        company="Example",
        location="Bengaluru",
        work_mode="onsite",
        ctc_lpa=None,
        notice_period=None,
        source="google_jobs",
        url="https://example.com",
    )

    assert not filter_job(job, ["Bengaluru"], query="software engineer internship")


def test_notice_filter_detects_strict_immediate_joiner_requirement():
    job = Job(
        id="g-3",
        title="Python Intern",
        company="Example",
        location="Pune",
        work_mode=None,
        ctc_lpa=None,
        notice_period=None,
        source="google_jobs",
        url="https://example.com",
        description="Only immediate joiners will be considered.",
    )

    assert not filter_job(job, ["Pune"], candidate_notice="30 days")


def test_referral_message_only_claims_skills_in_resume_and_job():
    job = Job(
        id="1",
        title="Python Intern",
        company="Example",
        location="Pune",
        work_mode=None,
        ctc_lpa=None,
        notice_period=None,
        source="ashby",
        url="https://example.com",
        description="Build Python services.",
    )
    message = build_referral_message(job, "I have used Python and Java.")

    assert "Python" in message
    assert "Java" not in message


def test_cli_lists_local_database_rows(tmp_path, monkeypatch):
    database_path = tmp_path / "jobs.sqlite3"
    captured = {}
    monkeypatch.setattr(cli, "DATABASE_PATH", database_path)
    monkeypatch.setattr(cli, "LEGACY_STATE_PATH", tmp_path / "missing-state.json")
    monkeypatch.setattr(cli, "render_jobs", lambda rows: captured.update(rows=rows))
    store = JobStore(database_path)
    store.upsert_job(
        Job(
            id="ashby:acme:role-1",
            title="SWE Intern",
            company="Acme",
            location="Pune",
            work_mode="onsite",
            ctc_lpa=None,
            notice_period=None,
            source="ashby",
            url="https://example.com/job",
            source_job_id="role-1",
        )
    )

    result = CliRunner().invoke(cli.app, ["list", "--limit", "10"])

    assert result.exit_code == 0, result.output
    assert captured["rows"][0]["title"] == "SWE Intern"
    assert captured["rows"][0]["company"] == "Acme"


@pytest.mark.parametrize(
    ("confirmed", "expected_status"),
    [(True, "APPLIED"), (False, "NEW")],
)
def test_apply_only_marks_applied_after_confirmation(
    tmp_path, monkeypatch, confirmed, expected_status
):
    database_path = tmp_path / "jobs.sqlite3"
    resume_path = tmp_path / "resume.md"
    resume_path.write_text("Python developer", encoding="utf-8")
    monkeypatch.setattr(cli, "DATABASE_PATH", database_path)
    monkeypatch.setattr(cli, "LEGACY_STATE_PATH", tmp_path / "missing-state.json")
    monkeypatch.setattr(cli, "RESUME_PATH", resume_path)
    monkeypatch.setattr(cli.pyperclip, "copy", lambda _: None)
    monkeypatch.setattr(cli.webbrowser, "open", lambda _: True)
    monkeypatch.setattr(cli.typer, "confirm", lambda *args, **kwargs: confirmed)
    store = JobStore(database_path)
    store.upsert_job(
        Job(
            id="ashby:acme:role-1",
            title="Python Intern",
            company="Acme",
            location="Pune",
            work_mode=None,
            ctc_lpa=None,
            notice_period=None,
            source="ashby",
            url="https://example.com/job",
            description="Build Python services.",
            source_job_id="role-1",
        )
    )

    result = CliRunner().invoke(cli.app, ["apply", "ashby:acme:role-1"])

    assert result.exit_code == 0, result.output
    assert JobStore(database_path).get_job("ashby:acme:role-1")["status"] == expected_status
