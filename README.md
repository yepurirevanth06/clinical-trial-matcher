# Clinical Trial Matching Platform

Matches synthetic patient records against clinical trial eligibility criteria and
explains **why** each patient passed or failed every clause.

> Uses synthetic patient data. **Not for clinical use.**

## What it does

Trials are synced from the ClinicalTrials.gov API. Eligibility criteria are stored
as a nested AND/OR/NOT tree of leaf comparisons. Posting a patient and a trial to
the match endpoint walks that tree and returns a verdict for every node:

```json
{
  "patient_id": "3f1b2c4a-0000-4a1b-9c3d-1a2b3c4d5e6f",
  "external_id": "SYN-0003",
  "nct_id": "NCT07326995",
  "trial_title": "A Study of Asthma Control in Adolescents and Adults",
  "verdict": "pass",
  "explanation": {
    "verdict": "pass",
    "node_type": "and",
    "reason": "all criteria passed",
    "children": [
      {"verdict": "pass", "node_type": "leaf", "raw_text": "Age 12 years or older",
       "reason": "age 38 meets minimum of 12"},
      {"verdict": "pass", "node_type": "or", "raw_text": "Asthma established by diagnosis or rescue inhaler use",
       "reason": "at least one branch passed", "children": ["..."]}
    ]
  }
}
```
*(Illustrative — `reason` text shown here is the corrected wording from the presentation fix, not yet applied. Swap this whole block for real `demo_match.py` output once that fix lands.)*

**Verdicts are three-valued: pass, fail, or unknown.** A patient with no recorded
eGFR evaluated against "eGFR >= 60" has not failed -- the value was never measured.
Collapsing that to false would tell a coordinator someone is ineligible when the
truth is that they need a lab draw.

## Stack

FastAPI (async) · PostgreSQL 16 · SQLAlchemy 2.0 · Alembic · Redis · Celery ·
Docker · GitHub Actions

## Status

| Week | Scope | State |
|---|---|---|
| 1 | Auth, RBAC, models, migrations, patients endpoints, CI | done |
| 2 | ClinicalTrials.gov sync, full-text search, caching, indexing | done |
| 3 | Explainable eligibility rule engine and match endpoint | done |
| 4 | Criteria parser (built, tested, coverage-measured), deploy | in progress |

**Current limitation:** criteria trees are still hand-authored for 3 trials
and the match endpoint 404s with "no parsed eligibility criteria" for
everything else. A free-text parser exists (`app/services/parser.py`) and
handles a deliberately narrow set of patterns -- numeric age bounds, explicit
single-sex restriction, and a small whitelist of named lab thresholds
(FEV1, eGFR, HbA1c, eosinophil count). Measured against all 1,827 synced
trials (`scripts/measure_parser_coverage.py`): **39.8% parse at least one
leaf** (26.5% an age bound, 18.3% a lab threshold, 0.2% an explicit sex
restriction -- most trials simply state sex is unrestricted). Everything
else -- disease-specific diagnostic criteria, prior-therapy history,
procedural requirements -- is left unparsed rather than guessed at. The
parser is not yet wired into the sync/seed pipeline, so it does not yet
create `CriteriaNode` rows for these trials; that wiring is the remaining
week-4 work.

## Quick start

```bash
cp .env.example .env
python -c "import secrets; print(secrets.token_hex(32))"   # paste into SECRET_KEY

docker compose up -d
docker compose exec api alembic upgrade head

# populate: trials from the live API, then patients and criteria trees
docker compose exec api python -c "from app.tasks.sync import sync_trials; sync_trials.delay(condition='diabetes')"
docker compose exec api python -m scripts.seed_patients
docker compose exec api python -m scripts.seed_criteria
```

API docs: http://localhost:8000/docs

Print a match explanation for every seeded patient against one trial:

```bash
docker compose exec api python -m scripts.demo_match NCT07326995
```

## Tests

```bash
docker compose exec api pytest -q
docker compose exec api ruff check app tests scripts
docker compose exec api mypy app --ignore-missing-imports
```

60 tests, run against real Postgres and Redis rather than in-memory substitutes:
keyset pagination depends on Postgres row-value comparison semantics and search
depends on `to_tsvector`, neither of which SQLite reproduces.

## Architecture notes

**Criteria as a tree.** Eligibility is a nested AND/OR/NOT tree rather than a flat
list, because real criteria nest ("documented asthma **or** current rescue-inhaler
use"). The engine walks it and returns a per-node result, which is what makes the
output explainable rather than a bare boolean.

**Three-valued logic.** `unknown` propagates with its own truth table: a single
`fail` sinks an AND regardless of unknowns, but if nothing failed an `unknown`
survives to the top. Negating an unknown leaves it unknown.

**Exclusion by inversion.** Nodes carry an `is_exclusion` flag rather than being
wrapped in NOT. The verdict inverts after the subtree resolves, so an exclusion
can itself contain nested logic.

**Whitelisted field resolution.** A leaf's `field` comes out of the database, so
resolving it with `getattr` would be attribute access driven by data. A registry
maps allowed names to extractors, which also gives derived fields (`age`, from
birth date) and nested ones (`lab_values.egfr`) somewhere to live.

**Tree loading.** `selectinload(recursion_depth=-1)` rather than assembling a flat
query in Python: setting `node.children` on a session-attached object is not an
in-memory write, because delete-orphan cascade makes SQLAlchemy load the existing
collection first -- synchronously, which raises `MissingGreenlet` under async.

**Cursor pagination over offset.** Offset pagination skips or repeats rows when
records are inserted while a client is scrolling. Keyset pagination on
`(created_at, id)` is stable under concurrent writes. Search is the deliberate
exception: `ts_rank` is a query-dependent float that ties constantly, so it cannot
serve as a stable cursor key, and that endpoint uses offset.

**Typed JWTs.** Access and refresh tokens carry a `type` claim checked on decode,
so a refresh token can't be replayed as an access token. There is a test for this.

**Uniform login errors.** Unknown email and wrong password return an identical 401
body, so the endpoint can't be used to enumerate registered accounts.

**Role ranking.** Roles are ordered (`viewer < coordinator < admin`) so every
permission check is one integer comparison instead of a set membership test.

## Performance

Three measured comparisons from week 2. Numbers were taken on a single laptop
under Docker Compose (Postgres 16, Redis 7), so they are illustrative rather
than benchmark-grade — the methodology notes below say which figures are solid
and which are not.

### 1. Substring matching to full-text search

The naive query is `ILIKE '%term%'` over `title` and `brief_summary`. Replaced
with a `GENERATED ALWAYS AS ... STORED` tsvector column and a GIN index.

| Query | Plan | Time |
|---|---|---|
| `ILIKE '%insulin%'` | Seq Scan | 9.51 ms |
| `search_vector @@ plainto_tsquery('insulin')` | Bitmap Index Scan | 0.36 ms |

Measured with `EXPLAIN ANALYZE` on 1,000 rows.

The speedup is the smaller half of the win. `ILIKE` does substring matching, so
it misses "insulins" contextually while matching "insulinoma" spuriously.
`to_tsvector` stems, so the search is over lexemes rather than character runs —
a correctness improvement, not just a faster one.

`setweight` tags title (A), summary (B), and conditions (C) so `ts_rank_cd` can
score a title hit above a passing mention. Without the weights every match ties
and results come back effectively unordered.

### 2. The planner declining the index

At 2,103 rows, `'type 2 diabetes'` matches 470 rows — 22% selectivity. The
planner chose a sequential scan and was **wrong**:

| Configuration | Plan | Median time |
|---|---|---|
| Default | Seq Scan | 19.0 ms |
| `enable_seqscan = off` | Bitmap Index Scan | 14.6 ms |
| `random_page_cost = 1.1` | Bitmap Index Scan (chosen) | 14.5 ms |

Medians of three runs each: 19.0/19.6/17.6 and 13.6/14.9/14.6.

The cause was the cost model, not the index. Postgres priced the bitmap path at
1265 against 431 for the seq scan, driven almost entirely by the GIN scan's
startup cost of 1016. The default `random_page_cost = 4.0` assumes rotational
media; at 1.1 the bitmap path priced at 429 and the planner picked it without
being forced.

Two caveats worth stating. `random_page_cost = 1.1` is correct for SSD-backed
storage and wrong for spinning disks or network volumes with real seek latency —
the right value is a property of the deployment, not a tuning trick. And the row
estimate was 108 against 470 actual even immediately after `ANALYZE`, because
Postgres has no useful selectivity statistics for tsvector matches.

### 3. Redis cache on the search path

`GET /v1/trials/search` caches the serialised page under a key containing a
version counter, which the sync task increments — one operation invalidates
everything, versus `KEYS` + `DEL`, which is O(keyspace) and blocks Redis's
single thread.

| Request | Median | Samples |
|---|---|---|
| Warm (Redis hit) | 2.5 ms | 2.32 / 2.51 / 2.61 |
| Cold (query + serialisation) | 13 ms | 6.1 / 6.6 / 13.1 / 21.4 / 48.3 |

**These are end-to-end `curl` timings, not query execution**, so they are not
comparable to the `EXPLAIN ANALYZE` figures above.

The warm figure is solid: three samples inside a 13% spread, which is what you
would expect from a short deterministic path — one Redis read plus revalidation
of cached JSON. The cold figure is not. Five samples spanning 6–48 ms means the
variance exceeds the effect being claimed, so it belongs in the README as a
range rather than a point estimate. A cold request runs a query whose plan may
vary, touches heap pages that may or may not be cached, and validates ~200 rows
through Pydantic; none of that is stable at millisecond resolution on a laptop.

Getting a defensible cold number would need a quiet machine, a warmed page
cache, and enough samples to report a distribution. That work has not been done,
so the claim here is only that a cache hit is reliably faster — not by how much.
