"""
Migration 001 — add people.skill_category (nullable TEXT).

Idempotent: checks PRAGMA table_info(people) first and no-ops if the column
is already present, so it's safe to re-run.

Run: python migrations/001_add_skill_category.py [path/to/db.sqlite3]
"""
import sqlite3
import sys
from pathlib import Path

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "consultbae.sqlite3"


def column_exists(cur, table, column):
    cur.execute(f"PRAGMA table_info({table})")
    return any(row[1] == column for row in cur.fetchall())


def main():
    db_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DB_PATH
    if not db_path.exists():
        raise SystemExit(f"Database not found: {db_path}")

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    try:
        if column_exists(cur, "people", "skill_category"):
            print(f"[skip] people.skill_category already exists in {db_path}")
            return
        cur.execute("ALTER TABLE people ADD COLUMN skill_category TEXT")
        conn.commit()
        print(f"[ok] added people.skill_category (nullable TEXT) to {db_path}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
