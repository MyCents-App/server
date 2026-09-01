-- =====================================================================
-- MyCents — initial schema (Supabase / PostgreSQL 15+)
-- =====================================================================
-- Implements server/docs/db_plan.md §5 "Reconciled schema", unioned with
-- the fields that exist only in `db schema 2.pdf`. Where the two disagree,
-- db_plan.md §5 wins; PDF-only fields are carried as NULLable columns.
--
-- Deliberate departures from `db schema 2.pdf`, all documented in db_plan.md:
--   * bill_split_members + bill_split_items  ->  one `assignments` table,
--     one row per (item, assignee), so an item can be shared by N people.   (§3.3)
--   * amount_owed / amount_paid / settled_at DROPPED — MyCents is
--     "visibility only, no payments".                                        (§3.4)
--   * receipt_images added (multi-photo long receipts).                      (§3.1)
--   * expense_items.subcategory added.                                       (§3.2)
--   * notifications carry denormalized merchant/item/amount.                 (§3.5)
--   * merchants added (Transport/Bills/Entertainment have no retail SKU).    (§4)
--   * products.confidence DROPPED — confidence is a pipeline-stage concept,
--     not a property of reference data.                                      (§4)
--
-- Departures from the PDF's *types* (not covered by db_plan, chosen here):
--   * `varchar` surrogate keys      -> uuid (users.id stays text: Firebase UID)
--   * `float` money                 -> numeric(12,2)   (float sums drift)
--   * free-text status/category     -> real enums
--   * rag_insights.context_json     -> jsonb  (was `text`)
--   * expense_items.quantity ADDED  -> nullable; the extraction step produces
--     it (backend_plan.md §2 `Item.quantity`) and neither the PDF nor §5 has it.
--   * notifications.related_friendship_id kept from the PDF's ref_friendship_id
--     — §5 dropped it, but friendRequest notifications need it.
--
-- Enum value spelling follows db_plan.md §5 / the Flutter enums verbatim
-- (e.g. 'rejectedOnce', not 'rejected_once') so no mapping layer is needed
-- between Dart, FastAPI and Postgres.
--
-- Auth: Firebase Auth stays the identity provider. users.id IS the Firebase
-- UID. Supabase Auth is NOT used, so there is no auth.users FK and RLS
-- cannot key off auth.uid(). RLS is enabled with NO policies: the FastAPI
-- backend connects as service_role (which bypasses RLS) and enforces
-- per-user access itself; the anon key therefore reads nothing even if it
-- leaks out of the Flutter client.
-- =====================================================================

begin;

-- ---------------------------------------------------------------------
-- Extensions
-- ---------------------------------------------------------------------
-- Only pg_trgm is required (pipeline stage 2, fuzzy match). gen_random_uuid()
-- is core in PostgreSQL 13+, so pgcrypto is not needed.
--
-- Supabase installs extensions into the `extensions` schema rather than
-- `public`. `if not exists` makes this a no-op wherever pg_trgm already
-- lives, and the search_path below covers both layouts so `gin_trgm_ops`
-- resolves either way. Without this, the trigram index DDL fails on
-- Supabase with "operator class gin_trgm_ops does not exist".
create schema if not exists extensions;
create extension if not exists pg_trgm with schema extensions;
set search_path = public, extensions;

-- ---------------------------------------------------------------------
-- Enums
-- ---------------------------------------------------------------------

-- The 8 fixed top-level categories. Education is included: the 7-Eleven
-- scrape has 109 real Education items (stationery/school goods), so
-- db_plan.md §4's "Education has no retail products" is out of date.
create type expense_category as enum (
  'Food & Dining',
  'Transport',
  'Shopping',
  'Bills',
  'Health & Wellness',
  'Groceries',
  'Entertainment',
  'Education'
);

create type receipt_status as enum (
  'capturing',
  'extracting',
  'extraction_review',
  'categorizing',
  'categorization_review',
  'confirmed'
);

create type receipt_mode as enum ('short', 'long');

create type friendship_status as enum ('pending', 'accepted', 'declined');

create type split_status as enum ('draft', 'pending', 'settled');

-- The 2-round accept/reject exchange from backend_plan.md §5.
create type response_status as enum (
  'pending',
  'accepted',
  'rejectedOnce',
  'insisted',
  'rejectedTwice'
);

-- 8 values, per db_plan.md §3.6.
create type notification_type as enum (
  'splitCreated',
  'splitAccepted',
  'splitRejected',
  'splitRejectedOnce',
  'splitInsisted',
  'splitUnresolved',
  'splitSettled',
  'friendRequest'
);

-- Provenance of a reference-data row.
create type data_source as enum (
  'makro-pro',
  'bigc',
  'watsons-th',
  '7-eleven-allonline',
  'curated',
  'manual',
  'user_added'
);

-- ---------------------------------------------------------------------
-- updated_at trigger
-- ---------------------------------------------------------------------
-- search_path is pinned: Supabase's linter (0011_function_search_path_mutable)
-- flags mutable-search_path functions because a caller can put a malicious
-- schema earlier in their path. This function only touches NEW and now().
create or replace function set_updated_at()
returns trigger
language plpgsql
security invoker
set search_path = pg_catalog
as $$
begin
  new.updated_at := now();
  return new;
end;
$$;

-- =====================================================================
-- User-generated application data
-- =====================================================================

create table users (
  id             text primary key,                -- Firebase UID (28 chars), not a uuid
  email          text not null,                    -- addressable identity for friend lookup
  display_name   text,
  avatar_url     text,
  currency       text not null default 'THB',
  monthly_budget numeric(12,2) check (monthly_budget is null or monthly_budget >= 0),
  created_at     timestamptz not null default now(),
  updated_at     timestamptz not null default now()
);

comment on table users is 'One row per authenticated user. id is the Firebase UID — Supabase Auth is not used.';

-- Case-insensitive uniqueness without depending on the citext extension,
-- which Supabase installs outside `public`.
create unique index users_email_lower_uniq on users (lower(email));

create trigger users_set_updated_at
  before update on users
  for each row execute function set_updated_at();


create table friendships (
  id           uuid primary key default gen_random_uuid(),
  requester_id text not null references users(id) on delete cascade,
  addressee_id text not null references users(id) on delete cascade,
  status       friendship_status not null default 'pending',
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now(),
  constraint friendships_not_self check (requester_id <> addressee_id),
  constraint friendships_unique_pair unique (requester_id, addressee_id)
);

comment on table friendships is
  'Directed rows (requester -> addressee). Friending is a convenience shortcut, '
  'not a gate on sharing: an item may be assigned to a non-friend resolved by '
  'email, with no friendships row (backend_plan.md §2).';

create index friendships_addressee_idx on friendships (addressee_id, status);

create trigger friendships_set_updated_at
  before update on friendships
  for each row execute function set_updated_at();


create table receipts (
  id           uuid primary key default gen_random_uuid(),
  user_id      text not null references users(id) on delete cascade,
  shop_name    text,
  receipt_date date,
  total_amount numeric(12,2) check (total_amount is null or total_amount >= 0),
  currency     text not null default 'THB',
  ocr_engine   text,
  ocr_raw_text text,          -- PDF-only field; per-image text lives on receipt_images
  status       receipt_status not null default 'capturing',
  mode         receipt_mode   not null default 'short',
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now()
);

comment on column receipts.ocr_raw_text is
  'Kept from db schema 2.pdf for compatibility. Prefer receipt_images.ocr_raw_text '
  '(per-image) — db_plan.md §5 moved OCR text there so long receipts keep page provenance.';

create index receipts_user_date_idx on receipts (user_id, receipt_date desc);
create index receipts_user_status_idx on receipts (user_id, status);

create trigger receipts_set_updated_at
  before update on receipts
  for each row execute function set_updated_at();


create table receipt_images (
  id             uuid primary key default gen_random_uuid(),
  receipt_id     uuid not null references receipts(id) on delete cascade,
  sequence_index int  not null check (sequence_index >= 0),
  storage_url    text,
  ocr_raw_text   text,
  created_at     timestamptz not null default now(),
  constraint receipt_images_unique_seq unique (receipt_id, sequence_index)
);

comment on table receipt_images is
  'One row per captured photo. sequence_index is capture order and must not be '
  'reshuffled — extraction concatenates per-image OCR text in this order so an '
  'item split across a page break can be rejoined (backend_plan.md §4).';


create table expense_items (
  id                  uuid primary key default gen_random_uuid(),
  user_id             text not null references users(id) on delete cascade,
  receipt_id          uuid references receipts(id) on delete cascade,  -- null for manual entries
  name                text not null,
  quantity            numeric(10,3) check (quantity is null or quantity > 0),
  price               numeric(12,2) not null,      -- line total
  currency            text not null default 'THB',
  category            expense_category not null,
  subcategory         text,
  pipeline_step       smallint check (pipeline_step between 0 and 6),
  pipeline_confidence numeric(5,4) check (pipeline_confidence between 0 and 1),
  matched_on          text,
  is_manual           boolean not null default false,
  is_user_corrected   boolean not null default false,
  expense_date        date,
  created_at          timestamptz not null default now()
);

comment on column expense_items.pipeline_step is
  '0 = shop-name fast path, 1 = product exact, 2 = fuzzy, 3 = brand, '
  '4 = keyword, 5 = ML (RandomForest), 6 = manual review.';
comment on column expense_items.subcategory is
  'Free text rather than an enum — the subcategory lists live in the Flutter '
  'models/category.dart and are still in flux.';

create index expense_items_user_date_idx     on expense_items (user_id, expense_date desc);
create index expense_items_receipt_idx       on expense_items (receipt_id);
create index expense_items_user_category_idx on expense_items (user_id, category);
-- drives the "Needs Your Input" section of the review screen
create index expense_items_needs_review_idx  on expense_items (user_id)
  where pipeline_step = 6 or pipeline_confidence < 0.70;


create table rag_insights (
  id           uuid primary key default gen_random_uuid(),
  user_id      text not null references users(id) on delete cascade,
  period_type  text,
  period_start date,
  period_end   date,
  insight_text text,
  context_json jsonb,
  created_at   timestamptz not null default now(),
  constraint rag_insights_period_order check (
    period_start is null or period_end is null or period_start <= period_end
  )
);

comment on table rag_insights is
  'Cached RAG output per user+period so the same period is not re-generated '
  'against the Gemini API (thesis §3.5).';

create index rag_insights_user_period_idx
  on rag_insights (user_id, period_type, period_start desc);


create table bill_splits (
  id           uuid primary key default gen_random_uuid(),
  receipt_id   uuid references receipts(id) on delete cascade,
  created_by   text not null references users(id) on delete cascade,
  title        text,                    -- PDF-only
  total_amount numeric(12,2),
  currency     text not null default 'THB',
  split_method text,                    -- PDF-only
  status       split_status not null default 'draft',
  due_date     date,                    -- PDF-only
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now()
);

create index bill_splits_receipt_idx on bill_splits (receipt_id);
create index bill_splits_creator_idx on bill_splits (created_by, status);

create trigger bill_splits_set_updated_at
  before update on bill_splits
  for each row execute function set_updated_at();


create table assignments (
  id               uuid primary key default gen_random_uuid(),
  split_id         uuid not null references bill_splits(id) on delete cascade,
  item_id          uuid references expense_items(id) on delete cascade,
  item_name        text,               -- denormalized for notification detail
  merchant_name    text,               -- denormalized for notification detail
  assignee_user_id text not null references users(id) on delete cascade,
  share_amount     numeric(12,2) not null check (share_amount >= 0),
  response_status  response_status not null default 'pending',
  responded_at     timestamptz,
  insisted_at      timestamptz,
  created_at       timestamptz not null default now(),
  constraint assignments_unique_share unique (split_id, item_id, assignee_user_id)
);

comment on table assignments is
  'Replaces bill_split_members + bill_split_items. One row per (item, assignee), '
  'so "item 2 — person A & B shared" is two rows against the same item_id '
  '(db_plan.md §3.3). No payment columns by design (§3.4).';

create index assignments_assignee_idx on assignments (assignee_user_id, response_status);
create index assignments_split_idx    on assignments (split_id);


create table notifications (
  id                    uuid primary key default gen_random_uuid(),
  user_id               text not null references users(id) on delete cascade,  -- recipient
  type                  notification_type not null,
  actor_user_id         text references users(id) on delete set null,
  related_receipt_id    uuid references receipts(id)    on delete cascade,
  related_assignment_id uuid references assignments(id) on delete cascade,
  related_friendship_id uuid references friendships(id) on delete cascade,     -- PDF's ref_friendship_id
  title                 text,          -- PDF-only
  body                  text,          -- PDF-only
  merchant_name         text,          -- denormalized
  item_summary          text,          -- denormalized
  amount                numeric(12,2), -- denormalized
  is_read               boolean not null default false,
  created_at            timestamptz not null default now()
);

comment on table notifications is
  'Denormalized on write so the tappable detail view is a single read and does '
  'not change if the underlying assignment is later edited (db_plan.md §3.5).';

create index notifications_user_unread_idx on notifications (user_id, created_at desc)
  where is_read = false;
create index notifications_user_idx on notifications (user_id, created_at desc);

-- =====================================================================
-- Reference / categorization data (pipeline stages 0-4)
-- =====================================================================

create table products (
  id          uuid primary key default gen_random_uuid(),
  name        text not null,              -- Thai name: what OCR actually reads
  name_alt    text,                       -- English name, optional
  brand       text,
  category    expense_category not null,
  subcategory text,                       -- null until backfilled (db_plan.md §7)
  price_thb   numeric(12,2),
  source      data_source not null,
  product_ref text,                       -- retailer's own product id / barcode
  url         text,
  created_at  timestamptz not null default now()
);

comment on table products is
  'Stage 1 (exact) and stage 2 (fuzzy) lookup table. Normalized from the real '
  'scrapes in db-data/ per db_plan.md §4 target shape: name_th -> name, '
  'name_en -> name_alt, product_id -> product_ref, no confidence column.';

-- stage 1: exact match, case-insensitive
create index products_name_lower_idx on products (lower(name));
create index products_name_alt_lower_idx on products (lower(name_alt));
-- stage 2: trigram fuzzy match (OCR typo tolerance)
create index products_name_trgm_idx on products using gin (name gin_trgm_ops);
create index products_brand_lower_idx on products (lower(brand));
create index products_category_idx on products (category);
-- same retailer SKU should not be imported twice
create unique index products_source_ref_uniq on products (source, product_ref)
  where product_ref is not null;


create table brands (
  id          uuid primary key default gen_random_uuid(),
  name        text not null,
  category    expense_category not null,
  subcategory text,
  aliases     text[] not null default '{}',
  source      data_source not null default 'manual',
  created_at  timestamptz not null default now()
);

comment on table brands is
  'Stage 3 (brand lookup). Seeded by aggregating distinct products.brand -> '
  'dominant category, since the hand-curated test/mycents-data/brand_db is not '
  'in this repo.';

create unique index brands_name_lower_uniq on brands (lower(name));
create index brands_name_trgm_idx on brands using gin (name gin_trgm_ops);
create index brands_aliases_idx on brands using gin (aliases);


create table keywords (
  id                uuid primary key default gen_random_uuid(),
  keyword           text not null,
  category          expense_category not null,
  confidence_weight numeric(4,3) check (confidence_weight is null
                                        or confidence_weight between 0 and 1),
  source            data_source not null default 'manual',
  language          text,                 -- 'th' | 'en'
  created_at        timestamptz not null default now()
);

comment on table keywords is
  'Stage 4 (keyword match). Created empty — the curated keyword_db lives in '
  'test/mycents-data and is not in this repo.';

create unique index keywords_keyword_category_uniq on keywords (lower(keyword), category);


create table merchants (
  id         uuid primary key default gen_random_uuid(),
  name_en    text not null,
  name_th    text,
  category   expense_category not null,
  type       text,                        -- ride-hailing | public-transit | utility | ...
  keywords   text[] not null default '{}',
  source     data_source not null default 'curated',
  created_at timestamptz not null default now()
);

comment on table merchants is
  'Reference data for the service categories (Transport/Bills/Entertainment) '
  'that have no retail SKU to match against. Feeds stages 3-4, never stage 1 '
  '(db_plan.md §4).';

create unique index merchants_name_en_lower_uniq on merchants (lower(name_en));
create index merchants_keywords_idx on merchants using gin (keywords);
create index merchants_category_idx on merchants (category);


create table shops (
  id               uuid primary key default gen_random_uuid(),
  name             text not null,
  name_th          text,
  aliases          text[] not null default '{}',
  default_category expense_category not null,
  source           data_source not null default 'curated',
  created_at       timestamptz not null default now()
);

comment on table shops is
  'Maps a receipt header / shop name to a default category. Drives the step-0 '
  'shop-name fast path and the step-6 shop-name fallback described in thesis '
  '§3.5. Present in neither db schema 2.pdf nor db_plan.md §5 — added here so '
  'the schema matches the report.';

create unique index shops_name_lower_uniq on shops (lower(name));
create index shops_aliases_idx on shops using gin (aliases);
create index shops_name_trgm_idx on shops using gin (name gin_trgm_ops);

-- =====================================================================
-- Row Level Security
-- =====================================================================
-- Enabled everywhere with NO policies. The FastAPI backend uses the
-- service_role key, which bypasses RLS; the anon/authenticated keys get
-- nothing. If Supabase Auth is ever adopted, add auth.uid()-based policies
-- here instead of disabling RLS.

alter table users          enable row level security;
alter table friendships    enable row level security;
alter table receipts       enable row level security;
alter table receipt_images enable row level security;
alter table expense_items  enable row level security;
alter table rag_insights   enable row level security;
alter table bill_splits    enable row level security;
alter table assignments    enable row level security;
alter table notifications  enable row level security;
alter table products       enable row level security;
alter table brands         enable row level security;
alter table keywords       enable row level security;
alter table merchants      enable row level security;
alter table shops          enable row level security;

commit;
