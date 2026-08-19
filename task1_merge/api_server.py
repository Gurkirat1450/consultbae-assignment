"""
Minimal FastAPI app exposing consultbae.sqlite3 over HTTP.

Endpoints:
  GET  /people-skills         -> [{person_id, canonical_name, all_skills}, ...]
  POST /update-skill-category -> writes people.skill_category for one person

  Task 3 (mini audio collection app):
  POST /submissions   -> multipart form (name, phone, file); analyzes the
                          audio, tries to match an existing person by phone,
                          saves the file, inserts an audio_submissions row
  GET  /submissions    -> all audio submissions as JSON
  GET  /audio/{id}     -> streams the stored audio file back for playback
  GET  /                -> serves task3_audio/index.html (upload form)
  GET  /submissions.html -> serves task3_audio/submissions.html (viewer)

Audio analysis note: no ffmpeg/ffprobe is available on this machine, so
pydub is not used. Duration/sample-rate/loudness come from librosa+soundfile
(pure-Python, handles WAV/FLAC/OGG natively via libsndfile, no external
binary required). Bitrate isn't exposed by that path, so it's computed the
standard way -- (file_size_bytes * 8) / duration_sec -- which is accurate
for any format, compressed or not.

Run: uvicorn api_server:app --reload --port 8000
"""
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

import librosa
import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

DB_PATH = Path(__file__).resolve().parent / "consultbae.sqlite3"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
AUDIO_DIR = PROJECT_ROOT / "task3_audio"
UPLOADS_DIR = AUDIO_DIR / "uploads"
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

VALID_CATEGORIES = {"automation-heavy", "web-dev", "data", "backend", "unclear"}

PEOPLE_SKILLS_QUERY = """
SELECT p.id AS person_id,
       p.canonical_name,
       GROUP_CONCAT(DISTINCT LOWER(TRIM(sk.skill_val))) AS all_skills
FROM people p
LEFT JOIN source_records sr ON sr.person_id = p.id
LEFT JOIN (
  SELECT id,
         COALESCE(json_extract(raw_row_json, '$.Skills'),
                   json_extract(raw_row_json, '$.skill_tags')) AS skill_val
  FROM source_records
) sk ON sk.id = sr.id
GROUP BY p.id, p.canonical_name
ORDER BY p.id;
"""

app = FastAPI(title="ConsultBae API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def normalize_phone(val) -> str:
    """Same normalization as Task 1's matching (task1_merge/clean.py):
    strip to digits, keep the last 10 (collapses +91 / 0 / 91 prefixes)."""
    if val is None:
        return ""
    digits = re.sub(r"\D", "", str(val))
    if len(digits) < 10:
        return ""
    return digits[-10:]


class UpdateSkillCategory(BaseModel):
    person_id: int
    category: str


@app.get("/people-skills")
def people_skills():
    conn = get_conn()
    try:
        rows = conn.execute(PEOPLE_SKILLS_QUERY).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


@app.post("/update-skill-category")
def update_skill_category(body: UpdateSkillCategory):
    if body.category not in VALID_CATEGORIES:
        raise HTTPException(
            status_code=400,
            detail=f"category must be one of {sorted(VALID_CATEGORIES)}, got {body.category!r}",
        )

    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE people SET skill_category = ? WHERE id = ?",
            (body.category, body.person_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail=f"no person with id={body.person_id}")
        conn.commit()
    finally:
        conn.close()

    return {"person_id": body.person_id, "category": body.category, "updated": True}


# ---------------------------------------------------------------------
# Task 3 -- mini audio collection app
# ---------------------------------------------------------------------

@app.get("/")
def serve_index():
    return FileResponse(AUDIO_DIR / "index.html")


@app.get("/submissions.html")
def serve_submissions_page():
    return FileResponse(AUDIO_DIR / "submissions.html")


@app.post("/submissions")
async def create_submission(
    name: str = Form(...),
    phone: str = Form(...),
    file: UploadFile = File(...),
):
    # 1. match against people table using the same phone normalization Task 1 uses
    norm_phone = normalize_phone(phone)
    conn = get_conn()
    try:
        person_row = None
        if norm_phone:
            person_row = conn.execute(
                "SELECT id FROM people WHERE canonical_phone = ?", (norm_phone,)
            ).fetchone()
        person_id = person_row["id"] if person_row else None

        # 2. save the uploaded file under task3_audio/uploads/ with a unique name
        suffix = Path(file.filename or "").suffix or ".wav"
        unique_name = f"{uuid.uuid4().hex}{suffix}"
        dest_path = UPLOADS_DIR / unique_name
        contents = await file.read()
        if not contents:
            raise HTTPException(status_code=400, detail="uploaded file is empty")
        dest_path.write_bytes(contents)

        # 3. extract audio properties
        try:
            y, sr = librosa.load(dest_path, sr=None, mono=True)
        except Exception as exc:
            dest_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=f"could not decode audio file: {exc}")

        duration_sec = float(len(y) / sr) if sr else 0.0
        sample_rate_hz = int(sr)
        file_size_bytes = dest_path.stat().st_size
        bitrate_kbps = int(round((file_size_bytes * 8) / duration_sec / 1000)) if duration_sec > 0 else 0

        rms = float(np.sqrt(np.mean(np.square(y)))) if len(y) else 0.0
        loudness_db = float(20 * np.log10(rms)) if rms > 0 else -120.0  # dBFS; floor at -120 for silence

        created_at = datetime.now(timezone.utc).isoformat()
        relative_path = f"uploads/{unique_name}"

        cur = conn.execute(
            """
            INSERT INTO audio_submissions
                (person_id, submitted_name, submitted_phone, file_path,
                 duration_sec, sample_rate_hz, bitrate_kbps, loudness_db, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                person_id,
                name,
                phone,
                relative_path,
                duration_sec,
                sample_rate_hz,
                bitrate_kbps,
                loudness_db,
                created_at,
            ),
        )
        conn.commit()
        new_id = cur.lastrowid

        row = conn.execute(
            "SELECT * FROM audio_submissions WHERE id = ?", (new_id,)
        ).fetchone()
        return dict(row)
    finally:
        conn.close()


@app.get("/submissions")
def list_submissions():
    conn = get_conn()
    try:
        rows = conn.execute(
            """
            SELECT id,
                   person_id,
                   submitted_name  AS name,
                   submitted_phone AS phone,
                   duration_sec    AS duration,
                   sample_rate_hz  AS sample_rate,
                   bitrate_kbps    AS bitrate,
                   loudness_db     AS loudness,
                   file_path,
                   created_at
            FROM audio_submissions
            ORDER BY id
            """
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


@app.get("/audio/{submission_id}")
def get_audio(submission_id: int):
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT file_path FROM audio_submissions WHERE id = ?", (submission_id,)
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        raise HTTPException(status_code=404, detail=f"no submission with id={submission_id}")

    full_path = AUDIO_DIR / row["file_path"]
    if not full_path.exists():
        raise HTTPException(status_code=404, detail=f"audio file missing on disk: {row['file_path']}")

    return FileResponse(full_path)
