# MyCents Database — Access & Contents

Owner: Jackson · Last updated: 2026-09-01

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

Because of that, **RLS is enabled on all 15 tables with zero policies.**
`service_role` (FastAPI) bypasses RLS and enforces per-user access in
application code; the `anon` key therefore reads nothing at all, even if it
leaks out of the Flutter app.

Supabase's linter reports `rls_enabled_no_policy` (INFO) on every table as a
result. **That is the design working, not a bug.** Do not add permissive
policies to silence it — that would make the whole database world-readable
to anyone holding the `anon` key. If we ever move to Supabase Auth, replace
this with `auth.uid()`-based policies.

## 5. What is in the database

14 application/reference tables + 8 enum types + 48 indexes.

### Reference data — feeds the categorization pipeline

| Table | Rows | Source | Pipeline stage |
|---|---|---|---|
| `products` | 5,184 *(pending upload — see §7)* | `db-data/` scrapes | 1 exact, 2 fuzzy |
| `brands` | 1,143 *(derived from products)* | aggregation | 3 brand lookup |
| `merchants` | **47 ✓ loaded** | `merchants.json` | 3–4 services |
| `shops` | **4 ✓ loaded** | the scraped retailers | 0 fast path, 6 fallback |
| `keywords` | 0 | **no keyword data exists in `db-data/`** | 4 keyword match |

`products` breakdown once loaded: 7-Eleven 3,934 · Makro 861 · Big C 240 ·
Watsons 149. By category: Food & Dining 1,775 · Shopping 1,548 ·
Health & Wellness 1,125 · Groceries 627 · Education 109.

### Application tables — empty, waiting on the backend

`users`, `friendships`, `receipts`, `receipt_images`, `expense_items`,
`rag_insights`, `bill_splits`, `assignments`, `notifications`.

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

**Done:** schema applied (migration `init_mycents_schema`), `merchants` and
`shops` loaded, `set_updated_at` hardened against search_path hijacking.

**Remaining — the products load.** A `products_import` staging table (all
text columns, so the CSV importer can't fail on type coercion) is already
created and waiting:

1. Table Editor → `products_import` → **Insert → Import data from CSV** →
   `server/db/seed/products.csv`
2. SQL Editor → run `server/db/load_products_from_staging.sql`

That script casts staging into `products`, derives all 1,143 `brands`,
refuses to commit if the row counts are wrong, and drops the staging table.

Then run `server/db/verify_install.sql` and check the output — it smoke-tests
all four pipeline stages including Thai fuzzy matching.

## 8. Free plan limits

500 MB database · 1 GB storage · 5 GB egress · max 2 active projects ·
**the project pauses after 1 week of inactivity.**

Our data is a few MB, so the pause is the only limit that matters. A paused
project needs a manual restore and takes a minute or two to come back — so
open the dashboard at least weekly, and **definitely the day before any demo
or committee presentation.**
