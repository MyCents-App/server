# MyCents Backend Implementation Plan

Status: **built.** `server/` now holds a running FastAPI service against
Supabase Postgres — 37 endpoints covering auth, the scan pipeline,
categorization, history, analytics, bill splitting and notifications.

This document was written before any of it existed, as a plan. It has been
updated in place where reality diverged; the sections below carry the
decisions as actually implemented, and every deviation from the original
sketch is called out inline as **RESOLVED** or **SUPERSEDED** rather than
quietly rewritten, so the reasoning stays auditable for the report.

### What is NOT built

- ~~**FCM push** (§6)~~ — **built 23 Oct 2026**; see §6.
- **RAG insight endpoint.** Needs an LLM key and a decision about the
  advisor's "no API in production" rule.
- ~~**Stage 5 (ML classifier)** remains a stub~~ — **built 7 Sep 2026.** A
  character n-gram Naive Bayes over `products` + `keywords`, which already
  carried categories. Lifted coverage 55.3% → 68.4% on the gold corpus at
  unchanged precision. See `db/HANDOVER.md` §11.
- ~~The Flutter `RestApiRepository`.~~ **Built**, and the app runs against the
  real services on a physical device.

### Identity: email is the address, display name is the label

**RESOLVED.** `users.email` is the unique, addressable identity — the one
string another person can use to find you in order to share an expense. It is
the account's de-facto username.

`users.display_name` is a separate, freely editable label shown in the UI
(set via `PATCH /api/v1/me`). It is **never** used to resolve anybody: it is
not unique, it is not searched, and changing it cannot affect who can share
with whom.

Lookup is therefore **exact-match on email only** — never a partial match and
never a name search. A directory that answered prefixes or display names
would let any account enumerate the user base, and the only question sharing
actually needs answered is "does this address have an account?".

---

## 1. Decisions made so far

- **Auth**: Firebase Auth, using `google_sign_in` + `firebase_auth` on the
  Flutter side. Backend verifies the Firebase ID token on every request via
  the Firebase Admin SDK (`firebase-admin` Python package) — no separate
  session/JWT system needed, Firebase's token *is* the session.
  - Bonus: this also gives us Firebase Cloud Messaging (FCM) for push
    notifications for free, using the same Firebase project — needed for the
    shared-expense accept/reject notification flow (§5).
  - Scope note: confirm with the user whether iOS is in scope for the demo or
    Android/web only — determines which OAuth client IDs need registering in
    Google Cloud Console (Firebase project settings → Authentication →
    Sign-in method → Google, plus platform-specific `google-services.json` /
    `GoogleService-Info.plist`).
- **API framework**: FastAPI (already the direction implied by `server/app`
  scaffold and by `test/backend`, which is the working prototype to port
  logic from — see §7).
- **Database**: **RESOLVED — single Postgres, hosted on Supabase**
  (candidate B below). Chosen for `pg_trgm` fuzzy matching in the database,
  foreign keys and real enums for the split state machine, and one store
  instead of two. Firebase Auth is unchanged and Supabase Auth is not used;
  `users.id` IS the Firebase UID. Full reasoning and the report sections this
  invalidates are in `../db/HANDOVER.md` §2.

---

## 2. Database design (proposal)

> **See `db_plan.md`** (same folder) for the full cross-check of this section
> against the two pre-existing ER diagrams at the repo root
> (`db schema.pdf`/`db schema 2.pdf`) and the real scraped product data in
> `web_fetch/` — it supersedes the entity list below with a reconciled
> schema and flags a few real conflicts (e.g. the old ERDs model payment
> settlement, which contradicts the "visibility only, no payments" spec).

### Candidate A — as originally documented (`test/ARCHITECTURE.md` §6)
- **MongoDB**: Product DB, Brand DB, Keyword DB (the three categorization
  reference datasets, currently flat JSON files under
  `test/mycents-data/{product_db,brand_db,keyword_db}/`). Good fit — these are
  schema-light, lookup-heavy, and already shaped as JSON documents.
- **Firestore**: Users, Receipts, Items, Splits/Assignments, Notifications,
  Friends. Good fit given Firebase Auth is already in use (same project,
  no extra infra), and Firestore's real-time listeners are a natural match
  for the notification/accept-reject flow (client can subscribe instead of
  polling).

### Candidate B — single Postgres
- Simpler for a capstone demo: one database, relational integrity for
  splits/assignments (foreign keys instead of app-level consistency), category
  DBs become seeded tables instead of JSON files loaded at startup.
- Loses Firestore's free real-time push to clients; would need to rely on FCM
  push notifications alone (already needed anyway per §5) plus a manual
  refresh/poll on the notifications screen.

**Recommendation**: revisit once the mock-data app flow is stable. If the
notification/accept-reject state machine (§5) turns out to need strict
transactional guarantees (e.g. "only one of original-user / assignee can be
mutating an assignment's status at a time"), Postgres transactions make that
easier to reason about than Firestore transactions across collections. If
real-time UI updates matter more than transactional strictness, Firestore
wins. Either way, keep the category-DB lookups (Product/Brand/Keyword) as a
separable concern — they're read-heavy/write-rare and can live in whichever
store is more convenient to seed and fuzzy-query (Mongo's text search or
Postgres `pg_trgm` both work).

### Core entities (store-agnostic — applies to either candidate)

```
User
  id (= Firebase UID)
  email                 -- unique addressable identity; the de-facto username.
                        -- The ONLY field that resolves a person for sharing.
  display_name          -- editable label shown in the UI. Not unique, never
                        -- searched, never resolves anybody. (Called
                        -- `username` in an earlier draft of this doc.)
  profile_photo_url
  created_at

Friendship
  user_id
  friend_user_id
  created_at
  -- undirected in practice but store as two rows (or one row + a query that
  -- checks both directions) so "my friends list" is a simple query either way.
  -- RESOLVED: friending is NOT a gate on sharing. An assignee is resolved by
  -- exact email lookup and no Friendship row is required or implicitly
  -- created; friendships are only a shortlist to pick from next time. The
  -- Flutter mock's "search by name or email" is narrowed to EMAIL ONLY —
  -- display names are not unique and are not searchable, so they can never
  -- resolve a person. See "Identity" at the top of this document.

Receipt
  id
  owner_user_id
  merchant_name
  purchase_datetime
  currency
  receipt_total
  mode                  -- "short" | "long"  (from the capture flow)
  status                -- "capturing" | "extracting" | "extraction_review"
                         -- | "categorizing" | "categorization_review" | "confirmed"
  created_at
  updated_at

ReceiptImage
  id
  receipt_id
  storage_url            -- uploaded image, e.g. Firebase Storage / S3
  sequence_index          -- order within the receipt (page 1, 2, 3...)
  ocr_raw_text            -- per-image OCR output, kept for debugging/re-extraction
  created_at

Item
  id
  receipt_id
  name
  quantity
  unit_price
  line_total
  category_top            -- one of the 8 fixed top-level categories
  category_sub             -- subcategory string, defaults to "Other"
  categorization_method    -- "exact_match" | "fuzzy_match" | "brand_match"
                            -- | "keyword_match" | "ml" | "manual"
  categorization_confidence
  needs_review              -- bool, drives the "Needs Your Input" section
  source_image_ids          -- which ReceiptImage row(s) this line came from
                             -- (a merged/deduped item may span >1 image)

Split
  id
  receipt_id
  created_by_user_id
  status                  -- "draft" | "pending" | "settled"
  created_at

Assignment
  id
  split_id
  item_id
  assignee_user_id
  share_amount
  response_status          -- see state machine, §5 — needs more states than
                            -- the current mock enum {pending, accepted, rejected}
  responded_at
  insisted_at               -- timestamp of the "I'm confident, ask again" action
  final_status               -- "accepted" | "unresolved" (set once the
                              -- 2-round exchange in §5 terminates)

Notification
  id
  recipient_user_id
  type                    -- see §5 for the expanded type list
  related_receipt_id
  related_assignment_id
  actor_user_id             -- who triggered it (for "from Alice" display)
  payload                   -- denormalized snapshot: merchant name, item
                             -- name(s), amount, so the notification detail
                             -- view doesn't need extra joins if the underlying
                             -- assignment later changes
  is_read
  created_at
```

---

## 3. API surface (as built)

37 endpoints. Every one below `/api/v1` requires a Firebase ID token in
`Authorization: Bearer <token>`; `/health` and `/health/ready` do not, so a
container orchestrator can use them.

Field names are camelCase on the wire to match the Flutter models.

```
Identity
  GET    /api/v1/me                         verify token, upsert the user, return profile
  PATCH  /api/v1/me                         displayName / avatarUrl / monthlyBudget

Scan pipeline  (engine -> app -> here)
  POST   /api/v1/receipts/categorize        the user-confirmed extraction draft;
                                            runs the 6-stage pipeline, persists the
                                            receipt as 'categorization_review'
  GET    /api/v1/receipts/{id}
  PATCH  /api/v1/receipts/{id}/items/{iid}  user override on the review screen
  POST   /api/v1/receipts/{id}/confirm      -> 'confirmed'; runs the learning loop

Reference
  GET    /api/v1/categories                 the 8 fixed categories
  GET    /api/v1/categorization/stats       what the stage 3-4 cache holds

History & manual entry
  GET    /api/v1/expenses                   dateFrom/dateTo/category/search/limit/offset
  POST   /api/v1/expenses                   manual entry
  PATCH  /api/v1/expenses/{id}             also accepts a SHARE's line id:
                                            the assignee sets their own
                                            category (0009). Name/price/date
                                            on a share are 422 — they belong
                                            to whoever paid
  DELETE /api/v1/expenses/{id}
  GET    /api/v1/receipts                   receipt-level history

Analytics
  GET    /api/v1/analytics/by-category      donut, with each slice's share
  GET    /api/v1/analytics/by-subcategory   drill-down
  GET    /api/v1/analytics/trend            daily, zero-filled
  GET    /api/v1/analytics/summary          period total + vs previous period

Splits
  POST   /api/v1/splits                     share items from a CONFIRMED receipt
  GET    /api/v1/splits/{id}
  GET    /api/v1/splits/shared-with-me
  GET    /api/v1/receipts/{id}/split
  PATCH  /api/v1/splits/{id}/assignments/{aid}/respond    accept | reject
  PATCH  /api/v1/splits/{id}/assignments/{aid}/insist     owner only
  PATCH  /api/v1/splits/{id}/assignments/{aid}/reassign   owner only
  PATCH  /api/v1/splits/{id}/assignments/{aid}/discard    owner only; the
                                            share counts for nobody (0007)
  PATCH  /api/v1/splits/{id}/assignments/{aid}/amount     owner only; changes
                                            the share and re-opens the ask
  GET    /api/v1/assignments/{aid}          one assignment, for EITHER party.
                                            /splits/shared-with-me is
                                            assignee-only and so is empty for
                                            the person who created the share

Notifications
  GET    /api/v1/notifications              unreadOnly / limit / offset
  GET    /api/v1/notifications/unread-count
  PATCH  /api/v1/notifications/{id}/read
  POST   /api/v1/notifications/read-all

Friends
  GET    /api/v1/friends
  POST   /api/v1/friends                    add by email
  DELETE /api/v1/friends/{id}
  GET    /api/v1/users/search?email=...     EXACT email match only
```

Differences from the original proposal, and why:

- **No `POST /api/v1/products`.** The learning loop is not a separate call:
  `POST /receipts/{id}/confirm` writes every user-corrected item back to
  `products` as `source='user_added'` inside the confirm transaction. One
  round trip, and it cannot be forgotten by a client.
- **No `PATCH /receipts/{id}/extraction`.** The extraction draft lives in the
  app until the user confirms it; the server first sees it at `/categorize`.
  Nothing is persisted for a scan the user abandons.
- **`/users/search` takes an exact email**, not a free-text query. See
  "Identity" at the top.

## 4. Multi-photo receipt handling (short vs. long)

- Short mode: exactly one `ReceiptImage`. Straightforward.
- Long mode: 2+ `ReceiptImage` rows, `sequence_index` in capture order.
- Extraction strategy for long receipts (mirrors the dedup/BOGO-consolidation
  logic already written into `test/backend/extractor_prompt.py`, extended
  across images):
  1. Run OCR per image independently (`test/backend/ocr.py`), preserving
     `sequence_index` order.
  2. Concatenate the per-image OCR text in sequence order before handing to
     the extraction LLM, so continuation lines across a page break (e.g. an
     item name is cut off at the bottom of photo 1 and the price appears at
     the top of photo 2) can still be joined correctly — this is why order
     matters and why capture UI must not let images be reordered/shuffled.
  3. Reuse the existing consolidation instruction in the extraction prompt
     (already handles same-name duplicate lines / BOGO within one receipt) —
     it should naturally also catch a repeated header/footer/subtotal line
     that got OCR'd twice because two photos overlapped at the tear point.
     Needs a real test case with an actual multi-page long receipt before
     trusting this blindly; flag as a risk, not a guarantee.
  4. Store which source image(s) contributed to each final `Item` row
     (`source_image_ids`) so a user who spots a wrong item during the
     extraction-confirm step can be shown which original photo to check.

---

## 5. Notification / accept-reject state machine (shared expenses)

This needs more states than the current Flutter mock's
`ResponseStatus {pending, accepted, rejected}`. Proposed state machine per
`Assignment`:

```
pending
  → accepted                                  [terminal, success]
  → rejected_once
       → (original user: "reassign")          → back to pending, new assignee
       → (original user: "insist")            → insisted
insisted
  → accepted                                   [terminal, success]
  → rejected_twice                             [terminal, unresolved]
```

**EXTENDED (migration `0007`).** A third outcome exists: `discarded`, meaning
the share belongs to nobody.

```
rejectedOnce | rejectedTwice
  → (owner: "discard")                         → discarded  [terminal]
```

Reachable two ways: the owner writing off a share after a rejection, or a
share created for **"No one"** because the other party has no MyCents account
(such a row is born `discarded`, with a null `assignee_user_id`). NOT
reachable from `pending` — the assignee has not answered yet, and writing it
off then turns a question into an assertion.

`rejectedTwice` is consequently **no longer terminal**. `TERMINAL` was doing
two jobs — "nothing can ever change this" and "the split rolls up as settled" —
which coincided only until the owner could act on a twice-rejected row. They
are now `TERMINAL` = {accepted, discarded} and `EXCHANGE_CLOSED` = those plus
`rejectedTwice`, the latter driving the settled roll-up. See
`app/services/splits/state.py`.

An amount can also be corrected (`PATCH .../amount`), which returns the row to
`pending` and re-notifies: declining ฿40 is not declining ฿25. Accepted shares
refuse both discard and amount changes — that money is already in the other
person's history.

**A category is per-person (migration `0009`).** An accepted share carries its
own nullable `category`/`subcategory` on `assignments`, and
`user_expense_lines` reads `coalesce(a.category, ei.category)`. A category is
a budgeting opinion about one person's own money, so the two sides of a share
may disagree — the payer files a group dinner under Food & Dining while the
assignee files their share under Entertainment. NULL means inherit, not copy,
so a later correction by the payer still reaches an assignee who never
expressed an opinion. Name, price and date stay the payer's: they describe the
receipt, and an assignee rewriting them would change another person's records.
Note the id on a share line is the ASSIGNMENT id, which is why
`PATCH /expenses/{id}` has to route it separately.

Notification types needed (extends `NotificationType` in
`app_notification.dart`, currently `{splitCreated, splitAccepted,
splitRejected, splitSettled, friendRequest}`):

- `splitCreated` — to assignee, "Alice shared an item with you from
  7-Eleven ($X)". Tapping expands to the detail view (merchant, item(s),
  amount, from whom) with Accept/Reject actions inline.
- `splitRejectedOnce` — to original user, "Bob didn't accept the item you
  shared". Tapping expands to detail with two actions: **Reassign** (edit who
  it's assigned to — treated as "I made a mistake") or **Insist** ("I'm
  confident, ask again" — treated as "they should double check").
- `splitInsisted` — to assignee, "Alice thinks this is correct — please take
  another look". Same Accept/Reject actions as the original.
- `splitAccepted` — to original user, informational, item now shows as
  settled in their split summary.
- `splitUnresolved` — to original user, informational only, sent after a
  second rejection. No further action possible — matches the "we can't
  resolve that anymore, letting it slip" behavior from the spec. The item
  stays out of both users' confirmed expense histories but remains editable
  on the original receipt (the user can still manually reassign it later from
  the receipt itself, just not through the notification chain anymore).

**SUPERSEDED.** An accepted `Assignment` contributes `share_amount` to the
assignee's expense history **and is deducted from the payer's**. As written
above — added to the assignee without removing it from the payer — a ฿600
dinner shared ฿400/฿200 produces ฿1,000 of spending across the two users.

The rule as implemented (migration `0006`, view `user_expense_lines`):

> An expense is **what a person spent**, not what their card was charged.

    Alice pays ฿600, shares a ฿400 dish with Bob, Bob accepts
      Alice's history   ฿200
      Bob's history     ฿400
      across both       ฿600   — conserved

Three details the sketch did not cover, all decided in `0006`:

- **Only `accepted` transfers.** `pending`, `rejectedOnce` and `insisted` are
  unanswered, so the payer still carries the amount. `rejectedTwice` also
  stays with the payer — see the correction below.
- **Self-assignments are ignored in both directions.** A share the payer
  assigns to themselves records their own portion; counting it would add the
  amount back on top of what they already hold.
- **A fully-shared item drops off the payer's history** rather than showing a
  ฿0.00 row. The split view is where they see it.

The mechanism is still a query, not a copy — `user_expense_lines` is a view
over `expense_items` + `assignments`, so the receipt remains the single
source of truth for the line item, exactly as intended here.

**Correction to the `splitUnresolved` text above:** it says an unresolved item
"stays out of both users' confirmed expense histories". Taken literally the
money vanishes from every total. It stays with the **payer** — they really did
pay, and nobody acknowledged it.

**The receipt itself is never netted.** `GET /api/v1/receipts` and the receipt
detail show the bill as printed, every line, the full ฿600. Only *spending
totals* are netted. Otherwise the receipt screen would disagree with the
paper in the user's hand.

---

## 5b. Multi-page overlap (added 10 Sep 2026)

`POST /receipts/categorize` de-duplicates lines that a multi-photo capture
extracted twice, in `app/services/page_overlap.py`.

The engine already removes overlap by matching repeated OCR **lines** before
it calls the model. On a real two-photo receipt that failed completely: the
two passes read the shared region so differently (one collapsed it into a
run-on line of digit noise) that no two lines matched, and six items were
extracted twice.

Working on the extracted items instead:

- **Multi-page only.** `ocrTexts` has one entry per photo; a single-photo
  receipt has no seam and is never examined. That is what keeps a shopper who
  buys two identical things safe.
- **Positional.** Photos run top to bottom, so a duplicate is the tail of one
  page reappearing as the head of the next: one contiguous run, at least two
  lines, ending at the first line that is not a repeat.
- **Price, then name.** Prices must match to the satang; names are then
  compared with a similarity ratio (0.85, stdlib `difflib`). A price is a
  number the OCR either read or did not; a name it can garble a dozen ways.

The printed total is **reported, not required**. An earlier version deleted
nothing unless the remainder reconciled exactly, which meant a receipt with
one mis-read price kept its duplicates too. Receipts may still not reconcile
afterwards — the same capture drops and mis-reads lines — and that is what the
review screen is for.

## 5c. Backup engine and category suggestions (added 23 Oct 2026)

**Backup engine** — `app/services/vision_backup.py`. When the GPU engine is
unconfigured or cannot answer, `/api/v1/engine/*` is served by DeepSeek V4.1
Flash through OpenRouter, in the engine's own contract (`engine/RECEIPT_API.md`)
so the app cannot tell the difference. `BACKUP_ENGINE=fallback|always|off`,
`OPENROUTER_API_KEY`, `BACKUP_ENGINE_MODEL` in `.env`. One call reads the photo,
judges `is_receipt`, and returns items with category and subcategory; money,
Buddhist-era dates, VAT rows, item and basket discounts and the reconcile check
stay in code. Thinking is disabled (it ran away on a discount-heavy receipt),
photos are EXIF-rotated with Pillow first, output is capped at 4,096 tokens.
~$0.001 per receipt. Sends the photo to a third party, so it is a fallback, not
the production path the thesis describes. Full account: root `HANDOVER.md` §3k.

**Category suggestions** — `categorizedItem.categoryAlternatives` on the
review endpoints: up to two runner-up categories from the stage-5 classifier's
ranking (`classifier.rank()`, `pipeline.alternatives()`), computed on read and
never stored. Offered only at ≥ 0.25 and only among Food & Dining, Groceries,
Shopping and Health & Wellness — the classes with enough training data for
their runner-up scores to mean anything. Scores are not sent.

**One backend taxonomy** — `app/services/categorization/taxonomy.py` mirrors
the app's subcategory lists (including Food & Dining / Meat & seafood since
23 Oct) and is what both of the above validate against. The reference tables
still hold ~540 rows the app's lists do not allow; that is recorded and left
alone by decision (HANDOVER §3k).

## 6. Push notifications (FCM)

**BUILT 23 Oct 2026**, and one decision below went the other way:

- Tokens: migration `0015_device_tokens.sql` — `device_tokens(token PK,
  user_id, platform, updated_at)`. Keyed by the TOKEN, so a second account
  signing in on the same phone takes the row over. `PUT/DELETE
  /api/v1/me/device-token`; the app registers on every sign-in and token
  refresh, and unregisters on sign-out (before the Firebase sign-out, since
  the call is authenticated).
- Send: `app/services/push.py`. `_notify` in `repositories/splits.py` returns
  the notification id onto a list; the caller dispatches AFTER the transaction
  commits, as a background task, so a rollback never announces anything and a
  push failure never fails the request. Dead tokens (`UnregisteredError`) are
  pruned.
- **SUPERSEDED: data-only payload.** It sends a visible `notification`
  payload instead, on Android channel `mycents_default` (created in
  `MainActivity.kt`, IMPORTANCE_HIGH). With data-only, nothing at all appears
  while the app is killed unless a background isolate runs, which Android
  does not guarantee. The cost: the push text is composed server-side
  (`push._text`), duplicating `notificationText` in the app's `mappers.dart` —
  change both together. In the foreground Android draws nothing, so the app
  shows a SnackBar with "View".
- A split shared with one person over several items is ONE notification whose
  `item_summary` names them all ("Coke, Chips and Ice", "… and 2 more").
- **Logged, every one (14 Nov 2026):** `push sent: <type> for <uid> to N
  device(s), M failed`, or `push skipped: <type> for <uid> has no registered
  device`. A user with no device used to be skipped in silence, which looked
  exactly like a push that went out — on device testing, 7 of 10 pushes went
  to an account whose phone had refused the permission prompt. The app now
  also re-registers on every return to the foreground (INTEGRATION.md,
  "Push notifications").

Original sketch, kept for the record:

- Flutter: `firebase_messaging` package, register device token against the
  `User` record on login.
- Backend: on any `Notification` insert, send an FCM push using the token(s)
  on file for `recipient_user_id`. Payload should carry enough to deep-link
  straight to the notification detail screen (notification `id` at minimum).
- Silent/data-only vs. displayed notification: use a data-only payload and let
  the Flutter app render its own notification UI, so tapping it can deep-link
  reliably across app states (foreground/background/terminated) — standard
  FCM guidance, not specific to this app.

---

## 7. Porting the working prototype into `server/`

`test/backend` is a real, working FastAPI service (OCR via Surya, extraction
via Gemini/Groq, 6-step categorization pipeline) but it's a standalone
research/tuning harness, not wired to the Flutter app, and its category DBs
are flat JSON files rather than a real database. When backend work starts:

- Port `test/backend/ocr.py`, `extractor_gemini.py` / `extractor_groq.py`,
  `extractor_prompt.py`, `categorizer.py` into
  `server/app/services/{ocr,extraction,categorization}/` largely as-is — the
  logic is already proven, this is mostly a relocation + wiring into the
  entity model in §2 rather than a rewrite.
  - **Do not port `test/backend/main.py`'s combined
    `/api/pipeline/{engine}/{provider}` endpoint** (OCR → extract →
    categorize as one atomic call) — the new flow needs the extraction and
    categorization steps split with a user-confirm gate between them (see the
    two-step review flow in `App/mycents_app`, being wired against mocks now
    at `extract` → confirm → `categorize` → confirm).
- The categorizer's step 5 (ML classifier / RandomForest) is currently a stub
  (`method="ml_not_implemented"`) — port as-is, still a stub, not a blocker
  for launch since steps 1-4 + manual review (step 6) already produce usable
  results with the learning-loop feedback (`add_product`).

**DONE, with two changes.** The pipeline lives in
`app/services/categorization/` and reads Postgres, not JSON files:

- **Stages 1-2 moved into SQL** (indexed exact match on `lower(name)` /
  `lower(name_alt)`, then `pg_trgm similarity`). The rapidfuzz threshold of
  85 does NOT carry across — trigram similarity is a different metric on a
  different scale. The cutoff was re-derived from the 233 human-verified gold
  item names in `test/overfit-test/dataset` (`scripts/tune_fuzzy_threshold.py`)
  and is 0.40.
- **Stages 3-4 stayed in Python**, loaded from Postgres into memory at
  startup. The Thai-aware `_contains_token` cannot move to SQL cleanly:
  Python's `\b` fails on Thai combining marks, and without that fix NO Thai
  brand or keyword matches at all.

**Subcategories, and where they come from (14 Sep 2026).** Stages 0-3 read one
from `brands`/`products`; stage 4 now reads one from `keywords.subcategory`
(migration 0011, 220 curated rows); and anything still without one falls back
to a per-category Naive Bayes over the same catalogue, gated at 0.99
confidence. The fallback never overwrites a looked-up value — a catalogue row
is a recorded fact, the model is an inference. Coverage on real scanned items
went 53% -> 79%. Also fixed here: `merchants.type` is a slug
(`ride-hailing`), not a subcategory, and was being stored as one.

**Stage 3 matches brands welded to the next word (14 Sep 2026).** A Watsons
till prints `NiveaBodysePdrn3`, and the Latin boundary rule that stops `ais`
matching `raisin` also stopped `nivea` matching there — a whole receipt reached
the user uncategorized. `contains_brand_token` allows a prefix match for brands
only, and only across a case transition, which is what separates
`NiveaBodyse` from `majorette`. See `db/HANDOVER.md` §16.

**A step 0 was added** (`app/services/categorization/shop_context.py`):
categorize from the receipt's `shop_name` when the merchant sells a single
category. Applied LAST, as a fallback for items nothing else resolved, so it
can only add answers rather than overwrite good ones. Gated on a subcategory
allowlist — a KFC receipt is all food, a 7-Eleven receipt is not.

**Measured on the gold corpus**, auto-categorization went 42.6% -> 54.9%
across this work (`scripts/measure_pipeline_coverage.py`). Stage 4 (keywords)
does the bulk of it; the 5,184-product scraped catalog contributes ~2.5%,
because receipts print short POS names (`ยาสีฟันคอลเกตเกลือ`, 19 chars avg)
while the catalog holds full e-commerce titles (48 chars avg). The learning
loop is the mechanism that closes that gap over time.
- Category DBs (`test/mycents-data/{product_db,brand_db,keyword_db}/*.json`)
  become the seed data for whichever store is chosen in §2.

---

## 8. Build order — status

1. ✅ `server/app/core` — config, Firebase Admin init, auth dependency.
2. ✅ `server/app/db` — asyncpg pool. **`search_path=public,extensions` is set
   as a pool-level server setting**; without it `pg_trgm` does not resolve and
   stage-2 fuzzy matching fails (`db/DATABASE.md` §6).
3. ✅ Auth-gated `/me` — proves the Firebase-token-per-request plumbing.
   ✅ Exercised end to end with a real Google sign-in from the app
   (`AUTH_DEV_BYPASS=0`), not only for rejection.
4. ✅ Categorization behind `/receipts/categorize` → `/confirm`. OCR and
   extraction are NOT here — they run in the engine (`engine/`), which the
   app calls directly and whose JSON output it posts to `/categorize`.
   ✅ `RestApiRepository` is written and running on a physical device.
5. ✅ Splits + notifications. ✅ FCM push (§6, 23 Oct 2026).

Migrations `0002`–`0008` were added during this work; each is documented in
`db/migrations/` and all eight apply clean in sequence on an empty database.
**`0007` contains two transactions** — a new enum value cannot be used in the
transaction that creates it — so a replay must not wrap the file in a single
transaction.
