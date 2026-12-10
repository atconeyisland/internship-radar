CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    dedupe_key TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    work_mode TEXT,
    ctc_lpa REAL,
    notice_period TEXT,
    source TEXT NOT NULL,
    source_job_id TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    posted_at TEXT,
    status TEXT NOT NULL DEFAULT 'NEW'
        CHECK (status IN ('NEW', 'SHORTLISTED', 'APPLIED', 'INTERVIEW', 'REJECTED')),
    score INTEGER CHECK (score IS NULL OR score BETWEEN 1 AND 10),
    missing_skills TEXT NOT NULL DEFAULT '[]',
    score_reason TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    notified_at TEXT,
    legacy_status TEXT,
    legacy_score INTEGER,
    legacy_reason TEXT
);

CREATE TABLE IF NOT EXISTS job_sources (
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    source_job_id TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (source, source_job_id)
);

CREATE TABLE IF NOT EXISTS application_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    status TEXT NOT NULL
        CHECK (status IN ('NEW', 'SHORTLISTED', 'APPLIED', 'INTERVIEW', 'REJECTED')),
    changed_at TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
