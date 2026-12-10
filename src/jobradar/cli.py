from __future__ import annotations

import os
import webbrowser
from enum import Enum
from pathlib import Path
from typing import List, Optional

import pyperclip
import requests
import typer
import yaml
from rich.console import Console, Group
from rich.panel import Panel
from rich.text import Text

from jobradar.applications import build_referral_message
from jobradar.filters import DEFAULT_CITIES, filter_job
from jobradar.models import Job, job_from_row
from jobradar.providers.ashby import AshbyProvider
from jobradar.providers.base import ProviderError
from jobradar.providers.existing_ats import ExistingATSProvider
from jobradar.providers.google_jobs import GoogleJobsProvider
from jobradar.scoring import GeminiFitScorer, ScoringError
from jobradar.storage import DATABASE_PATH, LEGACY_STATE_PATH, PROJECT_ROOT, JobStore

app = typer.Typer(
    no_args_is_help=True,
    help="Search, score, and track job listings with local SQLite storage.",
)
console = Console()
RESUME_PATH = Path(
    os.environ.get("JOBRADAR_RESUME", str(PROJECT_ROOT / "data" / "resume.md"))
)


class Status(str, Enum):
    NEW = "NEW"
    SHORTLISTED = "SHORTLISTED"
    APPLIED = "APPLIED"
    INTERVIEW = "INTERVIEW"
    REJECTED = "REJECTED"


def get_store() -> JobStore:
    store = JobStore(DATABASE_PATH)
    try:
        migrated = store.import_legacy_state(LEGACY_STATE_PATH)
    except (OSError, ValueError) as exc:
        console.print(f"[red]Could not import legacy state: {exc}[/red]")
        raise typer.Exit(code=1) from exc
    if migrated:
        console.print(f"Imported {migrated} existing job records from state.json.")
    return store


def load_config() -> dict:
    path = PROJECT_ROOT / "config.yaml"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except OSError as exc:
        console.print(f"[red]Cannot read {path}: {exc}[/red]")
        raise typer.Exit(code=1) from exc
    if not isinstance(data, dict):
        console.print("[red]config.yaml must contain a YAML object.[/red]")
        raise typer.Exit(code=1)
    return data


def load_resume() -> str:
    try:
        resume = RESUME_PATH.read_text(encoding="utf-8").strip()
    except OSError as exc:
        console.print(
            f"[red]Resume file is unavailable at {RESUME_PATH}. "
            "Create data/resume.md or set JOBRADAR_RESUME.[/red]"
        )
        raise typer.Exit(code=1) from exc
    if not resume:
        console.print(f"[red]Resume file is empty: {RESUME_PATH}[/red]")
        raise typer.Exit(code=1)
    return resume


def fetch_selected(
    source: str, query: str, cities: tuple[str, ...], config: dict
) -> list[Job]:
    known_sources = {
        "all",
        "ashby",
        "greenhouse",
        "lever",
        "simplify",
        "google_jobs",
    }
    if source not in known_sources:
        console.print(
            "[red]--source must be all, ashby, greenhouse, lever, simplify, "
            "or google_jobs.[/red]"
        )
        raise typer.Exit(code=2)

    fetched: list[Job] = []
    errors: list[str] = []
    selected = (
        ("ashby", "greenhouse", "lever", "simplify", "google_jobs")
        if source == "all"
        else (source,)
    )
    configured_sources = config.get("sources") or {}
    for provider_name in selected:
        if provider_name in {"greenhouse", "lever", "simplify"}:
            targets = configured_sources.get(provider_name) or []
            if not targets:
                errors.append(f"no {provider_name} targets are configured")
                continue
            try:
                provider = ExistingATSProvider(
                    provider_name, [str(target) for target in targets]
                )
                fetched.extend(provider.fetch(query, cities))
                errors.extend(
                    f"{provider_name}:{failure}" for failure in provider.failures
                )
            except (ProviderError, requests.RequestException, ValueError) as exc:
                errors.append(f"{provider_name}: {exc}")
        elif provider_name == "ashby":
            targets = configured_sources.get("ashby") or []
            if not targets:
                errors.append("no Ashby boards are configured")
                continue
            try:
                provider = AshbyProvider([str(target) for target in targets])
                fetched.extend(provider.fetch(query, cities))
                errors.extend(
                    f"ashby:{failure}" for failure in provider.failures
                )
            except (ProviderError, requests.RequestException, ValueError) as exc:
                errors.append(f"ashby: {exc}")
        else:
            try:
                provider = GoogleJobsProvider()
            except ProviderError as exc:
                if source == "google_jobs":
                    errors.append(str(exc))
                else:
                    console.print(f"[yellow]Google Jobs skipped: {exc}[/yellow]")
            else:
                try:
                    fetched.extend(provider.fetch(query, cities))
                    errors.extend(
                        f"google_jobs:{failure}" for failure in provider.failures
                    )
                except (requests.RequestException, ProviderError, ValueError) as exc:
                    errors.append(f"google_jobs: {exc}")

    if errors:
        for error in errors:
            console.print(f"[yellow]Provider warning: {error}[/yellow]")
        if not fetched:
            raise typer.Exit(code=1)
    return fetched


def score_job_list(store: JobStore, jobs: list[Job]) -> int:
    resume = load_resume()
    try:
        scorer = GeminiFitScorer()
        for job in jobs:
            score, missing_skills, reason = scorer.score(job, resume)
            store.set_score(job.id, score, missing_skills, reason)
            console.print(
                f"[{score}/10] {job.short_id} {job.title} - {job.company}; "
                f"missing: {', '.join(missing_skills) or 'none identified'}"
            )
    except (ScoringError, requests.RequestException, KeyError) as exc:
        console.print(f"[red]Scoring failed: {exc}[/red]")
        raise typer.Exit(code=1) from exc
    return len(jobs)


def render_jobs(rows: list[dict]) -> None:
    console.print(f"Job listings ({len(rows)})")
    for row in rows:
        location = str(row["location"] or "Unknown")
        if row["work_mode"]:
            location = f"{location} ({row['work_mode']})"
        ctc = f"{row['ctc_lpa']} LPA" if row["ctc_lpa"] is not None else "Not disclosed"
        fit = f"{row['score']}/10" if row["score"] is not None else "Not scored"
        heading = Text(
            f"{row['title']} - {row['company']}",
            style="bold",
        )
        heading.append(f"  job_{str(row['dedupe_key'])[:8]}", style="dim")
        details = Text(
            f"{location} | CTC: {ctc} | Source: {row.get('sources') or row['source']} "
            f"| Status: {row['status']} | Fit: {fit}"
        )
        console.print(
            Panel(Group(heading, details), padding=(0, 1), expand=False)
        )


@app.command()
def search(
    query: str = typer.Argument("software engineer internship", help="Role keywords."),
    city: Optional[List[str]] = typer.Option(
        None,
        "--city",
        help="Indian city or Remote-India; repeat the flag to search multiple locations.",
    ),
    min_ctc: Optional[float] = typer.Option(
        None, "--min-ctc", min=0, help="Minimum disclosed annual CTC in LPA."
    ),
    notice: Optional[str] = typer.Option(
        None,
        "--notice",
        help="Your notice period (for example immediate or 30 days).",
    ),
    source: str = typer.Option(
        "all",
        "--source",
        help="Provider: all, ashby, greenhouse, lever, simplify, or google_jobs.",
    ),
    score: bool = typer.Option(
        False, "--score", help="Score filtered results with Gemini after fetching."
    ),
) -> None:
    """Fetch jobs, store all provider results, and display matching listings."""
    cities = tuple(city or DEFAULT_CITIES)
    config = load_config()
    store = get_store()
    fetched = fetch_selected(source, query, cities, config)
    upserted = store.upsert_jobs(fetched)
    inserted = sum(1 for _, was_inserted in upserted if was_inserted)
    filtered_ids: list[str] = []
    for job, (job_id, _) in zip(fetched, upserted):
        if filter_job(job, cities, min_ctc, notice, query):
            filtered_ids.append(job_id)
    matched = [
        row
        for job_id in dict.fromkeys(filtered_ids)
        if (row := store.get_job(job_id)) is not None
    ]
    console.print(
        f"Fetched {len(fetched)} listing(s); {inserted} new, "
        f"{len(matched)} matched the filters. Database: {DATABASE_PATH}"
    )
    if score and matched:
        jobs_to_score = [
            job_from_row(row) for row in matched if row.get("score") is None
        ]
        if jobs_to_score:
            score_job_list(store, jobs_to_score)
            matched = [store.get_job(row["id"]) or row for row in matched]
    render_jobs(matched)


@app.command("list")
def list_command(
    status: Optional[Status] = typer.Option(None, "--status"),
    source: Optional[str] = typer.Option(None, "--source"),
    limit: int = typer.Option(100, "--limit", min=1, max=1000),
) -> None:
    """List locally stored jobs without making network requests."""
    store = get_store()
    rows = store.list_jobs(status.value if status else None, source, limit)
    render_jobs(rows)


@app.command()
def score(
    job_id: Optional[str] = typer.Argument(None, help="Job ID; omit to score unscored jobs."),
    limit: int = typer.Option(20, "--limit", min=1, max=100),
) -> None:
    """Score jobs against the local data/resume.md using Gemini."""
    store = get_store()
    if job_id:
        try:
            row = store.get_job(job_id)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=2) from exc
        if row is None:
            console.print(f"[red]Unknown job ID: {job_id}[/red]")
            raise typer.Exit(code=2)
        job_id = str(row["id"])
    jobs = store.scored_jobs(job_id=job_id, limit=limit)
    if not jobs:
        console.print("No unscored jobs found.")
        return
    score_job_list(store, jobs)


@app.command()
def apply(job_id: str) -> None:
    """Open a job and copy a draft referral message; never submits an application."""
    store = get_store()
    try:
        row = store.get_job(job_id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from exc
    if row is None:
        console.print(f"[red]Unknown job ID: {job_id}[/red]")
        raise typer.Exit(code=2)
    job = job_from_row(row)
    message = build_referral_message(job, load_resume())
    try:
        pyperclip.copy(message)
        console.print("[green]Draft copied to clipboard.[/green]")
    except pyperclip.PyperclipException as exc:
        console.print(f"[yellow]Clipboard copy failed: {exc}[/yellow]")
        console.print(f"Draft message: {message}")
    if job.url and not webbrowser.open(job.url):
        console.print(f"[yellow]Could not open browser. Job URL: {job.url}[/yellow]")
    elif not job.url:
        console.print("[yellow]No application URL is stored for this job.[/yellow]")
    console.print(f"Draft message: {message}")
    if typer.confirm("Did you submit the application and want to mark it APPLIED?", default=False):
        store.set_status(job_id, "APPLIED", "Confirmed by user in apply command")
        console.print("[green]Marked APPLIED.[/green]")
    else:
        console.print("Status unchanged.")


@app.command()
def track(
    job_id: str,
    status: Status = typer.Option(..., "--status", help="New application status."),
    note: Optional[str] = typer.Option(None, "--note", help="Optional tracking note."),
) -> None:
    """Change a job's application status and record the status event."""
    store = get_store()
    try:
        store.set_status(job_id, status.value, note)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from exc
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from exc
    console.print(f"Updated {job_id} to {status.value}.")


def main() -> None:
    app()
