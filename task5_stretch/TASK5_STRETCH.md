# Task 5 (Stretch) — 5,000 gig workers, one weekend: what breaks first

The Task 3 stack (`task1_merge/api_server.py`, `consultbae.sqlite3`,
`task3_audio/uploads/`) was built and verified for a handful of test
uploads. Scaled to 5,000 real people submitting over a weekend, six things
in that exact setup fail in a predictable order.

## 1. SQLite write locking — breaks first, breaks hardest

**What breaks:** concurrent `POST /submissions` requests start returning
`database is locked` errors.

**Why:** `consultbae.sqlite3` is a single file opened per-request via
`sqlite3.connect(DB_PATH)` in `get_conn()`. SQLite allows one writer at a
time; every submission does an `INSERT INTO audio_submissions` plus (for
Task 1 data) reads against `people`. A weekend launch means a burst of
uploads landing in the same few minutes as workers see the announcement —
dozens of simultaneous writers queuing on the same file lock, well before
5,000 total requests are reached.

**Fix before launch:** move to Postgres (or MySQL). Same schema
(`people`, `source_records`, `audio_submissions`) ports directly — this
isn't a redesign, it's a connection-string and driver swap plus a
proper connection pool (e.g. `asyncpg`/SQLAlchemy) instead of one raw
`sqlite3.connect` per request.

## 2. Local disk storage — fills up and has no redundancy

**What breaks:** `task3_audio/uploads/` either fills the server's disk, or
the server/EC2 instance is replaced (redeploy, crash, autoscale-out) and
every file saved there is gone — `file_path` rows in `audio_submissions`
now point at nothing, and `GET /audio/{id}` 404s permanently.

**Why:** files are written with `dest_path.write_bytes(contents)` straight
to a directory on the same disk the app runs on, with no backup and no
horizontal scaling — if a second app instance is added to handle load, it
doesn't have the first instance's uploaded files.

**Fix before launch:** upload to S3 (or equivalent object storage) instead
of local disk; store the S3 key in `file_path` instead of a local relative
path. `GET /audio/{id}` redirects to a signed URL (or serves via
CloudFront/CDN) instead of `FileResponse`-ing a local file — this also
fixes playback load, since 5,000 people replaying clips off one app
server's disk I/O is its own bottleneck.

## 3. Synchronous extraction blocks the request — uploads time out, not fail fast

**What breaks:** under load, `POST /submissions` requests hang and
eventually time out client-side (mobile clients on flaky connections are
exactly the ones least tolerant of this), rather than failing cleanly.

**Why:** `librosa.load()` + the RMS/bitrate calculations run **inline**
inside the `async def create_submission` handler, blocking that request
(and, since it's CPU-bound numeric work, contending for the same worker
process handling other requests) until analysis finishes. One slow/large
upload holds up the response; concurrent uploads queue up behind each
other on CPU, not just I/O.

**Fix before launch:** decouple upload from analysis. `POST /submissions`
should do the minimum synchronously — save the file (to S3, per #2),
insert an `audio_submissions` row with nulls for the analysis columns,
enqueue a job, and return `202` immediately. A worker queue (Celery or RQ
with Redis as the broker) runs `librosa` extraction out-of-band and
`UPDATE`s the row when done. The frontend (`submissions.html`) already
polls `GET /submissions`, so it just needs to tolerate null analysis
fields until the job completes rather than assuming they're always
populated.

## 4. No retry/idempotency — duplicate rows on retry

**What breaks:** a mobile client that times out (per #3) and retries
creates a **second** `audio_submissions` row for the same person and
audio, not a de-duped update.

**Why:** there's no idempotency key anywhere in the request — `POST
/submissions` always does a plain `INSERT`, so identical retried form data
produces two distinct rows with two different `id`s and two different
uploaded files.

**Fix before launch:** have the client generate a UUID per submission
attempt and send it as an `Idempotency-Key` header (or form field); add a
unique constraint on that key in `audio_submissions` and have the insert
be an upsert (`INSERT ... ON CONFLICT DO NOTHING`, returning the existing
row on conflict) — trivial in Postgres, painful to retrofit in SQLite.

## 5. No auth or rate limiting — open to abuse

**What breaks:** the endpoint has no auth check and no rate limit, so
nothing stops one client (malicious, or just a retry-loop bug on a flaky
connection) from posting hundreds of uploads per minute, each one
triggering a full `librosa` decode (#3) and an S3 write (#2).

**Why:** `create_submission` in `api_server.py` takes `name`/`phone`/`file`
with no token, session, or per-caller identity at all — anyone who can
reach the URL can call it as many times as they want.

**Fix before launch:** require a lightweight auth token per worker (even a
per-invite-link token issued alongside the launch announcement is enough —
full user accounts aren't needed for a weekend campaign), and add rate
limiting per phone number and per IP (e.g. a Redis-backed limiter — 5
uploads/hour/phone is generous for this use case and blocks both abuse and
accidental double-submission).

## 6. Phone matching hits more ambiguous collisions at real scale

**What breaks:** `normalize_phone()` (reused from Task 1's `clean.py`,
duplicated into `api_server.py`) does exact match on the last 10 digits
against `people.canonical_phone`. At 56 test rows this never collided. At
5,000 real people, some fraction will share a normalized number
(reassigned/reused SIMs, shared family phones, typos landing on someone
else's number) — a submission matches the *wrong* `person_id`, or a
legitimate submitter gets `person_id: null` because their stored number
was entered inconsistently upstream.

**Why:** the matcher is single-signal and silent — one exact-match lookup,
no ambiguity handling, no logging of near-misses, unlike Task 1's merge
pipeline which had fuzzy-match fallback and explicit `confidence`/
`matched_on` tracking for exactly this reason.

**Fix before launch:** carry Task 1's `confidence`/`matched_on` pattern
into `audio_submissions` — store how the match was made, and if more than
one `people` row normalizes to the same phone, don't silently pick one:
flag the submission `confidence='ambiguous'` for manual review instead of
guessing. At minimum, log every match attempt (matched, null, or
ambiguous) so post-launch reconciliation is possible.

---

## Cost note

None of this is expensive at this scale — a few thousand short audio
clips over one weekend is low-volume by cloud standards even with every
fix above applied (managed Postgres, S3, a small worker queue): this is a
double- or low-triple-digit dollar exercise, not an infra investment. The
one thing actually worth planning for is the **launch-weekend spike
itself** — 5,000 workers hitting the announcement over a couple of days
produces a short, sharp burst rather than steady traffic. Provision
autoscaling (app servers and worker count) sized for that weekend peak,
then scale back down to baseline once submissions taper off — that avoids
both under-provisioning into #1/#3 above during the spike and paying
spike-sized capacity for the following month.
