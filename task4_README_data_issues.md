# Task 4 — Data Issues Report

Every data quality problem found across `source1_naukri_applicants.csv`,
`source2_gig_workers.csv`, and `source3_cbnexus_contacts.csv`, and exactly
what the pipeline (`task1_merge/clean.py`, `task1_merge/merge.py`) did about
each one. Row/line numbers refer to the raw CSV files as shipped (1 = header).

---

## 1. Phone number format inconsistency

Phones show up in at least 4 different shapes across the 3 files:

| Raw value | File | Row |
|---|---|---|
| `+919000000254` | source1 | 2 |
| `9000000237` | source1 | 3 |
| `09000000287` | source1 | 4 |
| `919000000260` | source3 | 7 |
| `+91-9000000131` | source3 | 5 |

**Fix:** `normalize_phone()` strips every non-digit character and keeps the
**last 10 digits**. `+919000000254` → `9000000254`, `09000000287` →
`9000000287`, `+91-9000000131` → `9000000131`. This makes the `+91` country
code, the leading-0 STD-style prefix, and the bare `91` prefix all collapse
to the same 10-digit key, which is what makes exact-phone matching (Stage 3)
work at all — without this, e.g. Rohit Nair's `+919000000268` (source1) would
never line up with `9000000268` (source3).

## 2. Email format inconsistency (case)

source2 mixes normal-case and ALL-CAPS emails in the same column, e.g.
`varun.jain29@example.com` (row 2) next to `ISHA.CHOPRA95@MAILTEST.EXAMPLE.ORG`
(row 7) and `TANVI.REDDY80@EXAMPLE.COM` (row 26).

**Fix:** `normalize_email()` lowercases and strips whitespace before any
comparison. Without this, `ISHA.CHOPRA95@MAILTEST.EXAMPLE.ORG` (source2 row
7) would not exact-match `isha.chopra95@mailtest.example.org` (source1 row
9) and that person would have fractured into two records.

## 3. City name inconsistency (case, whitespace, and true aliases)

Three distinct sub-problems, all folded into one `normalize_city()` step:

- **Case:** `GURGAON` (source1 row 3), `gurugram ` (source1 row 10),
  `Gurgaon` (source3 row 20) — same city, three cases.
- **Trailing/stray whitespace:** `Noida ` (source1 rows 13, 15, 16; source2
  row 4; source3 rows 3, 21) — a trailing space that would otherwise break
  an exact string comparison silently.
- **True aliases (different words, same place):** `Bangalore` (source1 rows
  25, 33, 35) vs `Bengaluru` (source1 row 2) — official rename, same city.
  `Gurgaon` vs `Gurugram` (official rename). `New Delhi` / `Delhi` / `Delhi
  NCR` (source1 rows 12, 14, 18, 28, 36, 40, 41) — treated as one city for
  matching purposes; `Delhi NCR` is technically a region, not a city, but
  every row using it also uses a phone/email that ties it to a person
  otherwise located in "Delhi", so we canonicalize it there. This is a
  judgment call, flagged here rather than made silently.

**Fix:** `CITY_ALIASES` maps `bangalore`/`bengaluru` → `Bengaluru`,
`gurgaon`/`gurugram` → `Gurgaon`, `delhi`/`new delhi`/`delhi ncr` → `Delhi`,
after lowercasing and collapsing whitespace. This alias step is what lets
the Stage 4 fuzzy match gate correctly on city for pairs like Meera Bhatia
(`Delhi NCR` in source1 row 18 vs `New Delhi` in source2 row 8 vs `Delhi` in
source3 row 19) — without it, city would never match exactly and legitimate
merges would be lost.

## 4. Dropped blank row

`source2_gig_workers.csv` row 12 is entirely empty: `,,,,,`.

**Fix:** any row where every field is blank/whitespace is dropped before
matching (`row_is_blank`). Raw row count for source2 was 32; after cleaning,
31 (1 dropped).

## 5. Dropped repeated header row

`source3_cbnexus_contacts.csv` row 16 is a second, verbatim copy of the
header line: `Name,Phone Number,City,Verified,Projects Completed`, sitting
in the middle of the data with real rows before and after it.

**Fix:** any row whose values exactly equal the header column names is
dropped (`row_is_repeated_header`). Raw row count for source3 was 31; after
cleaning, 30 (1 dropped). Left in, this row would otherwise have been read
as a "person" named "Name" with phone "Phone Number" — garbage that would
have failed every match step and silently become a bogus new person.

## 6. Column-shifted row recovery

`source2_gig_workers.csv` row 20:

```
"react, javascript, mysql",ISHA.CHOPRA95@MAILTEST.EXAMPLE.ORG,Isha Chopra,1406/hr,Pune,active
```

The columns are `email_id, worker_name, rate, location, status, skill_tags`,
but this row's values are rotated one position to the right: the
`skill_tags` value (`"react, javascript, mysql"`) sits in the `email_id`
slot, and everything else is shifted after it (`status` ends up where
`skill_tags` should be, and the real `skill_tags` value from that
underlying record is gone from its normal slot). This row is in fact a
duplicate of source2 row 7 (`ISHA.CHOPRA95@MAILTEST.EXAMPLE.ORG,Isha
Chopra,1406/hr,Pune,active,"react, javascript, mysql"`) with the same 6
values, just rotated.

**Fix:** for any row where the `email_id` field doesn't contain `@` but
exactly one other field in that row does, `fix_shift()` rotates the row so
the `@`-containing field lands back in the `email_id` slot: `values =
values[j:] + values[:j]` where `j` is the index of the field containing
`@`. This recovers the correct `email=ISHA.CHOPRA95@..., name=Isha Chopra,
rate=1406/hr, city=Pune, status=active, skill_tags="react, javascript,
mysql"` — after which it matches source2 row 7 exactly on email and is
absorbed as an intra-source duplicate.

## 7. Intra-source duplicate: abbreviated name, same email+phone

`source1_naukri_applicants.csv` has the same person twice:

- Row 25: `R. Verma,rohit.verma13@mailtest.example.org,9000000294,Bangalore,2.4,6.1,08/13/2026,"Python, React, MongoDB"`
- Row 31: `Rohit Verma,rohit.verma13@mailtest.example.org,9000000294,Bangalore,2.4,6.1,08/13/2026,"Python, React, MongoDB"`

Identical email, phone, city, experience, CTC, applied date, and skills —
only the name differs (`R. Verma` vs `Rohit Verma`).

**Fix:** the incremental matcher processes both rows through the same
email/phone/fuzzy pipeline regardless of which file they came from. Row 25
creates the person (`matched_on=new`); row 31 exact-matches on email
(`matched_on=email, confidence=high`) and merges into the same person. On
merge, `_absorb()` checks whether the existing canonical name looks
abbreviated (a non-final token that's a single letter, e.g. `R.`) and the
incoming name is not — if so and the surnames agree, it **upgrades** the
canonical name to the fuller version. Result: one person, `canonical_name =
"Rohit Verma"` (not `"R. Verma"`), 2 linked `source_records`.

## 8. Intra-source duplicate: alternate email, same phone

`source1_naukri_applicants.csv` rows 27 and 37:

- Row 27: `Nikhil Chopra,alt.nikhil.chopra70@example.com,09000000103,NOIDA,0.8,7.8,07/03/2026,"Pandas, SQL, n8n"`
- Row 37: `Nikhil Chopra,nikhil.chopra70@example.com,09000000103,NOIDA,0.8,7.8,07/03/2026,"Pandas, SQL, n8n"`

Same name, same phone, same everything else — but two different emails
(`alt.nikhil.chopra70@...` vs `nikhil.chopra70@...`).

**Fix:** email doesn't match between the two rows, so Stage 2 (email) can't
merge them — but Stage 3 (phone) does: both normalize to `9000000103`. Row
27 creates the person; row 37 matches on phone (`matched_on=phone,
confidence=high`) and merges in, filling in nothing new since phone was
already set. One person, 2 linked `source_records`, both emails preserved
verbatim in each record's `raw_row_json` even though only one becomes the
canonical email.

## 9. `Current CTC` unit inconsistency (source1)

The `Current CTC` column mixes two units without saying so. Some rows are
plainly full rupees: `417964` (row 2), `332456` (row 3), `1195422` (row 13).
Others are clearly lakhs, written as a bare decimal: `4.2` (row 6), `8.3`
(row 8), `11.2` (row 18), `9.3` (row 39). A CTC of "4.2" next to one of
"417964" for peers with similar experience (both ~2-4 years) only makes
sense if the small numbers are lakhs (₹4.2L ≈ ₹420,000) written
inconsistently with the full-rupee rows.

**Fix:** not corrected in the merge — `Current CTC` isn't a matching key
and isn't part of the `people`/`source_records` schema, so it's preserved
as-is inside `raw_row_json` for whoever consumes it downstream. Flagged
here rather than silently "fixed" by guessing a conversion factor, since a
wrong guess (e.g. assuming everything under 100 is lakhs) could misrepresent
someone's actual CTC. A downstream consumer should treat any `Current CTC`
value under ~50 as lakhs and multiply by 100,000 before using it
numerically.

## 10. `rate` unit inconsistency (source2)

`source2_gig_workers.csv`'s `rate` column mixes hourly and monthly pay in
the same field with no separate unit column: `1415/hr` (row 2), `15k/month`
(row 6), `1231/hr` (row 3), `72k/month` (row 10). The unit is embedded as a
free-text suffix on the value itself rather than normalized.

**Fix:** also not corrected — `rate` isn't a matching key and isn't part of
the merge schema, preserved verbatim in `raw_row_json`. Flagged for whoever
builds reporting/analytics on top: `.../hr` and `k/month` values are not
directly comparable and need unit-aware parsing before any aggregation.

## 11. `status` (source2) / `Verified` (source3) inconsistent boolean-ish encoding

`source2_gig_workers.csv` `status` column: `Active`, `active`, `ACTIVE` (3
casings of the same state — confirmed via full-column scan), plus
`Inactive` and a third distinct state, `paused`, that isn't a binary
active/inactive at all (e.g. row 11: `tanvi.gupta31@example.com,Tanvi
Gupta,1331/hr,bangalore,paused,...`).

`source3_cbnexus_contacts.csv` `Verified` column: `Y`/`Yes`/`yes` and
`N`/`No` — two different encodings (single-letter vs word) of the same
yes/no, in mixed case (e.g. row 2 `Y`, row 3 `yes`, row 25 `Yes`, row 9
`N`, row 4 `No`).

**Fix:** not corrected — neither column feeds the merge/matching logic, so
both are preserved verbatim in `raw_row_json`. Flagged because a downstream
consumer normalizing `status` to a strict boolean would need to explicitly
decide what `paused` means (neither active nor plain inactive), and a
consumer normalizing `Verified` needs to case-fold and treat `Y`/`Yes` and
`N`/`No` as the same two states, not four.

## 12. Ambiguous fuzzy merge: two "Arjun Mehta" records in Noida with conflicting identifiers

This is the trickiest case in the dataset and deserves its own reasoning.

- source1 row 20 + source3 row 5 (`+91-9000000131` → `9000000131`) share an
  **exact phone match** — high confidence, clearly one person. → **Person A**
  (`canonical_email=arjun.mehta9@example.in`, `canonical_phone=9000000131`,
  `canonical_city=Noida`).
- source2 row 18 (`arjun.mehta77@mailtest.example.org, Arjun Mehta, ...,
  Noida`) has no phone at all (source2 has no phone column), so it cannot be
  checked against Person A's phone. Its name (`Arjun Mehta`) and city
  (`Noida`) match Person A exactly — but its **email conflicts**
  (`arjun.mehta77@...` ≠ `arjun.mehta9@...`, both non-empty).
- source3 row 28 (`Arjun Mehta,9000000272,Noida,Yes,14`) has no email to
  compare, and its **phone conflicts** with Person A's (`9000000272` ≠
  `9000000131`, both non-empty).

**Why not just merge on name+city (score 100)?** Because both of these
records bring their *own* hard identifier, and that identifier actively
disagrees with the anchored person rather than being silently missing. A
missing field is not evidence of a match; a present-but-different field is
mild evidence *against* one. Merging anyway would silently overwrite that
signal.

**Why not merge the two low-confidence records with each other, either?**
They also share nothing but name+city — no phone/email overlap between
them — so there's equally no basis to assume they're each other.

**Decision:** the matcher treats this as **3 separate people**, not 1 and
not 2:

| Person | Source(s) | Identifier | Confidence |
|---|---|---|---|
| Person A | source1 + source3 (`...131`) | phone match | `high` |
| Person B | source2 only | email `arjun.mehta77@...`, blocked from merging into A | `low` |
| Person C | source3 only | phone `...272`, blocked from merging into A or B | `low` |

This is implemented as two general guardrails on top of the base
name+city fuzzy step, not a one-off special case for this name:

1. **Conflict guard** — a fuzzy candidate is disqualified if the incoming
   record's own email or phone is present and differs from the candidate's.
2. **No fuzzy-onto-fuzzy chaining** — a person that already carries one
   `confidence=low` record (from an earlier fuzzy merge, or from itself
   being spun off as a blocked near-miss) cannot receive a second fuzzy
   merge. This stopped Person C from chaining onto Person B.

When every candidate is disqualified this way, the record still becomes its
own person, but it's tagged `matched_on='fuzzy_conflict', confidence='low'`
rather than a plain unflagged `new` — so it stays visible in the database as
a known-ambiguous case (a name+city hit existed, it just wasn't safe to act
on) instead of looking like an ordinary, unrelated person.

**Bottom line / manual-review flag:** Person B and Person C in this dataset
might genuinely be the same "Arjun Mehta" from Person A with a changed phone
number or a work email, or they might be two entirely different people who
happen to share a common name and a common city (Noida) — both are
plausible with fewer than 5 data points each. The pipeline deliberately
does not guess; it surfaces all three as distinct people with the evidence
trail intact in `source_records.raw_row_json`, for a human to resolve.

---

## Summary

| Stage | source1 | source2 | source3 | Total |
|---|---|---|---|---|
| Raw rows | 42 | 32 | 31 | 105 |
| After cleaning (blank/header/shift fixes) | 42 | 31 | 30 | 103 |
| Matched on email | — | — | — | 17 |
| Matched on phone | — | — | — | 26 |
| Matched on fuzzy name+city | — | — | — | 4 |
| Fuzzy near-miss → standalone (conflict/chain-blocked, low conf) | — | — | — | 2 |
| Brand-new people | — | — | — | 54 |
| **Final distinct people** | | | | **56** |
| **Final `source_records` rows** | | | | **103** (0 rows lost) |

---

## Running the API server

`task1_merge/api_server.py` is a minimal FastAPI app exposing
`consultbae.sqlite3` over HTTP, for wiring into the n8n skill-classification
workflow (query people+skills, then write back the classified category):

```bash
cd task1_merge
uvicorn api_server:app --reload --port 8000
```

Endpoints:

- `GET /people-skills` — JSON array of `{person_id, canonical_name, all_skills}`
  for every person (skills deduped/lowercased from `source_records.raw_row_json`).
- `POST /update-skill-category` — body `{"person_id": int, "category": str}`;
  writes `people.skill_category` via a parameterized `UPDATE` (`?` placeholders,
  never string-formatted). Rejects with `400` if `category` isn't one of
  `automation-heavy`, `web-dev`, `data`, `backend`, `unclear`; `404` if
  `person_id` doesn't exist.

Interactive docs (Swagger UI) once running: http://127.0.0.1:8000/docs

---

## Task 2 — Automation

`people.skill_category` (added via `migrations/001_add_skill_category.py`)
is populated by a real n8n workflow (`task2_automation/n8n_skill_classification_workflow.json`):
`GET /people-skills` -> per-person LLM classification into exactly one of
`automation-heavy`, `web-dev`, `data`, `backend`, `unclear` -> `POST
/update-skill-category`. Getting a model/provider actually running the
full 56-person batch reliably took several iterations, and the first full
run exposed a real classification bug — both are logged below.

**Model/provider saga:** started on `gemini-3-flash-preview` (Google
Gemini free tier) — hit a strict quota (5 requests before a 20s+ cooldown)
that was too restrictive to get through 56 people even with batching and
inter-request delay. Switched to `gemini-2.5-flash`, which turned out to
be deprecated for new users (`404`). Switched again to `gemini-3.6-flash`,
which worked but hit intermittent `503 "high demand"` errors, resolved
with retry-on-fail. Ultimately moved off Gemini entirely to Groq for a
more generous free tier: first tried `qwen/qwen3.6-27b`, which hit an
8000 TPM token limit partway through the batch (a 27B model burns through
a per-minute token budget fast); switched down to `allam-2-7b`, a smaller
model, which hit a 30 RPM limit but recovered cleanly once batch size was
set to 5 with a 15s interval between batches — `allam-2-7b` at batch=5/
15s is what the final run used.

**Classification quality bug found and fixed:** the first full run on the
final model surfaced a real bug, separate from the provider issues above.
Root cause: the prompt named the five categories with no example skills
attached to each, so the LLM had nothing concrete to anchor "backend" to
and defaulted to it far too often — 30/56 people (54%) landed there,
including several with zero backend-framework skills at all (e.g. person 1
"Tanvi Gupta": `n8n, langchain, rest apis, mongodb, sql` — no
python/fastapi/docker anywhere) and `unclear` collapsed to just 1/56.
Spot-checking 3 flagged cases (ids 1, 11, 15) against their `all_skills`
confirmed the mistag. Fixed by adding explicit example skills per category
to the prompt (e.g. "backend: python, fastapi, docker"), resetting
`skill_category = NULL` for all 56, and rerunning end-to-end: those same 3
people reclassified as `automation-heavy`, which fits their actual skills;
`backend` dropped to 9/56, and spot-checks confirmed every remaining
`backend`-tagged person now has genuine backend signal.

**Secondary pattern found, left as-is:** after that fix, people with an
automation-platform skill (`n8n`/`selenium`/`rest apis`) often get classified
`automation-heavy` even when they have *more* data-category skills
(`mysql`/`sql`/`mongodb`/`pandas`) by raw count — e.g. person 11 "Rahul
Malhotra": `mysql, rest apis, sql, mongodb, selenium` (3 data-type skills
vs. 2 automation-type) still lands in `automation-heavy`, not `data`.
Spot-checked 5 `automation-heavy`-tagged samples: every case had genuine
automation-platform evidence present (not zero-evidence like the earlier
bug) — the LLM appears to be weighting specialized/tool-specific skills
(`n8n`, `selenium`, `rest apis`) more heavily than generic ones (`mysql`,
`pandas`), even when outnumbered. Given ConsultBae's automation-focused
business, treating a named automation-platform skill as a stronger signal
than generic data/DB familiarity is a defensible interpretive choice, not a
classification error — so this was left as-is rather than over-fitting the
prompt to force pure raw-count majority voting.

---

## Task 3 — mini audio collection app

Extends `task1_merge/api_server.py` (same FastAPI app, same
`consultbae.sqlite3`) with a new `audio_submissions` table
(`migrations/002_create_audio_submissions.py`) and endpoints for uploading
and browsing short audio clips, plus two plain HTML/JS pages in
`task3_audio/`.

```bash
cd task1_merge
python migrations/002_create_audio_submissions.py   # one-time, idempotent
uvicorn api_server:app --reload --port 8000
```

Then open http://127.0.0.1:8000/ (upload form) and
http://127.0.0.1:8000/submissions.html (list + players) in a browser.

Endpoints:

- `GET /` / `GET /submissions.html` — serve `task3_audio/index.html` /
  `task3_audio/submissions.html`.
- `POST /submissions` — multipart form (`name`, `phone`, `file`). Normalizes
  `phone` with the exact same last-10-digits logic as Task 1
  (`normalize_phone` in `clean.py`) and looks it up against
  `people.canonical_phone` to set `person_id` (`null` if no match). Saves
  the file to `task3_audio/uploads/<uuid>.<ext>`, analyzes it, inserts an
  `audio_submissions` row, and returns it as JSON.
- `GET /submissions` — all rows as JSON (`id, person_id, name, phone,
  duration, sample_rate, bitrate, loudness, file_path, created_at`).
- `GET /audio/{id}` — streams the stored file back (used by the `<audio
  controls>` players in `submissions.html`).

**Audio analysis — no ffmpeg on this machine:** `pydub` needs `ffmpeg`/
`ffprobe` on PATH for anything beyond raw WAV, and neither is installed
here, so the server uses `librosa` + `soundfile` instead (already present
in the environment). `duration_sec`/`sample_rate_hz` come straight from the
decoded signal; `loudness_db` is RMS-based dBFS (`20*log10(rms)`, floored
at -120 for silence). `bitrate_kbps` isn't exposed by that path, so it's
computed the standard way — `file_size_bytes * 8 / duration_sec / 1000` —
which is accurate for any format.

Turns out this covers MP3 too: `soundfile`'s bundled `libsndfile` here is
1.2.2, which added native MP3 decoding (no `ffmpeg` involved) — confirmed
by uploading two real files placed in `task3_audio/` (`Cymatics - Americano
- 143 BPM A# Min.wav`, a 41s 24-bit/44.1kHz/stereo music loop, and
`sampled_stuff-...-288267.mp3`, a 4.6s 256kbps/44.1kHz voice-note-style
clip) and cross-checking the results against independent ground truth
(stdlib `wave` for the WAV, `mutagen` for the MP3) — every value matched
exactly. So `pydub`/`ffmpeg` was evaluated and turned out to be
unnecessary; kept out of the dependency chain. If a format libsndfile
truly can't decode shows up later (e.g. M4A/AAC), that's the trigger to
install ffmpeg and add a `pydub` conversion-to-WAV step ahead of the
`librosa.load` call — not before, since it'd be dead weight otherwise.

**Verified end-to-end**, twice:

1. Synthesized 3.0s/44100Hz/-13.47dBFS test tone (known ground truth, used
   first since no sample file existed yet): uploaded via `POST /submissions`
   with a phone number matching an existing person (`Tanvi Gupta`, formatted
   differently — `+91-9000000254` vs. her stored `9000000254` — to confirm
   normalization) → correctly resolved `person_id`; extracted values matched
   the synthesis parameters exactly. A second upload with a non-matching
   phone correctly got `person_id: null`.
2. The two real files above (WAV music loop + MP3 voice note), each
   uploaded with a phone matching a different existing person → both
   resolved `person_id` correctly; extracted `duration_sec`/`sample_rate_hz`/
   `bitrate_kbps` matched independent ground truth (stdlib `wave` /
   `mutagen`) exactly.

In both rounds, `GET /submissions` listed the rows correctly and
`GET /audio/{id}` streamed a file byte-identical (`cmp`) to the original
upload for every file, including both real formats; an unknown id returned
`404`. All test rows and uploaded copies were deleted afterward so the
table and `uploads/` start empty for real use.
