#!/usr/bin/env python3
"""Internship radar.

Pulls open roles straight from ATS public APIs (Greenhouse, Lever, Ashby) and the
Simplify community feed, filters them, dedupes against a persisted state file,
scores new ones against profile.md (Gemini free tier, or keywords), and emails a digest.

A role that disappears from the live API is closed by definition, which is what
removes the "stale / already filled" problem you get from search-based discovery.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import logging
import os
import re
import smtplib
import ssl
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import requests
import yaml
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from jobradar.providers.google_jobs import GoogleJobsProvider

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.yaml"
PROFILE_PATH = ROOT / "profile.md"
STATE_PATH = ROOT / "state.json"

DESC_LIMIT = 15000
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")

log = logging.getLogger("radar")


def normalize_url_key(url: str | None) -> str:
    if not url:
        return ""
    base = re.sub(r"[?#].*$", "", url.lower()).rstrip("/")
    return re.sub(r"/(?:apply|application)$", "", base)


# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------
def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def clean_text(raw: str | None, limit: int = DESC_LIMIT) -> str:
    text = html.unescape(raw or "")
    text = TAG_RE.sub(" ", text)
    text = html.unescape(text)
    return WS_RE.sub(" ", text).strip()[:limit]


def epoch_to_iso(value) -> str | None:
    if not value:
        return None
    try:
        seconds = float(value)
        if seconds > 1e11:  # milliseconds
            seconds /= 1000
        return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def make_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=1.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET", "HEAD"),
    )
    session.mount("https://", HTTPAdapter(max_retries=retry, pool_maxsize=20))
    session.headers["User-Agent"] = "internship-radar/1.0 (personal use)"
    return session


@dataclass
class Job:
    source: str
    company: str
    job_id: str
    title: str
    location: str
    url: str
    description: str = ""
    posted_at: str | None = None
    category: str = ""
    date_precision: str = "unknown"

    @property
    def key(self) -> str:
        return f"{self.source}:{self.company}:{self.job_id}"

    @property
    def fingerprint(self) -> str:
        raw = f"{self.company}|{self.title}|{self.location}".lower()
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    @property
    def url_key(self) -> str:
        return normalize_url_key(self.url)


# ----------------------------------------------------------------------------
# fetchers: (session, target) -> list[Job]
# ----------------------------------------------------------------------------
def fetch_greenhouse(session: requests.Session, slug: str) -> list[Job]:
    resp = session.get(
        f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
        params={"content": "true"},
        timeout=30,
    )
    resp.raise_for_status()
    jobs = []
    payload = resp.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ValueError("unexpected Greenhouse response")
    for item in payload["jobs"]:
        if not isinstance(item, dict):
            continue
        try:
            job_id = item.get("id")
            title = item.get("title")
            if job_id is None or not isinstance(title, str):
                continue
            location = item.get("location")
            location_name = location.get("name", "") if isinstance(location, dict) else ""
            jobs.append(
                Job(
                    source="greenhouse",
                    company=slug,
                    job_id=str(job_id),
                    title=title,
                    location=str(location_name or ""),
                    url=str(item.get("absolute_url") or ""),
                    description=clean_text(item.get("content")),
                    posted_at=item.get("first_published"),
                    date_precision="exact" if item.get("first_published") else "unknown",
                )
            )
        except (AttributeError, TypeError, ValueError) as exc:
            log.warning("skipping malformed Greenhouse item: %s", exc)
    return jobs


def fetch_lever(session: requests.Session, slug: str) -> list[Job]:
    resp = session.get(
        f"https://api.lever.co/v0/postings/{slug}", params={"mode": "json"}, timeout=30
    )
    resp.raise_for_status()
    jobs = []
    payload = resp.json()
    if not isinstance(payload, list):
        raise ValueError("unexpected Lever response")
    for item in payload:
        if not isinstance(item, dict):
            continue
        try:
            job_id = item.get("id")
            title = item.get("text")
            if job_id is None or not isinstance(title, str):
                continue
            cats = item.get("categories")
            cats = cats if isinstance(cats, dict) else {}
            all_locations = cats.get("allLocations")
            all_locations = all_locations if isinstance(all_locations, list) else []
            location = cats.get("location") or ", ".join(str(v) for v in all_locations)
            jobs.append(
                Job(
                    source="lever",
                    company=slug,
                    job_id=str(job_id),
                    title=title,
                    location=str(location or ""),
                    url=str(item.get("hostedUrl") or item.get("applyUrl") or ""),
                    description=clean_text(item.get("descriptionPlain")),
                    posted_at=epoch_to_iso(item.get("createdAt")),
                    date_precision="exact" if epoch_to_iso(item.get("createdAt")) else "unknown",
                )
            )
        except (AttributeError, TypeError, ValueError) as exc:
            log.warning("skipping malformed Lever item: %s", exc)
    return jobs


def fetch_ashby(session: requests.Session, slug: str) -> list[Job]:
    from jobradar.providers.ashby import fetch_ashby as fetch_ashby_provider

    return [
        Job(
            source=job.source,
            company=job.company,
            job_id=job.source_job_id or job.id,
            title=job.title,
            location=job.location,
            url=job.url,
            description=job.description,
            posted_at=job.posted_at,
            date_precision="exact" if job.posted_at else "unknown",
        )
        for job in fetch_ashby_provider(session, slug)
    ]


def fetch_simplify(session: requests.Session, url: str) -> list[Job]:
    resp = session.get(url, timeout=90)
    resp.raise_for_status()
    jobs = []
    payload = resp.json()
    if not isinstance(payload, list):
        raise ValueError("unexpected Simplify response")
    for item in payload:
        if not isinstance(item, dict) or item.get("active") is not True or item.get("is_visible") is not True:
            continue
        try:
            terms_raw = item.get("terms")
            terms_raw = terms_raw if isinstance(terms_raw, list) else []
            locations_raw = item.get("locations")
            locations_raw = locations_raw if isinstance(locations_raw, list) else []
            terms = ", ".join(str(v) for v in terms_raw)
            title = item.get("title")
            company = item.get("company_name")
            job_url = item.get("url")
            if not isinstance(title, str) or not isinstance(company, str) or not isinstance(job_url, str):
                continue
            jobs.append(
                Job(
                    source="simplify",
                    company=company,
                    job_id=str(item.get("id") or job_url),
                    title=title,
                    location=", ".join(str(v) for v in locations_raw),
                    url=job_url,
                    description=f"Terms: {terms}. Sponsorship: {item.get('sponsorship', 'unknown')}.",
                    posted_at=epoch_to_iso(item.get("date_posted")),
                    date_precision="exact" if item.get("date_posted") else "unknown",
                    category=str(item.get("category") or ""),
                )
            )
        except (AttributeError, TypeError, ValueError) as exc:
            log.warning("skipping malformed Simplify item: %s", exc)
    return jobs


def fetch_google_jobs(session: requests.Session, query: str) -> list[Job]:
    jobs = GoogleJobsProvider(session=session).search(query, "India")
    return [
        Job(
            source="google_jobs",
            company=job.company,
            job_id=job.source_job_id or job.id,
            title=job.title,
            location=job.location,
            url=job.url,
            description=job.description,
            posted_at=job.posted_at,
            date_precision="unknown",
        )
        for job in jobs
    ]


FETCHERS = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "simplify": fetch_simplify,
    "google_jobs": fetch_google_jobs,
}


def source_targets(kind: str, targets: list[str] | None) -> list[str]:
    configured = list(targets or [])
    if kind == "google_jobs" and len(configured) > 1:
        now = now_utc()
        six_hour_slot = now.date().toordinal() * 4 + now.hour // 6
        query_index = six_hour_slot % len(configured)
        log.info(
            "Google Jobs query slot %d/%d selected",
            query_index + 1,
            len(configured),
        )
        return [configured[query_index]]
    return configured


def fetch_all(cfg: dict) -> tuple[list[Job], list[str], int]:
    session = make_session()
    tasks = []
    for kind, targets in (cfg.get("sources") or {}).items():
        if kind not in FETCHERS:
            log.warning("unknown source type %r in config, skipping", kind)
            continue
        if kind == "google_jobs" and not os.environ.get("SERPAPI_API_KEY"):
            log.warning(
                "optional Google Jobs source skipped: SERPAPI_API_KEY is unset"
            )
            continue
        tasks.extend((kind, target) for target in source_targets(kind, targets))

    jobs: list[Job] = []
    failures: list[str] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(FETCHERS[k], session, t): (k, t) for k, t in tasks}
        for future in as_completed(futures):
            kind, target = futures[future]
            try:
                jobs.extend(future.result())
            except Exception as exc:  # one bad slug must not kill the run
                failures.append(f"{kind}:{target}")
                log.warning("fetch failed for %s:%s (%s)", kind, target, exc)
    return jobs, failures, len(tasks)


# ----------------------------------------------------------------------------
# filtering
# ----------------------------------------------------------------------------
class Filters:
    def __init__(self, cfg: dict):
        f = cfg.get("filters") or {}
        self.include = re.compile(f.get("title_include", r"\bintern(ship)?\b"), re.I)
        exclude = f.get("title_exclude")
        self.exclude = re.compile(exclude, re.I) if exclude else None
        self.locations = [s.lower() for s in f.get("locations_include") or []]
        self.categories = {s.lower() for s in f.get("simplify_categories") or []}
        self.role = re.compile(f.get("title_role_include", r"(?i)\b(software|sde|swe|developer|engineer|engineering|backend|back-end|front-?end|full-?stack|data|ml|machine learning|ai|devops|cloud|platform|security|mobile|android|ios|qa|sdet|research)\b")) if f.get("title_role_include", "enabled") else None
        self.fresh_cfg = f

    def accept(self, job: Job) -> bool:
        if not self.include.search(job.title):
            return False
        if self.role and not self.role.search(job.title):
            return False
        if self.exclude and self.exclude.search(job.title):
            return False
        if self.locations:
            loc = job.location.lower()
            if not loc or not any(
                bool(re.search(r"\bindia\b", loc))
                if s.strip().lower() == "india"
                else s.lower() in loc
                for s in self.locations
            ):
                return False
        if self.categories and job.category and job.category.lower() not in self.categories:
            return False
        return True


@dataclass
class FreshnessResult:
    fresh: bool
    age_hours: float | None
    basis: str
    label: str


def parse_datetime(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def evaluate_freshness(job: Job, now: datetime, first_seen_at: str | None, cfg: dict) -> FreshnessResult:
    f = cfg.get("filters") or {}
    limit = float(f.get("max_age_hours", 24))
    precision = job.date_precision if job.date_precision in {"exact", "day", "unknown"} else "unknown"
    posted = parse_datetime(job.posted_at)
    if precision == "exact" and posted:
        age = (now - posted).total_seconds() / 3600
        if age < -1:
            precision = "unknown"
        else:
            age = max(0.0, age)
            return FreshnessResult(age <= limit, age, "posted", f"posted {int(age)}h ago")
    if precision == "day" and posted:
        start = posted.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        age = max(0.0, (now - start).total_seconds() / 3600)
        ok = age <= limit + float(f.get("day_precision_slack_hours", 0))
        label = "posted today" if start.date() == now.date() else f"posted {age / 24:.0f}d ago"
        return FreshnessResult(ok, age, "posted", label)
    if f.get("unknown_date_policy", "first_seen") == "exclude":
        return FreshnessResult(False, None, "unknown", "age unverified")
    first = parse_datetime(first_seen_at)
    if first is None:
        return FreshnessResult(False, None, "unknown", "age unverified")
    age = max(0.0, (now - first).total_seconds() / 3600)
    return FreshnessResult(age <= limit, age, "first_seen", f"age unverified, first seen {int(age)}h ago")


# ----------------------------------------------------------------------------
# state
# ----------------------------------------------------------------------------
def load_state() -> dict:
    if not STATE_PATH.exists():
        return {"jobs": {}}
    try:
        return json.loads(STATE_PATH.read_text("utf-8"))
    except json.JSONDecodeError:
        # Refuse to silently reset: that would re-email every open role.
        log.error("state.json is corrupt; fix or delete it deliberately")
        raise


def save_state(state: dict) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(STATE_PATH)


def prune_state(state: dict, days: int) -> None:
    cutoff = (now_utc() - timedelta(days=days)).date().isoformat()
    state["jobs"] = {
        k: r for k, r in state["jobs"].items() if r.get("last_seen", "") >= cutoff
    }


def sync_state(state: dict, jobs: list[Job], cfg: dict | None = None, source_ids: set[str] | None = None, reseed: bool = False) -> list[Job]:
    """Register accepted jobs while preserving first observation and baseline status."""
    cfg = cfg or {}
    records = state.setdefault("jobs", {})
    today = now_utc().date().isoformat()
    stamp = now_utc().isoformat(timespec="seconds")
    known_sources = set(state.setdefault("sources_seen", []))
    seen_fp = {r.get("fp") for r in records.values() if r.get("fp")}
    seen_uk = {normalize_url_key(r.get("url") or r.get("uk")) for r in records.values() if r.get("url") or r.get("uk")}
    pending = []
    for job in jobs:
        rec = records.get(job.key)
        if rec is None:
            duplicate = job.fingerprint in seen_fp or (job.url_key and job.url_key in seen_uk)
            rec = records[job.key] = {"company": job.company, "title": job.title, "location": job.location,
                "url": job.url, "fp": job.fingerprint, "uk": job.url_key, "first_seen": today,
                "first_seen_at": stamp, "status": "duplicate" if duplicate else "pending"}
            seen_fp.add(job.fingerprint)
            if job.url_key: seen_uk.add(job.url_key)
        if not rec.get("first_seen_at"):
            rec["first_seen_at"] = f"{rec.get('first_seen', today)}T00:00:00+00:00"
        rec["last_seen"] = today
        rec.update({"posted_at": job.posted_at, "date_precision": job.date_precision})
        matched, missing, pct = match_job(job, cfg)
        rec.update({"match_pct": pct, "matched": matched[:12], "missing": missing[:12]})
        result = evaluate_freshness(job, now_utc(), rec["first_seen_at"], cfg)
        rec["freshness_label"] = result.label
        source_id = f"{job.source}:{job.company}" if job.source != "simplify" else "simplify"
        if reseed and rec.get("status") != "sent" and result.basis != "posted":
            rec["status"] = "baseline"
        elif rec.get("status") == "pending" and source_id not in known_sources and result.basis != "posted":
            rec["status"] = "baseline"
        if rec.get("status") == "pending": pending.append(job)
    if source_ids is not None:
        known_sources.update(source_ids)
    state["sources_seen"] = sorted(known_sources)
    return pending


def match_job(job: Job, cfg: dict) -> tuple[list[str], list[str], int | None]:
    vocab = yaml.safe_load((ROOT / "skills_vocab.yaml").read_text("utf-8")) or {}
    matching = cfg.get("matching") or {}
    my_skills = {str(x).casefold() for x in matching.get("my_skills", [])}
    text = f"{job.title} {job.description}"[:int(matching.get("description_chars", 15000))]
    found = []
    for canonical, aliases in vocab.items():
        if not isinstance(canonical, str): continue
        patterns = [canonical] + (aliases if isinstance(aliases, list) else [])
        hit = False
        for alias in patterns:
            alias = str(alias)
            if canonical.casefold() in {"go", "r", "c", "swift", "rust", "spring", "express", "react", "spark", "hive"}:
                # Ambiguous terms only count in explicitly technical, capitalized/list contexts.
                if canonical.casefold() == "go": hit |= bool(re.search(r"\b(?:Golang|Go(?=\s*[,/]|\s+(?:developer|programming|language)))", text))
                else: hit |= bool(re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", text)) and bool(re.search(r"(?i)\b(skill|experience|proficient|programming|framework|language|technology|stack)\b", text))
            else:
                hit |= bool(re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", text, re.I))
        if hit: found.append(canonical)
    found = sorted(set(found), key=str.casefold)
    matched = [skill for skill in found if skill.casefold() in my_skills]
    missing = [skill for skill in found if skill.casefold() not in my_skills]
    pct = round(100 * len(matched) / len(found)) if len(found) >= int(matching.get("min_signal", 3)) else None
    return matched, missing, pct


COMPANY_SUFFIXES = {
    "ag",
    "co",
    "corp",
    "corporation",
    "inc",
    "incorporated",
    "limited",
    "llc",
    "ltd",
    "plc",
    "private",
    "pvt",
    "nv",
    "se",
}


def normalize_company_name(company: str) -> str:
    words = re.findall(r"[a-z0-9]+", company.casefold())
    return " ".join(word for word in words if word not in COMPANY_SUFFIXES)


def company_tier_rank(company: str, tiers: dict) -> int:
    normalized_company = normalize_company_name(company)
    for rank, tier in enumerate(("A", "B", "C")):
        for preferred in tiers.get(tier) or []:
            if not isinstance(preferred, str):
                continue
            normalized_preferred = normalize_company_name(preferred)
            if normalized_preferred and (
                normalized_company == normalized_preferred
                or normalized_company.startswith(f"{normalized_preferred} ")
            ):
                return rank
    return 3


def location_priority(location: str, preferred_locations: list[str]) -> int:
    normalized_location = location.casefold()
    if any(
        re.search(rf"\b{re.escape(city.casefold())}\b", normalized_location)
        for city in preferred_locations
    ):
        return 0
    if re.search(r"\bindia\b", normalized_location):
        return 1
    if re.search(r"\bremote\b", normalized_location):
        return 2
    return 3


def sort_candidates(
    candidates: list[Job],
    records: dict,
    tiers: dict,
    preferred_locations: list[str] | None = None,
) -> list[Job]:
    preferred_locations = preferred_locations or []
    return sorted(candidates, key=lambda job: records[job.key].get("posted_at") or records[job.key].get("first_seen_at", ""), reverse=True)


# ----------------------------------------------------------------------------
# scoring
# ----------------------------------------------------------------------------
# ----------------------------------------------------------------------------
# liveness (only needed for the aggregator feed; ATS lists are live by construction)
# ----------------------------------------------------------------------------
def is_live(session: requests.Session, job: Job) -> bool:
    if not job.url:
        return False
    try:
        resp = session.get(job.url, timeout=20, allow_redirects=True, stream=True)
        resp.close()
    except requests.RequestException:
        return True  # unknown is not dead; do not drop on network noise
    if resp.status_code in (404, 410):
        return False
    return "error=true" not in resp.url


def drop_dead(session: requests.Session, jobs: list[Job], records: dict) -> list[Job]:
    to_check = [j for j in jobs if j.source == "simplify"]
    dead: set[str] = set()
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(is_live, session, j): j for j in to_check}
        for future in as_completed(futures):
            job = futures[future]
            if not future.result():
                dead.add(job.key)
                records[job.key]["status"] = "dead"
                log.info("dropped dead link: %s %s", job.company, job.title)
    return [j for j in jobs if j.key not in dead]


# ----------------------------------------------------------------------------
# email
# ----------------------------------------------------------------------------
def render_email(rows: list[tuple[Job, dict]]) -> tuple[str, str, str]:
    n = len(rows)
    subject = f"[radar] {n} new internship{'s' if n != 1 else ''} in the last 24h"
    headers = ["Posted", "Role", "Company", "Location", "Match", "Matched skills", "Missing skills", "Apply link"]
    plain = [subject]
    html_rows = []
    normalized_rows = [(job, rec if isinstance(rec, dict) else {}) for job, rec, *_ in rows]
    for job, rec in normalized_rows:
        pct = rec.get("match_pct")
        found_count = len(rec.get("matched", [])) + len(rec.get("missing", []))
        match = f"{pct}% ({len(rec.get('matched', []))}/{found_count})" if pct is not None else "n/a"
        values = [rec.get("freshness_label", "age unverified"), job.title, job.company, job.location or "Not specified", match,
                  ", ".join(rec.get("matched", [])) or "?", ", ".join(rec.get("missing", [])) or "?", job.url]
        plain.append(" | ".join(str(v) for v in values))
        url = job.url if job.url.startswith(("http://", "https://")) else ""
        cells = [*(html.escape(str(v)) for v in values[:-1]),
                 f'<a href="{html.escape(url, quote=True)}">Apply</a>' if url else "Link unavailable"]
        html_rows.append("<tr>" + "".join(f"<td>{v}</td>" for v in cells) + "</tr>")
    table = "<table><thead><tr>" + "".join(f"<th>{html.escape(h)}</th>" for h in headers) + "</tr></thead><tbody>" + "".join(html_rows) + "</tbody></table>"
    return subject, "\n".join(plain), table


def send_email(subject: str, text_body: str, html_body: str) -> None:
    user = os.environ["SMTP_USER"]
    password = os.environ["SMTP_PASSWORD"]
    recipient = os.environ.get("MAIL_TO") or user
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "465"))

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = recipient
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=30) as srv:
        srv.login(user, password)
        srv.send_message(msg)


def print_dry_run_diagnostics(jobs: list[Job], records: dict, threshold: int) -> None:
    scored = [
        (job, records[job.key]["score"], records[job.key].get("reason", ""))
        for job in jobs
        if "score" in records.get(job.key, {})
    ]
    scored.sort(key=lambda row: (-row[1], row[0].company.casefold(), row[0].title.casefold()))
    print(f"No roles met the scoring threshold ({threshold}).")
    if not scored:
        print("No roles were scored in this run.")
        return
    print("Highest-scoring roles below the threshold:")
    for job, score, reason in scored[:5]:
        print(f"[{score}] {job.title} - {job.company} | {reason}")


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------
def main() -> int:
    parser = argparse.ArgumentParser(description="Internship radar")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--check-sources", action="store_true")
    parser.add_argument("--reseed", action="store_true")
    parser.add_argument("--explain")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = yaml.safe_load(CONFIG_PATH.read_text("utf-8")) or {}
    fcfg = cfg.setdefault("filters", {})
    if "max_age_hours" not in fcfg:
        if "max_age_days" in fcfg:
            log.warning("max_age_days is deprecated; converting to max_age_hours")
            fcfg["max_age_hours"] = float(fcfg.pop("max_age_days")) * 24
        else: fcfg["max_age_hours"] = 24
    matching = cfg.get("matching") or {}
    vocab = yaml.safe_load((ROOT / "skills_vocab.yaml").read_text("utf-8")) or {}
    for skill in matching.get("my_skills", []):
        if skill not in vocab:
            closest = min(vocab, key=lambda v: _edit_distance(skill.casefold(), v.casefold())) if vocab else ""
            log.warning("unknown skill %r; closest vocabulary name: %s", skill, closest)
    fetched, failures, total = fetch_all(cfg)
    if args.check_sources:
        print("source\ttotal\tpassing\t<24h\t24-72h\t3-7d\t>7d\tunknown\tprecision")
        filters = Filters(cfg); now = now_utc()
        grouped = {}
        for j in fetched:
            if j.source in {"greenhouse", "lever", "ashby"}:
                sid = f"{j.source}:{j.company}"
            else:
                targets = source_targets(j.source, cfg.get("sources", {}).get(j.source))
                sid = f"{j.source}:{targets[0]}" if targets else j.source
            grouped.setdefault(sid, []).append(j)
        for sid, group in sorted(grouped.items()):
            passing = [j for j in group if filters.accept(j)]
            buckets = [0, 0, 0, 0, 0]
            for j in group:
                x = evaluate_freshness(j, now, now.isoformat(), cfg)
                idx = 4 if x.age_hours is None else (0 if x.age_hours < 24 else 1 if x.age_hours < 72 else 2 if x.age_hours < 168 else 3)
                buckets[idx] += 1
            print(f"{sid}\t{len(group)}\t{len(passing)}\t" + "\t".join(map(str,buckets)) + "\t" + ",".join(sorted({j.date_precision for j in group})))
        for failure in failures: print(f"{failure}\t0\t0\t0\t0\t0\t0\t0\tFAIL")
        return 1 if total and len(failures) == total else 0
    state_exists = STATE_PATH.exists()
    state = load_state(); records = state.setdefault("jobs", {})
    now = now_utc()
    # Expire old pending jobs before adding new candidates.
    expired = 0
    for rec in records.values():
        if rec.get("status") == "pending":
            j = Job("", rec.get("company", ""), "", rec.get("title", ""), rec.get("location", ""), rec.get("url", ""), posted_at=rec.get("posted_at"), date_precision=rec.get("date_precision", "unknown"))
            if not evaluate_freshness(j, now, rec.get("first_seen_at"), cfg).fresh:
                rec["status"] = "expired"; expired += 1
    if expired: log.info("expired %d stale pending roles", expired)
    flt = Filters(cfg)
    accepted = [j for j in fetched if flt.accept(j)]
    success_ids = {f"{kind}:{target}" if kind != "simplify" else "simplify" for kind, targets in cfg.get("sources", {}).items() for target in source_targets(kind, targets) if f"{kind}:{target}" not in failures and kind not in failures}
    # Provider failures are named kind:target. Never baseline records from a source that failed.
    accepted = [j for j in accepted if f"{j.source}:{j.company}" not in failures and j.source not in failures]
    pending = sync_state(state, accepted, cfg, success_ids, args.reseed)
    for job in pending:
        res = evaluate_freshness(job, now_utc(), records[job.key].get("first_seen_at"), cfg)
        if not res.fresh:
            records[job.key]["status"] = "expired"
    pending = [j for j in pending if records[j.key].get("status") == "pending"]
    pending.sort(key=lambda j: records[j.key].get("posted_at") or records[j.key].get("first_seen_at", ""), reverse=True)
    if args.explain:
        matches = [j for j in accepted if args.explain in j.key or args.explain in j.url]
        if matches:
            j = matches[0]; rec = records[j.key]; fresh = evaluate_freshness(j, now, rec.get("first_seen_at"), cfg)
            print(f"job={j.key}\ntitle_gate={bool(flt.include.search(j.title))}\nrole_gate={bool(flt.role.search(j.title)) if flt.role else True}\nlocation={j.location}\ndate_field=posted_at\nprecision={j.date_precision}\nage_hours={fresh.age_hours}\nbasis={fresh.basis}\nfresh={fresh.fresh}\nduplicate={rec.get('status') == 'duplicate'}\nbaseline={rec.get('status') == 'baseline'}\nmatched={rec.get('matched')}\nmissing={rec.get('missing')}\nmatch_pct={rec.get('match_pct')}")
        else: print("No matching fetched job")
    if args.reseed:
        baseline = sum(1 for r in records.values() if r.get("status") == "baseline")
        print(f"Reseed complete: {baseline} baseline roles; no email sent.")
        save_state(state); return 0
    max_email = int((cfg.get("email") or {}).get("max_per_email", (cfg.get("scoring") or {}).get("max_per_email", 100)))
    batch = pending[:max_email]
    if batch:
        rows = [(j, records[j.key]) for j in batch]
        subject, text_body, html_body = render_email(rows)
        if args.dry_run: print(subject + "\n" + text_body)
        else:
            try:
                send_email(subject, text_body, html_body)
                stamp = now_utc().isoformat(timespec="seconds")
                for j in batch: records[j.key].update(status="sent", sent_at=stamp)
            except Exception:
                log.exception("email send failed; roles stay pending")
                save_state(state); return 1
    else: print("No fresh pending roles to email.")
    if not args.dry_run: save_state(state)
    return 0


def _edit_distance(a: str, b: str) -> int:
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        nxt = [i]
        for j, cb in enumerate(b, 1): nxt.append(min(nxt[-1] + 1, row[j] + 1, row[j-1] + (ca != cb)))
        row = nxt
    return row[-1]


if __name__ == "__main__":
    sys.exit(main())
