# MyCents Database — Access & Contents

Owner: Jackson · Last updated: 2026-09-01

For what is actually *in* the tables — counts, provenance, distributions and
known gaps — see [`DATA_DESCRIPTION.md`](./DATA_DESCRIPTION.md).

Read this to get connected. For *why* the database looks like this, read
[`HANDOVER.md`](./HANDOVER.md). For the schema itself, read
[`README.md`](./README.md).

> **No secrets in this file, deliberately.** Every credential below is
> something you fetch from the Supabase dashboard with your own login. Nothing
> here needs to be pasted into Slack, email, or a commit. If you ever find a
> real key written down in this repo, treat it as leaked and rotate it.

---

## 1. The project

| | |
|---|---|
| Provider | Supabase (hosted PostgreSQL) |
| Project name | `MyCents_Project` |
| Project ref | `kgbsuqzdgnzeiptvgfwe` |
| Region | `ap-southeast-1` (Singapore — closest to Bangkok) |
| Postgres | 17.6 |
| Plan | Free |

The project ref is **not** a secret — it appears in the API URL that ships
inside the Flutter app. The database password and the `service_role` key
*are* secrets.

## 2. Getting access

You do **not** need a password from Jackson. Ask him to invite you to the
Supabase organization as an **Owner**, then:

1. Accept the invite (link is valid 24 hours — ask again if it expires).
2. Sign in at [supabase.com/dashboard](https://supabase.com/dashboard).
3. Open `MyCents_Project`. You now have the SQL Editor, Table Editor, logs,
   and every credential in §3 under your own account.

Owner role means full control, billing and project deletion included — so
be careful in *Settings → General*. There is no undo on "Delete project".

## 3. Credential reference

Nothing below is written down here. Each row tells you where to get it
yourself and whether it can be shared.

| Credential | Where in the dashboard | Secret? | Used by |
|---|---|---|---|
| Project URL (`https://<ref>.supabase.co`) | Connect button, or Settings → API | No | Flutter client, FastAPI |
| `anon` / publishable key | Settings → API | No — designed to be public | Flutter client (currently unused; see below) |
| `service_role` key | Settings → API | **Yes — bypasses all RLS** | FastAPI backend only |
| Database password | Settings → Database → *Reset database password* | **Yes** | psql, direct SQL access |
| Session pooler connection string | Connect → Session pooler | **Yes** (contains the password) | FastAPI, psql |

### Which connection string

Use the **session pooler** — `aws-<region>.pooler.supabase.com:5432`.
The direct host `db.<ref>.supabase.co` is IPv6-only and fails on many
networks and hosting providers. Note the pooler username is
`postgres.<project-ref>`, not plain `postgres`; copy the string verbatim from
the Connect panel and only substitute the password.

If your password contains `@ : / ? #`, URL-encode it or the URI will parse
wrong.

### Where secrets belong

Put them in `server/.env`, which is gitignored. `server/.env.example` lists
the variable names with no values — copy it:

```bash
cp .env.example .env    # then fill in from the dashboard
```

Never commit `.env`. Never paste a `service_role` key into a chat, an issue,
or a screenshot.

## 4. Security posture — read before "fixing" a warning

Firebase Auth remains the identity provider. **Supabase Auth is not used.**
`users.id` *is* the Firebase UID, and the backend verifies the Firebase ID
token on every request.

Because of that, **RLS is enabled on every table with zero policies.**
`service_role` (FastAPI) bypasses RLS and enforces per-user access in
application code; the `anon` key therefore reads nothing at all, even if it
leaks out of the Flutter app.

Supabase's linter reports `rls_enabled_no_policy` (INFO) on every table as a
result. **That is the design working, not a bug.** Do not add permissive
policies to silence it — that would make the whole database world-readable
to anyone holding the `anon` key. If we ever move to Supabase Auth, replace
this with `auth.uid()`-based policies.

## 5. What is in the database

13 application/reference tables + 8 enum types. The schema follows
`db_plan.md` §5 strictly — columns present only in `db schema 2.pdf` are not
carried, and there is no `shops` table (thesis §3.5 describes one; §5 does
not define it, so the step-0 shop-name fast path is not implemented).

### Reference data — feeds the categorization pipeline

| Table | Rows | Source | Pipeline stage |
|---|---|---|---|
| `products` | **5,186 ✓** | the two product files §7 names | 1 exact, 2 fuzzy |
| `merchants` | **47 ✓** | `merchants.json` | 0 shop context, 3 brand lookup |
| `brands` | **189 ✓** | `test/mycents-data/brand_db/brands.json` | 0 shop context, 3 brand lookup |
| `keywords` | **2,313 ✓** | `test/mycents-data/keyword_db/keywords.json` + `seed/keywords_gap_fill.json` | 4 keyword match |

**All stages now have data.** An earlier revision of this file recorded
`brands` and `keywords` as "empty by design" because their seed source lives
in `test/mycents-data`, outside the server repo. That folder is present in the
wider capstone working tree, so `seed/build_categorization_seed.py` reads it
from there via `--data-root`.

Stage 4 (keywords) is the pipeline's biggest contributor by a wide margin —
it resolves ~39% of real gold items on its own, against ~2.5% for the 5,184
scraped products. Receipts print short POS names while the catalog holds full
e-commerce titles, so stages 1-2 rarely fire; see `docs/backend_plan.md` §7.

`products` breakdown: 7-Eleven 3,934 · Makro 861 · Big C 240 ·
Watsons 149. By category: Food & Dining 1,775 · Shopping 1,548 ·
Health & Wellness 1,125 · Groceries 627 · Education 109.

### Application tables — empty, waiting on the backend

`users`, `friendships`, `receipts`, `receipt_images`, `expense_items`,
`rag_insights`, `bill_splits`, `assignments`, `notifications` — empty until
real users sign in, but all of them are now written by the running backend.

There is also one **view**, `user_expense_lines` (migration 0006), which is
what history and analytics read. It nets accepted bill-split shares out of
the payer and into the assignee. Query it rather than `expense_items`.

Note `assignments` replaces the old ERD's `bill_split_members` +
`bill_split_items`, and carries no payment columns. See `HANDOVER.md` §4.

## 6. The one gotcha that will cost you an hour

`pg_trgm` lives in Supabase's `extensions` schema, not `public`. So
`similarity()` and the `%` operator **do not resolve** on a plain connection,
and stage-2 fuzzy matching fails with:

```
function similarity(text, unknown) does not exist
```

Fix it once per connection, not per query:

```python
# asyncpg / SQLAlchemy
connect_args={"server_settings": {"search_path": "public,extensions"}}
```

Or schema-qualify: `extensions.similarity(name, $1)`.

## 7. Current state and what's left

**The reference data is loaded.** `products` (5,184) and `merchants` (47)
are in, the schema conforms strictly to §5, and `set_updated_at` is hardened
against search_path hijacking. Verified against the live database: row counts
per source, `subcategory` null on all 5,184 (§7 step 2), and both working
pipeline stages — stage-1 exact match hits, stage-2 fuzzy ranks an
OCR-mangled Thai name correctly at 0.804 similarity.

`products` was loaded with `server/db/load_products.ps1`, which posts the CSV
to PostgREST in batches. Re-run it with `-Truncate` to reload. The
`products_import` staging table that the dashboard-upload path needed has been
dropped.

**Reference data is complete.** `brands` (189) and `keywords` (2,313) are
loaded, so every pipeline stage has something to match against. Load them with
`seed/load_categorization_seed.sql` after running
`seed/build_categorization_seed.py`.

Run `server/db/verify_install.sql` any time to re-check — 14 checks including
a live Thai fuzzy-match smoke test.

## 8. Free plan limits

500 MB database · 1 GB storage · 5 GB egress · max 2 active projects ·
**the project pauses after 1 week of inactivity.**

Our data is a few MB, so the pause is the only limit that matters. A paused
project needs a manual restore and takes a minute or two to come back — so
open the dashboard at least weekly, and **definitely the day before any demo
or committee presentation.**


## Subcategories (migration 0008)

`products.subcategory` is populated for **1,252 of 5,186** rows (24.1%), from each retailer's own taxonomy. 7-Eleven's 3,934 rows are NULL because that scrape carries no subcategory signal — see `HANDOVER.md` §11. Regenerate the mapping with `seed/build_subcategory_seed.py`.


## Migration 0009 — assignee categories

`assignments` carries nullable `category` / `subcategory`, and
`user_expense_lines` prefers them over the payer's on a share line
(`coalesce(a.category, ei.category)`). NULL means inherit, so existing rows
were unaffected. An assignee may set their own category; name, price and date
stay the payer's. See `HANDOVER.md` §12.


## Migrations 0010-0011 — overlap flags and keyword subcategories

`expense_items.is_duplicate_suspect` marks a line a multi-photo capture may
have doubled where the prices disagree, so the review screen can point at it
instead of asking the user to re-read the whole receipt (`HANDOVER.md` §14).

`keywords.subcategory` lets a stage-4 match name a subcategory, populated from
`seed/keyword_subcategories.json` for the 220 curated keywords only — the 2,087
google-taxonomy rows stay NULL by design (`HANDOVER.md` §15).

Together with a per-category subcategory classifier and a fix to
`merchants.type` (a slug, never a subcategory), subcategory coverage on real
scanned items went 53% -> 79%.

