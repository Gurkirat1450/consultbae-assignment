"""
Task 1 — merge source1/2/3 into one SQLite database.

Matching order (trust-ranked):
  1. clean (blank rows, repeated headers, column shifts, normalization) -> clean.py
  2. exact match on normalized email
  3. exact match on normalized phone
  4. fuzzy name match, ONLY when normalized city also matches (rapidfuzz) -> confidence='low'
  5. anything left becomes its own person

Intra-source duplicates (abbreviated names, alternate emails for the same
phone, a row duplicated after a column shift, ...) are handled by the exact
same pass — every raw row from every source is fed through the same
incremental matcher in one stream, so a second row in the *same* file that
shares an email/phone/fuzzy-name+city with an earlier row in that *same*
file merges into it exactly like a cross-source match would.

Run: python merge.py
"""
import json
import sqlite3
from datetime import datetime, timezone

from rapidfuzz import fuzz

from clean import load_all_clean

DB_PATH = "consultbae.sqlite3"
FUZZY_THRESHOLD = 88  # rapidfuzz token_sort_ratio, 0-100
RUN_TS = "2026-08-19T00:00:00Z"  # fixed stamp for created_at (deterministic reruns)


def is_abbreviated(name: str) -> bool:
    """True if any non-final token is a single letter (e.g. 'R.' in 'R. Verma')."""
    tokens = name.split()
    if len(tokens) < 2:
        return False
    return any(len(t.rstrip(".")) <= 1 for t in tokens[:-1])


class PersonStore:
    def __init__(self):
        self.people = []          # list of dicts, index == id-1
        self.email_index = {}     # norm_email -> person idx
        self.phone_index = {}     # norm_phone -> person idx
        self.source_records = []  # list of dicts to insert later
        self.stats = {"email": 0, "phone": 0, "fuzzy_name_city": 0, "fuzzy_conflict_new": 0, "new": 0}
        self.fuzzy_merges = []    # for the sanity-check report
        self.fuzzy_conflicts = []  # near-miss name+city hits that were blocked and spun off standalone
        self.has_low_record = {}  # pid -> True once that person carries any confidence='low' record

    def _new_person(self, rec):
        pid = len(self.people)  # 0-based, will store id = pid+1
        person = {
            "canonical_name": rec["norm_name"],
            "canonical_email": rec["norm_email"],
            "canonical_phone": rec["norm_phone"],
            "canonical_city": rec["norm_city"],
            "created_at": RUN_TS,
        }
        self.people.append(person)
        if rec["norm_email"]:
            self.email_index[rec["norm_email"]] = pid
        if rec["norm_phone"]:
            self.phone_index[rec["norm_phone"]] = pid
        return pid

    def _absorb(self, pid, rec):
        """Update a matched person's canonical fields with any new info."""
        p = self.people[pid]
        if not p["canonical_email"] and rec["norm_email"]:
            p["canonical_email"] = rec["norm_email"]
        if not p["canonical_phone"] and rec["norm_phone"]:
            p["canonical_phone"] = rec["norm_phone"]
        if not p["canonical_city"] and rec["norm_city"]:
            p["canonical_city"] = rec["norm_city"]
        if (
            rec["norm_name"]
            and is_abbreviated(p["canonical_name"])
            and not is_abbreviated(rec["norm_name"])
            and p["canonical_name"].split()[-1].lower() == rec["norm_name"].split()[-1].lower()
        ):
            p["canonical_name"] = rec["norm_name"]
        # index any new identifiers this record brought in
        if rec["norm_email"] and rec["norm_email"] not in self.email_index:
            self.email_index[rec["norm_email"]] = pid
        if rec["norm_phone"] and rec["norm_phone"] not in self.phone_index:
            self.phone_index[rec["norm_phone"]] = pid

    def match(self, rec):
        # 1. exact email
        if rec["norm_email"] and rec["norm_email"] in self.email_index:
            pid = self.email_index[rec["norm_email"]]
            self._absorb(pid, rec)
            self.stats["email"] += 1
            return pid, "email", "high"

        # 2. exact phone
        if rec["norm_phone"] and rec["norm_phone"] in self.phone_index:
            pid = self.phone_index[rec["norm_phone"]]
            self._absorb(pid, rec)
            self.stats["phone"] += 1
            return pid, "phone", "high"

        # 3. fuzzy name, gated on exact city match
        if rec["norm_name"] and rec["norm_city"]:
            candidates = []
            for pid, p in enumerate(self.people):
                if p["canonical_city"] != rec["norm_city"]:
                    continue
                score = fuzz.token_sort_ratio(rec["norm_name"].lower(), p["canonical_name"].lower())
                if score >= FUZZY_THRESHOLD:
                    candidates.append((score, pid))
            candidates.sort(key=lambda x: (-x[0], x[1]))  # best score first, stable on ties

            for score, pid in candidates:
                p = self.people[pid]
                # guardrail 1: never chain a second low-confidence record onto a
                # person that already carries one (no fuzzy-onto-fuzzy stacking)
                if self.has_low_record.get(pid):
                    continue
                # guardrail 2: a hard identifier the incoming record brings that
                # *contradicts* what this candidate already has is disqualifying,
                # even though name+city matched -- name+city alone never overrides
                # conflicting hard evidence
                conflict = (
                    (rec["norm_phone"] and p["canonical_phone"] and rec["norm_phone"] != p["canonical_phone"])
                    or (rec["norm_email"] and p["canonical_email"] and rec["norm_email"] != p["canonical_email"])
                )
                if conflict:
                    continue
                # eligible: merge here
                self.fuzzy_merges.append({
                    "person_id": pid + 1,
                    "existing_name": p["canonical_name"],
                    "existing_city": p["canonical_city"],
                    "existing_phone": p["canonical_phone"],
                    "existing_email": p["canonical_email"],
                    "incoming_source": rec["source_name"],
                    "incoming_name": rec["norm_name"],
                    "incoming_phone": rec["norm_phone"],
                    "incoming_email": rec["norm_email"],
                    "score": score,
                })
                self._absorb(pid, rec)
                self.has_low_record[pid] = True
                self.stats["fuzzy_name_city"] += 1
                return pid, "fuzzy_name_city", "low"

            if candidates:
                # every candidate was disqualified (conflict, or already-low) --
                # this is a name+city near-miss with no safe merge target.
                # spin off as its own person, but flag it low-confidence since
                # it's a known ambiguous case, not a clean brand-new person.
                pid = self._new_person(rec)
                self.has_low_record[pid] = True
                self.stats["fuzzy_conflict_new"] += 1
                self.fuzzy_conflicts.append({
                    "person_id": pid + 1,
                    "name": rec["norm_name"],
                    "city": rec["norm_city"],
                    "source": rec["source_name"],
                    "phone": rec["norm_phone"],
                    "email": rec["norm_email"],
                    "blocked_candidate_ids": [c[1] + 1 for c in candidates],
                })
                return pid, "fuzzy_conflict", "low"

        # 4. new person
        pid = self._new_person(rec)
        self.stats["new"] += 1
        return pid, "new", None


def build_records(df, source_name):
    records = []
    for _, row in df.iterrows():
        raw_row = {c: row[c] for c in df.columns if not c.startswith("norm_") and c != "source_name"}
        records.append({
            "source_name": source_name,
            "raw_row": raw_row,
            "norm_email": row["norm_email"],
            "norm_phone": row["norm_phone"],
            "norm_city": row["norm_city"],
            "norm_name": row["norm_name"],
        })
    return records


def main():
    print("=" * 60)
    print("STAGE 1 — LOAD + CLEAN")
    print("=" * 60)
    cleaned = load_all_clean()

    total_raw = total_clean = 0
    all_records = []  # (source_name, records) in processing order
    for source_name in ["source1_naukri_applicants", "source2_gig_workers", "source3_cbnexus_contacts"]:
        df, raw = cleaned[source_name]
        total_raw += raw
        total_clean += len(df)
        print(f"\n[{source_name}]")
        print(f"  raw rows       : {raw}")
        print(f"  after cleaning : {len(df)}  (dropped {raw - len(df)})")
        all_records.append((source_name, build_records(df, source_name)))
    print(f"\nTOTAL raw rows      : {total_raw}")
    print(f"TOTAL cleaned rows  : {total_clean}")

    print("\n" + "=" * 60)
    print("STAGE 2/3/4 — INCREMENTAL MATCH (email -> phone -> fuzzy name+city)")
    print("=" * 60)
    store = PersonStore()
    for source_name, records in all_records:
        before_people = len(store.people)
        before_stats = dict(store.stats)
        for rec in records:
            pid, matched_on, confidence = store.match(rec)
            store.source_records.append({
                "person_id": pid + 1,
                "source_name": rec["source_name"],
                "raw_row_json": json.dumps(rec["raw_row"], ensure_ascii=False),
                "matched_on": matched_on,
                "confidence": confidence,
            })
        delta_stats = {k: store.stats[k] - before_stats[k] for k in store.stats}
        print(f"\n[{source_name}] {len(records)} rows processed")
        print(f"  matched on email          : {delta_stats['email']}")
        print(f"  matched on phone          : {delta_stats['phone']}")
        print(f"  matched on fuzzy name+city: {delta_stats['fuzzy_name_city']}")
        print(f"  fuzzy near-miss -> standalone (blocked, low conf): {delta_stats['fuzzy_conflict_new']}")
        print(f"  new people created        : {delta_stats['new']}")
        print(f"  distinct people so far    : {len(store.people)}  (+{len(store.people) - before_people})")

    print("\n" + "=" * 60)
    print("STAGE 5 — FINAL")
    print("=" * 60)
    print(f"Final distinct people      : {len(store.people)}")
    print(f"Total source_records rows  : {len(store.source_records)}")
    print(f"Match breakdown            : {store.stats}")

    if store.fuzzy_merges:
        print(f"\n--- {len(store.fuzzy_merges)} fuzzy (low-confidence) merges — review these ---")
        for m in store.fuzzy_merges:
            print(
                f"  person#{m['person_id']:>3} '{m['existing_name']}' ({m['existing_city']}) "
                f"<= {m['incoming_source']}: '{m['incoming_name']}' "
                f"phone={m['incoming_phone'] or '-'} email={m['incoming_email'] or '-'} "
                f"score={m['score']:.0f}"
            )

    if store.fuzzy_conflicts:
        print(
            f"\n--- {len(store.fuzzy_conflicts)} name+city near-misses spun off as standalone "
            f"(conflicting identifier or target already fuzzy-matched) ---"
        )
        for c in store.fuzzy_conflicts:
            print(
                f"  person#{c['person_id']:>3} (NEW, low conf) '{c['name']}' ({c['city']}) "
                f"from {c['source']}: phone={c['phone'] or '-'} email={c['email'] or '-'} "
                f"-- blocked candidate person id(s): {c['blocked_candidate_ids']}"
            )

    # -----------------------------------------------------------------
    # Write SQLite
    # -----------------------------------------------------------------
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.executescript("""
        DROP TABLE IF EXISTS source_records;
        DROP TABLE IF EXISTS people;

        CREATE TABLE people (
            id INTEGER PRIMARY KEY,
            canonical_name TEXT,
            canonical_email TEXT,
            canonical_phone TEXT,
            canonical_city TEXT,
            created_at TEXT,
            skill_category TEXT
        );

        CREATE TABLE source_records (
            id INTEGER PRIMARY KEY,
            person_id INTEGER REFERENCES people(id),
            source_name TEXT,
            raw_row_json TEXT,
            matched_on TEXT,
            confidence TEXT
        );
    """)
    cur.executemany(
        "INSERT INTO people (id, canonical_name, canonical_email, canonical_phone, canonical_city, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [
            (i + 1, p["canonical_name"], p["canonical_email"], p["canonical_phone"], p["canonical_city"], p["created_at"])
            for i, p in enumerate(store.people)
        ],
    )
    cur.executemany(
        "INSERT INTO source_records (person_id, source_name, raw_row_json, matched_on, confidence) "
        "VALUES (?, ?, ?, ?, ?)",
        [
            (r["person_id"], r["source_name"], r["raw_row_json"], r["matched_on"], r["confidence"])
            for r in store.source_records
        ],
    )
    conn.commit()
    conn.close()
    print(f"\nWrote {DB_PATH}: {len(store.people)} people, {len(store.source_records)} source_records rows.")


if __name__ == "__main__":
    main()
