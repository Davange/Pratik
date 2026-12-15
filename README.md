# ApplyPilot AI

A GitHub-hosted job discovery and application workspace for Pratik Davange.

## What works in this repository

- Daily scheduled discovery from public Greenhouse and Lever job-board APIs.
- Wolters Kluwer exclusion at ingestion and again in the browser.
- Deduplication by source job ID and canonical URL.
- DevOps / Cloud / SRE / Platform role filtering, India + international listings.
- Browser dashboard with editable candidate skills, match scoring, saved jobs and application tracking.
- Job-specific resume-tailoring brief generated from each job description.
- GitHub Pages deployment.

## Important boundaries

This first deployable version **does not submit applications automatically**. It discovers jobs and prepares application material. External job portals may require account login, CAPTCHA, verification, legal declarations, work-authorization answers or explicit consent. Do not automate around those controls. A future submission connector must be built per platform, permitted by its terms, and gated on truthful pre-approved answers.

The app does not fabricate experience, skills, dates, certifications, work authorization or visa status. It excludes Wolters Kluwer by name and known domain. No list can guarantee detection of every subsidiary or rebranded entity; extend `EXCLUDED_COMPANY_TERMS` and `EXCLUDED_DOMAINS` in `scripts/discover.py` if you know more aliases.

## Deploy

1. Push this repository to GitHub (already hosted at `Davange/Pratik`).
2. In GitHub: **Settings → Pages → Build and deployment → Source: GitHub Actions**.
3. Ensure Actions are enabled. The workflow deploys the static dashboard.
4. The daily discovery workflow runs at 07:00 UTC (12:30 PM India time) and can also be started manually from **Actions → Daily job discovery → Run workflow**.
5. After the first run, the dashboard reads `data/jobs.json`.

## Configure job sources

Edit `sources.json`. Each entry is a public Greenhouse board token or Lever site slug. These are public career-board feeds, not credentials. Invalid/unavailable boards are skipped and logged.

Only add employers you genuinely want to target. The initial list is a starter set of technology employers and should be expanded over time. Job availability and hiring-country eligibility are determined by each employer.

## Candidate profile and privacy

The candidate profile is stored in this browser's local storage. It is not uploaded by this static site. Avoid using a shared/public computer. Do not put API keys, passwords, passport data or other sensitive information into this repository.

The starting profile uses broad role/skill preferences only. Verify every resume fact before using it. The candidate's current employer can remain in the factual work history but is excluded from target companies.

## Current limitations / next engineering stage

- No persistent cross-device database or email notifications yet.
- No LLM API is configured; the dashboard creates a factual tailoring brief, not a rewritten resume file.
- No ATS form submission integration is enabled.
- GitHub Actions requires the repository workflow permission to commit refreshed job data.
- For cloud persistence, AI resume generation and secure account integrations, add a backend (e.g. Render/Fly.io + managed PostgreSQL) and store secrets in platform secret storage.

## License

Private/personal project unless you choose otherwise.
