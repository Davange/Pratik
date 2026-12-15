import json
import os
import re
import secrets
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from pypdf import PdfReader
from docx import Document
from docx.shared import Inches, Pt
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, ListFlowable, ListItem

DATA_DIR = Path(os.getenv("DATA_DIR", "./data_private")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR = DATA_DIR / "uploads"
OUTPUT_DIR = DATA_DIR / "generated"
UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "applications.sqlite3"
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
ALLOWED_TYPES = {"application/pdf"}

bearer = HTTPBearer(auto_error=False)

async def require_token(credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    expected = os.getenv("API_TOKEN", "")
    if not expected or credentials is None or not secrets.compare_digest(credentials.credentials, expected):
        raise HTTPException(status_code=401, detail="Unauthorized. Configure and provide your private API token.")

app = FastAPI(title="Pratik Job Assistant API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:8000").split(","),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH"],
    allow_headers=["Content-Type", "Authorization"],
)

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS master_resume (
            id INTEGER PRIMARY KEY CHECK(id=1), filename TEXT NOT NULL,
            stored_path TEXT NOT NULL, extracted_text TEXT NOT NULL,
            uploaded_at TEXT NOT NULL)""")
        con.execute("""CREATE TABLE IF NOT EXISTS applications (
            id TEXT PRIMARY KEY, company TEXT NOT NULL, title TEXT NOT NULL,
            location TEXT, job_url TEXT, job_description TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'prepared', notes TEXT DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            docx_path TEXT, pdf_path TEXT, fit_score INTEGER
            )""")
init_db()

class TailorRequest(BaseModel):
    company: str = Field(min_length=1, max_length=160)
    title: str = Field(min_length=1, max_length=200)
    location: str = Field(default="", max_length=160)
    job_url: str = Field(default="", max_length=1000)
    job_description: str = Field(min_length=100, max_length=30000)

class StatusRequest(BaseModel):
    status: str
    notes: str = ""

ALLOWED_STATUSES = {"prepared", "to_review", "applied", "assessment", "interview", "offer", "rejected", "withdrawn"}

@app.get("/health")
def health():
    return {"status": "ok"}

def get_resume():
    with db() as con:
        row = con.execute("SELECT * FROM master_resume WHERE id=1").fetchone()
    return dict(row) if row else None

@app.post("/api/resume")
async def upload_resume(file: UploadFile = File(...), _auth=Depends(require_token)):
    if file.content_type not in ALLOWED_TYPES or not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(415, "Upload the master resume as a PDF.")
    payload = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(payload) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Resume must be 8 MB or smaller.")
    target = UPLOAD_DIR / "master_resume.pdf"
    target.write_bytes(payload)
    try:
        reader = PdfReader(str(target))
        text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(400, "Could not read this PDF. Please upload a text-based PDF.") from exc
    if len(text) < 300:
        target.unlink(missing_ok=True)
        raise HTTPException(400, "The PDF has too little extractable text. Please upload a text-based PDF.")
    now = datetime.now(timezone.utc).isoformat()
    with db() as con:
        con.execute("""INSERT INTO master_resume(id,filename,stored_path,extracted_text,uploaded_at)
        VALUES(1,?,?,?,?) ON CONFLICT(id) DO UPDATE SET filename=excluded.filename,
        stored_path=excluded.stored_path, extracted_text=excluded.extracted_text, uploaded_at=excluded.uploaded_at""",
        (file.filename, str(target), text, now))
    return {"ok": True, "filename": file.filename, "characters_extracted": len(text), "uploaded_at": now}

@app.get("/api/resume")
def resume_status(_auth=Depends(require_token)):
    item = get_resume()
    if not item:
        return {"uploaded": False}
    return {"uploaded": True, "filename": item["filename"], "uploaded_at": item["uploaded_at"]}

def section_text(source: str, headings: set[str]) -> str:
    lines = source.splitlines()
    active = False
    collected = []
    known = {"summary", "professional summary", "profile", "skills", "technical skills",
             "core skills", "professional experience", "experience", "work experience",
             "projects", "personal projects", "certifications", "education"}
    for raw in lines:
        line = raw.strip()
        normalized = re.sub(r"[^a-z ]", "", line.lower()).strip()
        is_heading = normalized in known or (len(line) < 45 and line.isupper() and len(line.split()) <= 5)
        if is_heading:
            active = normalized in headings
            continue
        if active and line:
            collected.append(line)
    return "\n".join(collected).strip()


def ranked_lines(text: str, job_terms: set[str], limit: int = 8) -> list[str]:
    lines = [clean(x).lstrip("•-*▪ ").strip() for x in text.splitlines()]
    lines = [x for x in lines if len(x) >= 18]
    scored = []
    for index, line in enumerate(lines):
        words = set(re.findall(r"[a-zA-Z0-9+#.]+", line.lower()))
        score = len(words & job_terms)
        scored.append((score, -index, line))
    selected = sorted(scored, reverse=True)[:limit]
    return [line for _, _, line in sorted(selected, key=lambda item: -item[1])]


def call_ai(source: str, job: TailorRequest) -> dict[str, Any]:
    """Offline, deterministic tailoring. It only selects/reorders text already in the resume."""
    terms = set(re.findall(r"[a-zA-Z0-9+#.]{2,}", job.job_description.lower()))
    terms.update(re.findall(r"[a-zA-Z0-9+#.]{2,}", job.title.lower()))
    aliases = {
        "aws": ["aws", "amazon web services"], "azure": ["azure", "microsoft azure"],
        "terraform": ["terraform"], "jenkins": ["jenkins"], "kubernetes": ["kubernetes", "k8s"],
        "docker": ["docker"], "ansible": ["ansible"], "helm": ["helm"],
        "linux": ["linux", "rhel"], "python": ["python"], "bash": ["bash", "shell scripting"],
        "github actions": ["github actions"], "azure devops": ["azure devops", "ado"],
        "prometheus": ["prometheus"], "grafana": ["grafana"], "splunk": ["splunk"],
        "cyberark": ["cyberark"], "git": ["git", "github", "gitlab"],
        "ci/cd": ["ci/cd", "continuous integration", "continuous delivery"],
        "openshift": ["openshift"], " eks": ["eks"], "aks": ["aks"],
        "appdynamics": ["appdynamics"], "elasticsearch": ["elasticsearch", "elk"],
        "sonarqube": ["sonarqube"], "trivy": ["trivy"], "snyk": ["snyk"],
        "sql": ["sql"], "networking": ["networking", "vpc", "route 53"]
    }
    lower = source.lower()
    skills = []
    for label, variants in aliases.items():
        if any(v in lower for v in variants):
            skills.append(label.strip())
    matched = [s for s in skills if s.lower() in terms or any(v in job.job_description.lower() for v in aliases[s.strip()])]
    # Preserve the source's own section structure; no skill or achievement is invented.
    skill_section = section_text(source, {"skills", "technical skills", "core skills"})
    if skill_section:
        skills = [clean(x).lstrip("•-*▪ ") for x in skill_section.splitlines() if clean(x)]
    experience_text = section_text(source, {"professional experience", "experience", "work experience"})
    project_text = section_text(source, {"projects", "personal projects"})
    summary_text = section_text(source, {"summary", "professional summary", "profile"})
    cert_text = section_text(source, {"certifications"})
    education_text = section_text(source, {"education"})
    exp_lines = ranked_lines(experience_text or source, terms, 12)
    project_lines = ranked_lines(project_text, terms, 6) if project_text else []
    if not summary_text:
        summary_candidates = ranked_lines(source, terms, 3)
        summary_text = " ".join(summary_candidates[:2])
    experience = []
    if exp_lines:
        experience = [{"role": "Experience details (source resume)", "employer": "",
                       "location_dates": "", "bullets": exp_lines}]
    projects = []
    if project_lines:
        projects = [{"name": "Projects (source resume)", "stack": "",
                     "bullets": project_lines}]
    certs = [clean(x).lstrip("•-*▪ ") for x in cert_text.splitlines() if clean(x)]
    education = education_text or "See education section in the master resume."
    relevant_skills = [s for s in skills if any(v in job.job_description.lower() for v in aliases.get(s.strip(), [s.lower()]))]
    if not relevant_skills:
        relevant_skills = skills[:]
    fit = round(100 * len(matched) / max(1, len(set(re.findall(r"[a-zA-Z0-9+#.]{2,}", job.job_description.lower())) & set(aliases.keys()))))
    fit = max(0, min(100, fit))
    gaps = [term for term in sorted(terms) if term in {"terraform", "kubernetes", "aws", "azure", "jenkins", "ansible", "docker"} and term not in lower]
    return {
        "headline": job.title,
        "summary": summary_text,
        "skills": relevant_skills,
        "experience": experience,
        "projects": projects,
        "certifications": certs,
        "education": education,
        "fit_score": fit,
        "matched_requirements": matched,
        "gaps": gaps
    }

def clean(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()

def make_docx(data: dict, path: Path, contacts: list[str]):
    doc = Document()
    section = doc.sections[0]
    section.top_margin = Inches(.55); section.bottom_margin = Inches(.55)
    section.left_margin = Inches(.68); section.right_margin = Inches(.68)
    normal = doc.styles["Normal"]; normal.font.name = "Aptos"; normal.font.size = Pt(9)
    p = doc.add_paragraph(); p.alignment = 1
    r = p.add_run("PRATIK GOPAL DAVANGE"); r.bold = True; r.font.size = Pt(16)
    p = doc.add_paragraph(); p.alignment = 1
    p.add_run(clean(data.get("headline"))).bold = True
    for line in contacts:
        p = doc.add_paragraph(); p.alignment = 1; p.add_run(line)
    def heading(label):
        p = doc.add_paragraph(); p.paragraph_format.space_before = Pt(5); p.paragraph_format.space_after = Pt(2)
        r = p.add_run(label.upper()); r.bold = True; r.font.size = Pt(10)
    def bullet(text):
        p = doc.add_paragraph(style="List Bullet"); p.paragraph_format.space_after = Pt(0); p.add_run(clean(text))
    heading("Professional Summary"); doc.add_paragraph(clean(data.get("summary")))
    heading("Core Technical Skills"); doc.add_paragraph(" | ".join(clean(x) for x in data.get("skills", []) if clean(x)))
    heading("Professional Experience")
    for item in data.get("experience", []):
        p = doc.add_paragraph(); p.paragraph_format.space_after = Pt(1)
        r = p.add_run(f'{clean(item.get("role"))} | {clean(item.get("employer"))}'); r.bold = True
        if clean(item.get("location_dates")): p.add_run(f' | {clean(item.get("location_dates"))}')
        for b in item.get("bullets", []): bullet(b)
    if data.get("projects"):
        heading("Selected Projects")
        for item in data["projects"]:
            p = doc.add_paragraph(); p.paragraph_format.space_after = Pt(1)
            p.add_run(clean(item.get("name"))).bold = True
            if clean(item.get("stack")): p.add_run(f' | {clean(item.get("stack"))}')
            for b in item.get("bullets", []): bullet(b)
    heading("Certifications")
    for item in data.get("certifications", []): bullet(item)
    heading("Education"); doc.add_paragraph(clean(data.get("education")))
    doc.save(path)

def make_pdf(data: dict, path: Path, contacts: list[str]):
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="Name", parent=styles["Title"], fontName="Helvetica-Bold", fontSize=15, leading=17, alignment=TA_CENTER, spaceAfter=2))
    styles.add(ParagraphStyle(name="Sub", parent=styles["Normal"], fontSize=8, leading=10, alignment=TA_CENTER, spaceAfter=3))
    styles.add(ParagraphStyle(name="SectionX", parent=styles["Heading2"], fontSize=9, leading=11, textColor=colors.HexColor("#18324a"), spaceBefore=6, spaceAfter=2))
    styles.add(ParagraphStyle(name="BodyX", parent=styles["BodyText"], fontSize=8, leading=10, spaceAfter=2))
    story = [Paragraph("PRATIK GOPAL DAVANGE", styles["Name"]), Paragraph(clean(data.get("headline")), styles["Sub"])]
    for line in contacts:
        story.append(Paragraph(clean(line).replace("&","&amp;").replace("<","&lt;").replace(">","&gt;"), styles["Sub"]))
    def para(s): return Paragraph(clean(s).replace("&","&amp;").replace("<","&lt;").replace(">","&gt;"), styles["BodyX"])
    def section(title): story.append(Paragraph(title.upper(), styles["SectionX"]))
    def bullets(items):
        if items:
            story.append(ListFlowable([ListItem(para(x)) for x in items], bulletType="bullet", leftIndent=12))
    section("Professional Summary"); story.append(para(data.get("summary","")))
    section("Core Technical Skills"); story.append(para(" | ".join(clean(x) for x in data.get("skills",[]))))
    section("Professional Experience")
    for item in data.get("experience",[]):
        story.append(para(f'<b>{clean(item.get("role"))} | {clean(item.get("employer"))}</b> | {clean(item.get("location_dates"))}'))
        bullets(item.get("bullets",[]))
    if data.get("projects"):
        section("Selected Projects")
        for item in data["projects"]:
            story.append(para(f'<b>{clean(item.get("name"))}</b> | {clean(item.get("stack"))}')); bullets(item.get("bullets",[]))
    section("Certifications"); bullets(data.get("certifications",[]))
    section("Education"); story.append(para(data.get("education","")))
    SimpleDocTemplate(str(path), pagesize=A4, rightMargin=14*mm, leftMargin=14*mm, topMargin=10*mm, bottomMargin=10*mm).build(story)

@app.post("/api/tailor")
def tailor(job: TailorRequest, _auth=Depends(require_token)):
    resume = get_resume()
    if not resume:
        raise HTTPException(400, "Upload your master resume first.")
    if "wolters kluwer" in job.company.lower() or "wolterskluwer" in job.company.lower():
        raise HTTPException(400, "Wolters Kluwer vacancies are excluded by your preference.")
    data = call_ai(resume["extracted_text"], job)
    app_id = str(uuid.uuid4())
    stem = re.sub(r"[^a-zA-Z0-9_-]+", "-", f"{job.company}-{job.title}").strip("-")[:70]
    docx_path = OUTPUT_DIR / f"{stem}-{app_id[:8]}.docx"
    pdf_path = OUTPUT_DIR / f"{stem}-{app_id[:8]}.pdf"
    contacts = [clean(line) for line in resume["extracted_text"].splitlines()[:12] if re.search(r"@|linkedin\.com|github\.com|\+?\d[\d\s().-]{8,}\d", line, re.I)][:2]
    make_docx(data, docx_path, contacts); make_pdf(data, pdf_path, contacts)
    now = datetime.now(timezone.utc).isoformat()
    with db() as con:
        con.execute("""INSERT OR IGNORE INTO applications
        (id,company,title,location,job_url,job_description,status,created_at,updated_at,docx_path,pdf_path,fit_score)
        VALUES(?,?,?,?,?,?,'prepared',?,?,?,?,?)""",
        (app_id,job.company,job.title,job.location,job.job_url,job.job_description,now,now,str(docx_path),str(pdf_path),data["fit_score"]))
    return {"id":app_id,"company":job.company,"title":job.title,"fit_score":data["fit_score"],
      "matched_requirements":data["matched_requirements"],"gaps":data["gaps"],
      "docx_url":f"/api/applications/{app_id}/docx","pdf_url":f"/api/applications/{app_id}/pdf",
      "status":"prepared","warning":"Review every claim and the final document before submitting an application."}

@app.get("/api/applications")
def list_applications(_auth=Depends(require_token)):
    with db() as con:
        rows = con.execute("""SELECT id,company,title,location,job_url,status,notes,created_at,updated_at,fit_score
        FROM applications ORDER BY created_at DESC""").fetchall()
    return [dict(r) for r in rows]

@app.patch("/api/applications/{app_id}")
def update_application(app_id: str, body: StatusRequest, _auth=Depends(require_token)):
    if body.status not in ALLOWED_STATUSES:
        raise HTTPException(400, f"Status must be one of: {', '.join(sorted(ALLOWED_STATUSES))}")
    with db() as con:
        cur = con.execute("UPDATE applications SET status=?,notes=?,updated_at=? WHERE id=?",
          (body.status,body.notes,datetime.now(timezone.utc).isoformat(),app_id))
        if not cur.rowcount: raise HTTPException(404,"Application not found.")
    return {"ok":True,"id":app_id,"status":body.status}

@app.get("/api/applications/{app_id}/{kind}")
def download_application(app_id: str, kind: str, _auth=Depends(require_token)):
    if kind not in {"pdf","docx"}: raise HTTPException(404,"Not found.")
    with db() as con:
        row = con.execute(f"SELECT {kind}_path FROM applications WHERE id=?",(app_id,)).fetchone()
    if not row or not row[f"{kind}_path"] or not Path(row[f"{kind}_path"]).exists():
        raise HTTPException(404,"Generated resume not found.")
    return FileResponse(row[f"{kind}_path"], filename=f"tailored-resume.{kind}")
