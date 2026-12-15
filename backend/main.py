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
from openai import OpenAI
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
            docx_path TEXT, pdf_path TEXT, fit_score INTEGER,
            UNIQUE(company,title,job_url))""")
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
    return {"status": "ok", "resume_uploaded": get_resume() is not None}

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

def call_ai(source: str, job: TailorRequest) -> dict[str, Any]:
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        raise HTTPException(503, "AI tailoring is not configured. Add OPENAI_API_KEY to the backend environment.")
    client = OpenAI(api_key=key)
    prompt = f"""Create a truthful, ATS-readable tailored resume for this candidate.
Use ONLY facts supported by the source resume. Never invent employers, dates, degrees,
certifications, tools, metrics, achievements, responsibilities or project outcomes.
You may reorder, select and rephrase supported facts to align with the vacancy.
If a requirement is not supported, omit it; do not claim it. Preserve exact employment
dates and certification completion wording. Keep employer history intact. Do not hide
or alter the candidate's actual employer. Return JSON only with keys:
headline (string), summary (string), skills (array of strings), experience
(array of objects with role, employer, location_dates, bullets array), projects
(array of objects with name, stack, bullets array), certifications (array of strings),
education (string), fit_score (integer 0-100), matched_requirements (array of strings),
gaps (array of strings). Keep resume concise (max 2 pages worth of content).
Candidate source resume:
{source}

Target vacancy:
Company: {job.company}
Role: {job.title}
Location: {job.location}
Job URL: {job.job_url}
Job description:
{job.job_description}
"""
    try:
        response = client.chat.completions.create(
            model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            response_format={"type": "json_object"},
            temperature=0.1,
            messages=[
                {"role": "system", "content": "You are a careful resume editor. Truthfulness and source fidelity override keyword matching."},
                {"role": "user", "content": prompt},
            ],
        )
        data = json.loads(response.choices[0].message.content or "{}")
    except Exception as exc:
        raise HTTPException(502, f"Resume tailoring failed: {type(exc).__name__}") from exc
    required = {"headline", "summary", "skills", "experience", "projects", "certifications", "education", "fit_score", "matched_requirements", "gaps"}
    if not required.issubset(data):
        raise HTTPException(502, "The AI response was incomplete. Please retry.")
    data["fit_score"] = max(0, min(100, int(data["fit_score"])))
    return data

def clean(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()

def make_docx(data: dict, path: Path):
    doc = Document()
    section = doc.sections[0]
    section.top_margin = Inches(.55); section.bottom_margin = Inches(.55)
    section.left_margin = Inches(.68); section.right_margin = Inches(.68)
    normal = doc.styles["Normal"]; normal.font.name = "Aptos"; normal.font.size = Pt(9)
    p = doc.add_paragraph(); p.alignment = 1
    r = p.add_run("PRATIK GOPAL DAVANGE"); r.bold = True; r.font.size = Pt(16)
    p = doc.add_paragraph(); p.alignment = 1
    p.add_run(clean(data.get("headline"))).bold = True
    p = doc.add_paragraph(); p.alignment = 1
    p.add_run("Pune, Maharashtra, India | +91-7558316408 | pratikdavange2002@gmail.com")
    p = doc.add_paragraph(); p.alignment = 1
    p.add_run("LinkedIn: linkedin.com/in/pratik-davange-57667a22a/ | GitHub: github.com/Davange/Davange-runbook-verifier")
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

def make_pdf(data: dict, path: Path):
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="Name", parent=styles["Title"], fontName="Helvetica-Bold", fontSize=15, leading=17, alignment=TA_CENTER, spaceAfter=2))
    styles.add(ParagraphStyle(name="Sub", parent=styles["Normal"], fontSize=8, leading=10, alignment=TA_CENTER, spaceAfter=3))
    styles.add(ParagraphStyle(name="SectionX", parent=styles["Heading2"], fontSize=9, leading=11, textColor=colors.HexColor("#18324a"), spaceBefore=6, spaceAfter=2))
    styles.add(ParagraphStyle(name="BodyX", parent=styles["BodyText"], fontSize=8, leading=10, spaceAfter=2))
    story = [Paragraph("PRATIK GOPAL DAVANGE", styles["Name"]), Paragraph(clean(data.get("headline")), styles["Sub"]),
      Paragraph("Pune, Maharashtra, India | +91-7558316408 | pratikdavange2002@gmail.com", styles["Sub"]),
      Paragraph("LinkedIn: linkedin.com/in/pratik-davange-57667a22a/ | GitHub: github.com/Davange/Davange-runbook-verifier", styles["Sub"])]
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
    make_docx(data, docx_path); make_pdf(data, pdf_path)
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
