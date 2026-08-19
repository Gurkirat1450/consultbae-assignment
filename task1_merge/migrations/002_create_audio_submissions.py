"""
Migration 002 — create audio_submissions (Task 3: mini audio collection app).

Idempotent: checks sqlite_master first and no-ops if the table already
exists, so it's safe to re-run.

Run: python migrations/002_create_audio_submissions.py [path/to/db.sqlite3]
"""
import sqlite3
import sys
from pathlib import Path

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "consultbae.sqlite3"

CREATE_SQL = """
CREATE TABLE audio_submissions (
    id INTEGER PRIMARY KEY,
    person_id INTEGER REFERENCES people(id),
    submitted_name TEXT,
    submitted_phone TEXT,
    file_path TEXT,
    duration_sec REAL,
    sample_rate_hz INTEGER,
    bitrate_kbps INTEGER,
    loudness_db REAL,
    created_at TEXT
);
"""


def table_exists(cur, table):
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))
    return cur.fetchone() is not None


def main():
    db_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DB_PATH
    if not db_path.exists():
        raise SystemExit(f"Database not found: {db_path}")

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    try:
        if table_exists(cur, "audio_submissions"):
            print(f"[skip] audio_submissions already exists in {db_path}")
            return
        cur.execute(CREATE_SQL)
        conn.commit()
        print(f"[ok] created audio_submissions in {db_path}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
