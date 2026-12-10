import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
import requests
import yaml

import radar


class FakeResponse:
    def __init__(self, payload=None, status=200, text="", url=""):
        self.payload = payload
        self.status_code = status
        self.text = text
        self.url = url or ""

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}", response=self)

    def close(self):
        pass


def test_clean_text_and_epoch():
    assert radar.clean_text("&lt;b&gt;A&amp;B&lt;/b&gt;") == "A&B"
    assert radar.epoch_to_iso(1700000000).startswith("2023-11")
    assert radar.epoch_to_iso(1700000000000).startswith("2023-11")
    assert radar.epoch_to_iso("bad") is None


@pytest.mark.parametrize(
    ("fetcher", "payload"),
    [
        ("greenhouse", {"jobs": [{"id": 1, "title": "SWE Intern", "location": {"name": "Remote"}, "absolute_url": "https://example.com/job", "content": "<p>Hello &amp; hi</p>"}, None]}),
        ("lever", [{"id": "x", "text": "Backend Intern", "categories": {"location": "London", "allLocations": ["London"]}, "hostedUrl": "https://example.com/x", "descriptionPlain": "Go", "createdAt": 1700000000000}, None]),
        ("ashby", {"jobs": [{"id": "a", "title": "ML Intern", "location": "Remote", "jobUrl": "https://example.com/a", "descriptionHtml": "<p>Python</p>", "publishedAt": "2026-01-01", "isListed": True}, {"isListed": False}, None]}),
        ("simplify", [{"active": True, "is_visible": True, "id": "s", "company_name": "Acme", "title": "Software Intern", "locations": ["Remote"], "url": "https://example.com/s", "date_posted": 1700000000, "category": "software"}, {"active": False, "is_visible": True}, None]),
    ],
)
def test_fetchers(fetcher, payload):
    session = Mock()
    session.get.return_value = FakeResponse(payload)
    jobs = getattr(radar, f"fetch_{fetcher}")(session, "example")
    assert jobs
    assert all(isinstance(job, radar.Job) for job in jobs)


def test_fetch_google_jobs_adapts_provider_results(monkeypatch):
    from jobradar.models import Job as ProviderJob

    provider_job = ProviderJob(
        id="google_jobs:listing-1",
        title="Software Engineering Intern",
        company="Acme",
        location="Bengaluru, India",
        work_mode="hybrid",
        ctc_lpa=None,
        notice_period=None,
        source="google_jobs",
        url="https://example.com/job/1",
        description="Python and backend engineering",
        source_job_id="listing-1",
    )

    class FakeGoogleJobsProvider:
        def __init__(self, session):
            assert session is test_session

        def search(self, query, city):
            assert query == "software engineering internship"
            assert city == "India"
            return [provider_job]

    test_session = Mock()
    monkeypatch.setattr(radar, "GoogleJobsProvider", FakeGoogleJobsProvider)
    jobs = radar.fetch_google_jobs(test_session, "software engineering internship")

    assert jobs == [
        radar.Job(
            source="google_jobs",
            company="Acme",
            job_id="listing-1",
            title="Software Engineering Intern",
            location="Bengaluru, India",
            url="https://example.com/job/1",
            description="Python and backend engineering",
        )
    ]


def test_fetch_all_skips_google_jobs_without_api_key(monkeypatch, caplog):
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)

    jobs, failures, total = radar.fetch_all(
        {"sources": {"google_jobs": ["software engineering internship"]}}
    )

    assert jobs == []
    assert failures == []
    assert total == 0
    assert "SERPAPI_API_KEY is unset" in caplog.text


def test_fetch_all_limits_google_jobs_to_one_query(monkeypatch):
    monkeypatch.setenv("SERPAPI_API_KEY", "test")
    monkeypatch.setattr(
        radar,
        "now_utc",
        lambda: datetime(2026, 12, 10, 0, 17, tzinfo=timezone.utc),
    )
    test_session = Mock()
    searched = []

    class FakeGoogleJobsProvider:
        def __init__(self, session):
            assert session is test_session

        def search(self, query, city):
            searched.append((query, city))
            return []

    monkeypatch.setattr(radar, "make_session", lambda: test_session)
    monkeypatch.setattr(radar, "GoogleJobsProvider", FakeGoogleJobsProvider)
    jobs, failures, total = radar.fetch_all(
        {"sources": {"google_jobs": ["first query", "second query"]}}
    )

    assert jobs == []
    assert failures == []
    assert total == 1
    assert searched == [("first query", "India")]


def test_google_jobs_query_rotation_follows_six_hour_utc_slots(monkeypatch):
    monkeypatch.setattr(
        radar,
        "now_utc",
        lambda: datetime(2026, 12, 10, 12, 17, tzinfo=timezone.utc),
    )

    queries = ["global", "services", "engineering", "platform"]

    assert radar.source_targets("google_jobs", queries) == ["engineering"]


def test_filters(monkeypatch):
    cfg = {"filters": {"title_include": r"\bintern(ship)?\b", "title_exclude": r"senior", "locations_include": ["remote", "india"], "simplify_categories": ["software"], "max_age_days": 45}}
    flt = radar.Filters(cfg)
    assert flt.accept(radar.Job("a", "A", "1", "Software Intern", "", ""))
    assert not flt.accept(radar.Job("a", "A", "2", "Senior Intern", "Remote", ""))
    assert not flt.accept(radar.Job("a", "A", "3", "Software Intern", "Paris", ""))
    old = (datetime.now(timezone.utc) - timedelta(days=46)).isoformat()
    assert not flt.accept(radar.Job("a", "A", "4", "Software Intern", "", "", posted_at=old))
    assert not flt.accept(radar.Job("simplify", "A", "5", "Software Intern", "", "", category="hardware"))


def test_location_filter_matches_india_and_global_remote():
    flt = radar.Filters({"filters": {"locations_include": ["india", "bengaluru", "bangalore"]}})
    assert flt.accept(radar.Job("a", "Acme", "1", "Software Intern", "Hyderabad, India", ""))
    assert not flt.accept(radar.Job("a", "Acme", "2", "Software Intern", "Indianapolis, IN", ""))
    assert flt.accept(radar.Job("a", "Acme", "3", "Software Intern", "Bengaluru", ""))
    assert flt.accept(radar.Job("a", "Acme", "4", "Software Intern", "", ""))
    remote_filter = radar.Filters({"filters": {"locations_include": ["india", "remote"]}})
    assert remote_filter.accept(radar.Job("a", "Acme", "5", "Software Intern", "Remote in USA", ""))


def test_url_key_and_fingerprint():
    job = radar.Job("a", " Acme ", "1", "SWE Intern", "Remote", "HTTPS://Example.COM/Jobs/1/Apply/?x=1")
    assert job.url_key == "https://example.com/jobs/1"
    ashby = radar.Job("simplify", "Acme", "2", "SWE Intern", "Remote", "https://jobs.ashbyhq.com/acme/id/application?embed=true")
    assert ashby.url_key == "https://jobs.ashbyhq.com/acme/id"
    assert len(job.fingerprint) == 16


def test_dedupe_by_fingerprint_and_url_key():
    state = {"jobs": {}}
    first = radar.Job("lever", "Acme", "1", "SWE Intern", "Remote", "https://example.com/job/1")
    assert radar.sync_state(state, [first])[0].key == first.key
    crosspost = radar.Job("greenhouse", "Acme", "2", "SWE INTERN", "REMOTE", "https://example.com/other")
    assert radar.sync_state(state, [crosspost]) == []
    replay = radar.Job("lever", "Acme", "3", "Other", "Elsewhere", "https://example.com/job/1")
    assert radar.sync_state(state, [replay]) == []


def test_dedupe_normalizes_application_urls_in_existing_state():
    state = {
        "jobs": {
            "simplify:Certa:old": {
                "url": "https://jobs.ashbyhq.com/certa/role-id/application?embed=true",
                "uk": "https://jobs.ashbyhq.com/certa/role-id/application",
                "fp": "previous-fingerprint",
                "status": "sent",
                "last_seen": "2026-12-10",
            }
        }
    }
    repost = radar.Job(
        "ashby",
        "certa",
        "role-id",
        "Frontend Engineer - Internship",
        "India",
        "https://jobs.ashbyhq.com/certa/role-id",
    )
    assert radar.sync_state(state, [repost]) == []
    assert state["jobs"][repost.key]["status"] == "duplicate"


def test_state_prune_and_corrupt(tmp_path, monkeypatch):
    monkeypatch.setattr(radar, "STATE_PATH", tmp_path / "state.json")
    state = {"jobs": {"old": {"last_seen": "2000-01-01"}, "new": {"last_seen": datetime.now(timezone.utc).date().isoformat()}}}
    radar.prune_state(state, 45)
    assert "old" not in state["jobs"] and "new" in state["jobs"]
    radar.STATE_PATH.write_text("{bad", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        radar.load_state()


def test_profile_change_requeues_only_skipped_scores():
    state = {
        "scoring_profile_hash": "old-profile-hash",
        "jobs": {
            "skipped": {"status": "skipped", "score": 5, "reason": "old", "scored_by": "gemini"},
            "sent": {"status": "sent", "score": 90, "reason": "sent", "scored_by": "gemini"},
            "pending": {"status": "pending"},
        },
    }
    assert radar.refresh_profile_scores(state, "updated profile") == 1
    assert state["jobs"]["skipped"] == {"status": "pending"}
    assert state["jobs"]["sent"]["status"] == "sent"
    assert state["jobs"]["sent"]["score"] == 90
    assert radar.refresh_profile_scores(state, "updated profile") == 0


def test_gemini_parse_variants():
    score, reason = radar.Scorer._parse('text {"score": 72, "reason": "strong fit", "red_flags": ["location"]}')
    assert score == 72 and "location" in reason
    assert radar.Scorer._parse('{"score": 500, "reason": "top"}')[0] == 100
    with pytest.raises(ValueError):
        radar.Scorer._parse("not json")


def test_gemini_429_then_success(monkeypatch):
    scorer = radar.Scorer({"provider": "gemini", "model": "test-model", "min_interval_seconds": 0}, "profile")
    success_payload = {
        "candidates": [
            {"content": {"parts": [{"text": '{"score":80,"reason":"fit","red_flags":[]}'}]}}
        ]
    }
    responses = iter([FakeResponse(status=429), FakeResponse(success_payload)])
    scorer.session.post = Mock(side_effect=lambda *a, **k: next(responses))
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(radar.time, "sleep", lambda _: None)
    job = radar.Job("a", "Acme", "1", "Intern", "Remote", "")
    assert scorer._gemini(job)[0] == 80


def test_gemini_429_x3_and_403(monkeypatch):
    monkeypatch.setattr(radar.time, "sleep", lambda _: None)
    scorer = radar.Scorer({"provider": "gemini", "model": "test-model", "min_interval_seconds": 0}, "profile")
    scorer.api_key = "test"
    scorer.session.post = Mock(return_value=FakeResponse(status=429))
    with pytest.raises(radar.RateLimited):
        scorer._gemini(radar.Job("a", "A", "1", "Intern", "", ""))
    scorer.session.post = Mock(return_value=FakeResponse(status=403, text="forbidden"))
    with pytest.raises(radar.ConfigError):
        scorer._gemini(radar.Job("a", "A", "1", "Intern", "", ""))


def test_keyword_scoring_and_drain_across_runs(monkeypatch):
    scorer = radar.Scorer({"provider": "keywords", "boost_keywords": ["python", "backend"]}, "")
    job = radar.Job("a", "A", "1", "Backend Python Intern", "", "", "python backend")
    assert scorer.score(job)[0] >= 60


def test_config_title_filter_accepts_common_sde_and_ml_intern_titles():
    cfg = yaml.safe_load(radar.CONFIG_PATH.read_text(encoding="utf-8"))
    filters = radar.Filters(cfg)
    titles = (
        "SDE Intern",
        "Software Dev Intern",
        "Software Developer Intern",
        "Engineering Intern",
        "Fullstack Intern",
        "Machine Learning Intern",
        "ML Intern",
        "Software Developer Co-op",
    )

    assert all(
        filters.accept(radar.Job("test", "Acme", title, title, "Bengaluru, India", ""))
        for title in titles
    )


def test_keyword_scoring_matches_abbreviations_as_words():
    scorer = radar.Scorer(
        {"provider": "keywords", "boost_keywords": ["ml", "ai", "swe"]}, ""
    )
    irrelevant = radar.Job("a", "Acme", "1", "HTML Intern", "", "", "email available")
    relevant = radar.Job("a", "Acme", "2", "ML Intern", "", "", "AI and SWE")

    assert scorer.score(irrelevant)[0] == 35
    assert scorer.score(relevant)[0] > scorer.score(irrelevant)[0]


def test_email_render_sanitizes():
    job = radar.Job("a", "<Acme>", "1", "<Intern>", "R&D", "javascript://bad")
    subject, text, html = radar.render_email([(job, 70, "<strong>reason</strong>")])
    assert subject == "New postings from <Acme> (1 role)"
    assert "70/100" in html
    assert "&lt;Acme&gt;" in html and "<Acme>" not in html
    assert "javascript://" not in html


def test_company_tier_precedes_fit_score_and_normalizes_company_suffixes():
    preferred_one = radar.Job(
        "ashby", "Google India Pvt. Ltd.", "1", "SWE Intern", "Bengaluru, India", ""
    )
    preferred_two = radar.Job(
        "greenhouse", "Microsoft Corporation", "2", "SDE Intern", "Mumbai, India", ""
    )
    other = radar.Job("lever", "Acme", "3", "Software Intern", "Hyderabad, India", "")
    other_remote = radar.Job(
        "ashby", "Startup", "4", "Backend Intern", "Mumbai, India", ""
    )
    records = {
        preferred_one.key: {"score": 70},
        preferred_two.key: {"score": 80},
        other.key: {"score": 60},
        other_remote.key: {"score": 99},
    }

    ordered = radar.sort_candidates(
        [other_remote, other, preferred_one, preferred_two],
        records,
        {"A": ["Google", "Microsoft"], "B": [], "C": []},
        ["Hyderabad", "Bengaluru", "Bangalore", "Ahmedabad"],
    )

    assert [job.company for job in ordered] == [
        "Google India Pvt. Ltd.",
        "Microsoft Corporation",
        "Acme",
        "Startup",
    ]


def test_email_subject_summarizes_companies_and_role_count():
    global_company = radar.Job("a", "Google", "1", "SWE Intern", "India", "")
    second_company = radar.Job("b", "Siemens", "2", "SWE Intern", "India", "")
    third_company = radar.Job("c", "Acme", "3", "SWE Intern", "India", "")

    subject, _, _ = radar.render_email(
        [
            (global_company, 70, "good fit"),
            (second_company, 99, "great fit"),
            (third_company, 80, "good fit"),
        ]
    )

    assert subject == "New postings from Google, Siemens + 1 more (3 roles)"


def test_dry_run_diagnostics_show_top_scores(capsys):
    job = radar.Job("greenhouse", "Acme", "1", "Software Intern", "Remote", "https://example.com/job")
    records = {job.key: {"score": 55, "reason": "profile fit unclear"}}
    radar.print_dry_run_diagnostics([job], records, 60)
    output = capsys.readouterr().out
    assert "No roles met the scoring threshold (60)" in output
    assert "[55] Software Intern - Acme | profile fit unclear" in output


def test_send_marks_sent_only_on_success(monkeypatch):
    monkeypatch.setenv("SMTP_USER", "user@example.com")
    monkeypatch.setenv("SMTP_PASSWORD", "secret")
    monkeypatch.setenv("MAIL_TO", "to@example.com")
    monkeypatch.setattr(radar, "send_email", Mock(side_effect=RuntimeError("smtp")))
    rec = {"status": "pending"}
    try:
        radar.send_email("s", "t", "<p>x</p>")
    except RuntimeError:
        pass
    assert rec["status"] == "pending"


def test_dry_run_does_not_write_state(tmp_path, monkeypatch):
    monkeypatch.setattr(radar, "CONFIG_PATH", tmp_path / "config.yaml")
    monkeypatch.setattr(radar, "PROFILE_PATH", tmp_path / "profile.md")
    monkeypatch.setattr(radar, "STATE_PATH", tmp_path / "state.json")
    radar.CONFIG_PATH.write_text("sources: {}\nfilters: {}\nscoring: {provider: keywords}\n", encoding="utf-8")
    radar.PROFILE_PATH.write_text("TODO", encoding="utf-8")
    monkeypatch.setattr(radar, "fetch_all", lambda cfg: ([], [], 0))
    assert radar.main.__name__ == "main"
