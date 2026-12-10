from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from jobradar.models import APPLICATION_STATUSES, Job, job_from_row

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATABASE_PATH = PROJECT_ROOT / "data" / "jobs.sqlite3"
MIGRATION_PATH = Path(__file__).resolve().parent / "migrations" / "001_initial.sql"
LEGACY_STATE_PATH = PROJECT_ROOT / "state.json"


class JobStore:
    def __init__(self, path: Path = DATABASE_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        sql = MIGRATION_PATH.read_text(encoding="utf-8")
        with self.connect() as connection:
            connection.executescript(sql)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def upsert_job(self, job: Job) -> tuple[str, bool]:
        with self.connect() as connection:
            return self._upsert_job(connection, job, self._now())

    def upsert_jobs(self, jobs: list[Job]) -> list[tuple[str, bool]]:
        now = self._now()
        with self.connect() as connection:
            return [self._upsert_job(connection, job, now) for job in jobs]

    @staticmethod
    def _upsert_job(
        connection: sqlite3.Connection, job: Job, now: str
    ) -> tuple[str, bool]:
        dedupe_key = job.dedupe_key
        source_job_id = job.source_job_id or job.id
        existing = connection.execute(
            "SELECT id FROM jobs WHERE dedupe_key = ?", (dedupe_key,)
        ).fetchone()
        inserted = existing is None
        job_id = job.id if inserted else str(existing["id"])
        if inserted:
            connection.execute(
                """
                INSERT INTO jobs (
                    id, dedupe_key, title, company, location, work_mode,
                    ctc_lpa, notice_period, source, source_job_id, url,
                    description, posted_at, first_seen, last_seen
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    dedupe_key,
                    job.title,
                    job.company,
                    job.location,
                    job.work_mode,
                    job.ctc_lpa,
                    job.notice_period,
                    job.source,
                    source_job_id,
                    job.url,
                    job.description,
                    job.posted_at,
                    now,
                    now,
                ),
            )
        else:
            connection.execute(
                """
                UPDATE jobs
                SET title = ?, company = ?, location = ?,
                    work_mode = COALESCE(?, work_mode),
                    ctc_lpa = COALESCE(?, ctc_lpa),
                    notice_period = COALESCE(?, notice_period),
                    url = CASE WHEN ? <> '' THEN ? ELSE url END,
                    description = CASE WHEN ? <> '' THEN ? ELSE description END,
                    posted_at = COALESCE(?, posted_at), last_seen = ?
                WHERE id = ?
                """,
                (
                    job.title,
                    job.company,
                    job.location,
                    job.work_mode,
                    job.ctc_lpa,
                    job.notice_period,
                    job.url,
                    job.url,
                    job.description,
                    job.description,
                    job.posted_at,
                    now,
                    job_id,
                ),
            )
        connection.execute(
            """
            INSERT INTO job_sources (job_id, source, source_job_id, url)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source, source_job_id)
            DO UPDATE SET job_id = excluded.job_id, url = excluded.url
            """,
            (job_id, job.source, source_job_id, job.url),
        )
        return job_id, inserted

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            resolved_id = self._resolve_job_id(connection, job_id)
            if resolved_id is None:
                return None
            row = connection.execute(
                "SELECT * FROM jobs WHERE id = ?", (resolved_id,)
            ).fetchone()
            if row is None:
                return None
            return self._row_to_dict(row)

    @staticmethod
    def _resolve_job_id(
        connection: sqlite3.Connection, job_id: str
    ) -> str | None:
        exact = connection.execute(
            "SELECT id FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if exact:
            return str(exact["id"])
        prefix = job_id.removeprefix("job_")
        matches = connection.execute(
            "SELECT id FROM jobs WHERE dedupe_key LIKE ? LIMIT 2", (prefix + "%",)
        ).fetchall()
        if len(matches) > 1:
            raise ValueError(f"job ID prefix is ambiguous: {job_id}")
        return str(matches[0]["id"]) if matches else None

    def list_jobs(
        self,
        status: str | None = None,
        source: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        query = """
            SELECT jobs.*,
                   GROUP_CONCAT(DISTINCT job_sources.source) AS sources
            FROM jobs
            LEFT JOIN job_sources ON job_sources.job_id = jobs.id
        """
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("jobs.status = ?")
            params.append(status)
        if source:
            clauses.append(
                """EXISTS (
                    SELECT 1 FROM job_sources js
                    WHERE js.job_id = jobs.id AND js.source = ?
                )"""
            )
            params.append(source)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " GROUP BY jobs.id ORDER BY jobs.last_seen DESC LIMIT ?"
        params.append(limit)
        with self.connect() as connection:
            rows = connection.execute(query, params).fetchall()
            return [self._row_to_dict(row) for row in rows]

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["missing_skills"] = tuple(json.loads(result["missing_skills"] or "[]"))
        result["sources"] = result.get("sources") or result["source"]
        return result

    def set_score(
        self,
        job_id: str,
        score: int,
        missing_skills: list[str],
        reason: str,
    ) -> None:
        with self.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE jobs SET score = ?, missing_skills = ?, score_reason = ?
                WHERE id = ?
                """,
                (score, json.dumps(missing_skills), reason, job_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"job not found: {job_id}")

    def set_status(self, job_id: str, status: str, note: str | None = None) -> None:
        if status not in APPLICATION_STATUSES:
            raise ValueError(f"unsupported application status: {status}")
        now = self._now()
        with self.connect() as connection:
            resolved_id = self._resolve_job_id(connection, job_id)
            if resolved_id is None:
                raise KeyError(f"job not found: {job_id}")
            cursor = connection.execute(
                "UPDATE jobs SET status = ? WHERE id = ?", (status, resolved_id)
            )
            if cursor.rowcount == 0:
                raise KeyError(f"job not found: {job_id}")
            connection.execute(
                """
                INSERT INTO application_events (job_id, status, changed_at, note)
                VALUES (?, ?, ?, ?)
                """,
                (resolved_id, status, now, note),
            )

    def import_legacy_state(self, path: Path = LEGACY_STATE_PATH) -> int:
        if not path.exists():
            return 0
        with self.connect() as connection:
            done = connection.execute(
                "SELECT value FROM metadata WHERE key = 'legacy_state_imported'"
            ).fetchone()
        if done:
            return 0

        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise ValueError("legacy state file must contain a JSON object")
        records = state.get("jobs", {})
        if not isinstance(records, dict):
            raise ValueError("legacy state file has an invalid jobs object")
        legacy_records = []
        for key, record in records.items():
            if not isinstance(record, dict):
                continue
            parts = str(key).split(":", 2)
            if len(parts) != 3:
                continue
            source, company, source_job_id = parts
            title = record.get("title")
            if not isinstance(title, str) or not title.strip():
                continue
            job = Job(
                id=str(key),
                title=title,
                company=str(record.get("company") or company),
                location=str(record.get("location") or ""),
                work_mode=None,
                ctc_lpa=None,
                notice_period=None,
                source=source,
                url=str(record.get("url") or ""),
                source_job_id=source_job_id,
            )
            legacy_records.append((job, record))

        results = self.upsert_jobs([job for job, _ in legacy_records])
        imported = sum(1 for _, inserted in results if inserted)
        with self.connect() as connection:
            for (_, record), (job_id, _) in zip(legacy_records, results):
                legacy_status = str(record.get("status") or "")
                notified_at = (
                    record.get("sent_at") if legacy_status == "sent" else None
                )
                connection.execute(
                    """
                    UPDATE jobs
                    SET first_seen = COALESCE(NULLIF(?, ''), first_seen),
                        last_seen = COALESCE(NULLIF(?, ''), last_seen),
                        notified_at = COALESCE(?, notified_at),
                        legacy_status = ?, legacy_score = ?, legacy_reason = ?
                    WHERE id = ?
                    """,
                    (
                        str(record.get("first_seen") or ""),
                        str(record.get("last_seen") or ""),
                        notified_at,
                        legacy_status,
                        record.get("score"),
                        record.get("reason"),
                        job_id,
                    ),
                )
        with self.connect() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)",
                ("legacy_state_imported", self._now()),
            )
        return imported

    def scored_jobs(self, job_id: str | None = None, limit: int = 20) -> list[Job]:
        query = "SELECT * FROM jobs WHERE score IS NULL"
        params: list[Any] = []
        if job_id:
            with self.connect() as connection:
                resolved_id = self._resolve_job_id(connection, job_id)
            if resolved_id is None:
                return []
            query += " AND id = ?"
            params.append(resolved_id)
        query += " ORDER BY last_seen DESC LIMIT ?"
        params.append(limit)
        with self.connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [job_from_row(dict(row)) for row in rows]

