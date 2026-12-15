#!/usr/bin/env python3
"""Fetch public Greenhouse/Lever jobs, filter, deduplicate and write data/jobs.json."""
from __future__ import annotations
import json, os, re, sys, time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

ROOT = Path(__file__).resolve().parents[1]
SOURCES = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
OUT = ROOT / "data" / "jobs.json"
EXCLUDED_COMPANY_TERMS = [
    "wolters kluwer", "wolterskluwer", "wk global",
]
EXCLUDED_DOMAINS = ["wolterskluwer.com"]
ROLE_TERMS = [
    "devops", "site reliability", " sre ", "platform engineer", "cloud engineer",
    "cloud infrastructure", "infrastructure engineer", "build engineer",
    "release engineer", "production engineer", "systems engineer",
    "kubernetes", "terraform", " sre", " sre ",
]
SKILL_TERMS = [
    "aws", "azure", "gcp", "terraform", "kubernetes", "docker", "jenkins",
    "github actions", "ansible", "linux", "python", "prometheus", "grafana",
    "helm", "ci/cd", "cloud", "observability", "sre", "platform",
]

def get_json(url: str):
    req = Request(url, headers={"User-Agent": "ApplyPilotAI/0.1 (personal job discovery)", "Accept": "application/json"})
    with urlopen(req, timeout=25) as response:
        return json.loads(response.read().decode("utf-8"))

def clean_text(value):
    if isinstance(value, str):
        return re.sub(r"<[^>]+>", " ", value)
    return ""

def excluded(company: str, url: str) -> bool:
    c, u = company.lower(), url.lower()
    return any(term in c for term in EXCLUDED_COMPANY_TERMS) or any(domain in u for domain in EXCLUDED_DOMAINS)

def normalize(company, title, location, description, url, source, source_id, workplace=""):
    description = clean_text(description)
    text = f" {title.lower()} {description.lower()} "
    if not any(term in text for term in ROLE_TERMS):
        return None
    if excluded(company, url):
        return None
    return {
        "id": f"{source}:{source_id}",
        "company": company,
        "title": title,
        "location": location or "Not specified",
        "workplace": workplace or "",
        "description": re.sub(r"\\s+", " ", description).strip()[:16000],
        "url": url,
        "source": source,
        "published_at": "",
        "discovered_at": datetime.now(timezone.utc).isoformat(),
        "skills": [s for s in SKILL_TERMS if s in text],
    }

def greenhouse():
    found = []
    for item in SOURCES.get("greenhouse", []):
        company, board = item["company"], item["board"]
        try:
            payload = get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true")
            for job in payload.get("jobs", []):
                loc = (job.get("location") or {}).get("name", "")
                offices = job.get("offices") or []
                desc = job.get("content", "")
                row = normalize(company, job.get("title", ""), loc, desc, job.get("absolute_url", ""),
                                "Greenhouse", job.get("id"), workplace="")
                if row:
                    row["offices"] = [o.get("name", "") for o in offices]
                    found.append(row)
            print(f"[Greenhouse] {company}: fetched")
        except Exception as exc:
            print(f"[Greenhouse] {company}: skipped ({exc})")
    return found

def lever():
    found = []
    for item in SOURCES.get("lever", []):
        company, site = item["company"], item["site"]
        try:
            payload = get_json(f"https://api.lever.co/v0/postings/{site}?mode=json")
            for job in payload:
                categories = job.get("categories") or {}
                location = categories.get("location", "")
                workplace = job.get("workplaceType", "")
                desc = " ".join([job.get("descriptionPlain", ""), job.get("additionalPlain", "")])
                row = normalize(company, job.get("text", ""), location, desc, job.get("hostedUrl", ""),
                                "Lever", job.get("id"), workplace=workplace)
                if row:
                    row["published_at"] = datetime.fromtimestamp(job["createdAt"] / 1000, timezone.utc).isoformat() if job.get("createdAt") else ""
                    found.append(row)
            print(f"[Lever] {company}: fetched")
        except Exception as exc:
            print(f"[Lever] {company}: skipped ({exc})")
    return found

def main():
    jobs = greenhouse() + lever()
    unique, seen = [], set()
    for job in jobs:
        key = (job["company"].lower(), job["title"].lower(), job["url"].split("?")[0].lower())
        if key in seen or excluded(job["company"], job["url"]):
            continue
        seen.add(key)
        unique.append(job)
    unique.sort(key=lambda j: j.get("published_at") or j.get("discovered_at"), reverse=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(unique),
        "sources_checked": len(SOURCES.get("greenhouse", [])) + len(SOURCES.get("lever", [])),
        "jobs": unique,
    }, indent=2), encoding="utf-8")
    print(f"Wrote {len(unique)} eligible jobs to {OUT}")
    # A successful run can legitimately find zero matching vacancies.
    return 0

if __name__ == "__main__":
    sys.exit(main())
