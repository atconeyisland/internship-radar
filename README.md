# India JobRadar

The existing `radar.py` internship email workflow remains available. The new
`jobradar` CLI reuses the configured Greenhouse, Lever, Ashby, and Simplify
fetchers, adds optional SerpApi Google Jobs search, and provides local SQLite
storage, fit scoring, and application tracking.

## Setup

From this directory, install the project into the active virtual environment:

```powershell
& ".\.venv\Scripts\python.exe" -m pip install -e .
```

Create `data\resume.md` locally for scoring and application-message tailoring.
That file and the SQLite database are gitignored. Optional credentials are
environment variables:

```powershell
$env:SERPAPI_API_KEY = "..."
$env:GEMINI_API_KEY = "..."
```

Google Jobs uses SerpApi and is optional; its availability and quota depend on
the account. Selecting `--source google_jobs` requires a SerpApi key. With
`--source all`, the configured ATS and Simplify feeds are still fetched if the
key is not configured.
Fit scoring sends the resume and job description to Gemini.

## Commands

```powershell
& ".\.venv\Scripts\python.exe" -m jobradar search "software engineer internship" --source all
& ".\.venv\Scripts\python.exe" -m jobradar search "machine learning intern" --city Bengaluru --city Remote-India --min-ctc 8 --notice "30 days"
& ".\.venv\Scripts\python.exe" -m jobradar list --status SHORTLISTED
& ".\.venv\Scripts\python.exe" -m jobradar score
& ".\.venv\Scripts\python.exe" -m jobradar score "job_a1b2c3d4"
& ".\.venv\Scripts\python.exe" -m jobradar apply "job_a1b2c3d4"
& ".\.venv\Scripts\python.exe" -m jobradar track "job_a1b2c3d4" --status INTERVIEW --note "Technical screen"
```

Search defaults to Bengaluru, Hyderabad, Pune, NCR, Mumbai, and Remote-India.
Unknown salary data is retained rather than treated as zero. `apply` only opens
the listing and copies a draft message; it never submits a form. The job is
marked `APPLIED` only after you confirm that you submitted it.

The first CLI command imports existing `state.json` records once. Legacy
email-delivery status is retained separately and is never interpreted as an
application status. The legacy `python radar.py` workflow remains independent.

## Six-hour email automation

The GitHub Actions workflow in `.github/workflows/radar.yml` runs `radar.py`
every six hours and emails newly discovered jobs that pass the existing scoring
threshold. It checks the configured Greenhouse, Lever, Ashby, and Simplify
sources, plus one India-wide Google Jobs query per run. Add repository secrets
`SMTP_USER`, `SMTP_PASSWORD`, and `MAIL_TO` for email, `SERPAPI_API_KEY` for
Google Jobs, and optionally `GEMINI_API_KEY` for Gemini scoring. Without
`SERPAPI_API_KEY`, Google Jobs is explicitly skipped and the other sources
continue. Google Jobs results are kept only when an application option points
to the company site, LinkedIn, or Indeed. The SerpApi query runs at most four
times per day on the scheduled workflow; usage is subject to your account's
quota. Add these under the
repository's **Settings → Secrets and variables → Actions**. You can trigger a
run from the repository's **Actions** tab with **Run workflow**.
Manual runs also make one Google Jobs request each, in addition to the scheduled
requests. Email results are ordered by `tiers.A`, then `tiers.B`, then
`tiers.C`, and finally unlisted companies. Within each company tier, preferred
India locations come first, then fit score. Edit `tiers.A` and
`filters.preferred_locations` in `config.yaml` to change those preferences. Email
subjects summarize the companies and number of roles in that digest.
Google Jobs rotates through four focused role/company query groups, one per
six-hour slot, to keep the scheduled search targeted without increasing the
four-request daily schedule.
Listings must name India or a recognized Indian city; generic worldwide remote,
non-India, and unknown-location postings are excluded. Remote listings are kept
only when their location explicitly identifies India.
