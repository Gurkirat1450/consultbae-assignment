"""
Classify each person's skill_category from their aggregated skills
(source_records.raw_row_json -> Skills / skill_tags), per the prompt spec:

    Classify into EXACTLY ONE of: automation-heavy, web-dev, data, backend, unclear.

Rubric (skill -> bucket), applied as a majority vote per person; a tie for
the top bucket, or no skills at all, resolves to 'unclear':

    automation-heavy : n8n, zapier, langchain, rest apis,
                        selenium, web scraping    (workflow platforms, API integration, scraping/test automation)
    web-dev          : react, javascript          (frontend)
    data             : sql, mysql, mongodb, pandas (storage/analytics)
    backend          : python, fastapi, docker    (server-side language/framework/infra)

Run: python classify_skills.py           # dry run, prints the classification
     python classify_skills.py --write   # also UPDATEs people.skill_category
"""
import sqlite3
import sys
from collections import Counter

DB_PATH = "consultbae.sqlite3"

BUCKETS = {
    "automation-heavy": {"n8n", "zapier", "langchain", "rest apis", "selenium", "web scraping"},
    "web-dev": {"react", "javascript"},
    "data": {"sql", "mysql", "mongodb", "pandas"},
    "backend": {"python", "fastapi", "docker"},
}
SKILL_TO_BUCKET = {skill: bucket for bucket, skills in BUCKETS.items() for skill in skills}


def classify(all_skills: str | None) -> str:
    if not all_skills:
        return "unclear"
    skills = [s.strip() for s in all_skills.split(",") if s.strip()]
    counts = Counter(SKILL_TO_BUCKET[s] for s in skills if s in SKILL_TO_BUCKET)
    if not counts:
        return "unclear"
    top_count = max(counts.values())
    top_buckets = [b for b, c in counts.items() if c == top_count]
    return top_buckets[0] if len(top_buckets) == 1 else "unclear"


QUERY = """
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


def main():
    write = "--write" in sys.argv
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(QUERY)
    rows = cur.fetchall()

    results = []
    for person_id, name, all_skills in rows:
        category = classify(all_skills)
        results.append((person_id, name, all_skills, category))
        print(f"{person_id:>3}  {name:<20} {category:<17} {all_skills or ''}")

    tally = Counter(r[3] for r in results)
    print("\nTally:", dict(tally))

    if write:
        cur.executemany(
            "UPDATE people SET skill_category = ? WHERE id = ?",
            [(category, person_id) for person_id, _, _, category in results],
        )
        conn.commit()
        print(f"\n[ok] wrote skill_category for {len(results)} people.")
    else:
        print("\n(dry run — pass --write to persist to people.skill_category)")

    conn.close()


if __name__ == "__main__":
    main()
