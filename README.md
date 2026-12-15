# ApplyPilot AI

A GitHub-hosted job discovery and application workspace for Pratik Davange.

## What works in this repository

- Daily scheduled discovery from public Greenhouse and Lever job-board APIs.
- Wolters Kluwer exclusion at ingestion and again in the browser.
- Deduplication by source job ID and canonical URL.
- DevOps / Cloud / SRE / Platform role filtering, India + international listings.
- Browser dashboard with editable candidate skills, match scoring, saved jobs and application tracking.
- Separate Resume Studio page with one-time master PDF upload to a private backend.
- Offline, deterministic resume matching and PDF + DOCX generation (no OpenAI key or paid AI API).
- Persistent SQLite application history on a mounted backend disk, with status updates and authenticated downloads.
- Bearer-token protection for all private resume, document and history endpoints.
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

## Resume Studio backend deployment

The static GitHub Pages dashboard publishes only `index.html`, `resume-studio.html` and `data/jobs.json`; it does not publish the backend source or your uploaded resume. The private API and static dashboard are separate services. The master resume is **not** stored in this public repository.

1. In Render, create a new Blueprint deployment from this repository and select the `render.yaml` service.
2. Render provisions the API container and a persistent disk at `/var/data`. The blueprint uses a paid Starter service and persistent disk; it is not a free always-on deployment.
3. Set `API_TOKEN` to a long random secret (at least 32 random bytes) in the Render environment. You can generate one locally with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Set `OPENAI_API_KEY` to your own OpenAI API key there. Never commit either secret. OpenAI API usage is billed separately from a ChatGPT subscription.
4. Keep `OPENAI_MODEL` as `gpt-4o-mini` or change it to a model available to your API account. Confirm billing and model access.
5. Once the service is live, open `resume-studio.html` from the GitHub Pages site, paste the API URL and `API_TOKEN`, and save them in your browser.
6. Upload the master PDF once. Then enter a vacancy's company, title, URL and full job description to generate the tailored PDF/DOCX. The generated files and application history persist on the backend disk.

The backend exposes `/health` for a basic public health check. All resume upload/status, tailoring, application history and generated-document endpoints require the bearer token. The browser stores the token in local storage, so only use a trusted personal device. Rotate the token if the browser is shared or compromised.

Resume tailoring runs locally in the backend using deterministic keyword matching and source-text selection. It does not call an external AI provider. Because it is deliberately non-generative, wording improvements are limited and the output must be checked for formatting and relevance. Review every generated resume before use. Fit scores are heuristic AI estimates, not a hiring prediction. The API currently records documents prepared by this tool; it does not prove an application was submitted.

## Current limitations / next engineering stage

- The current tailoring engine is deterministic rather than generative; a human should check its output.
- No email notifications or multi-user account system yet.
- No ATS form submission integration is enabled; all applications must be reviewed and submitted through the employer's permitted process.
- GitHub Actions requires the repository workflow permission to commit refreshed job data.
- For cloud persistence, offline resume generation and secure account integrations, add a backend (e.g. Render/Fly.io + managed PostgreSQL) and store secrets in platform secret storage.

## License

Private/personal project unless you choose otherwise.
