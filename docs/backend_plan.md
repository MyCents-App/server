# MyCents Backend Implementation Plan

Status: not started. `server/` is currently an empty scaffold (directories with
`.gitkeep` only). This document is the plan to fill it in, written before any
backend code exists — the Flutter app is being adjusted first to run on mock
data so the UX flow is validated before the real backend is built.

The DB design here is a **proposal, not a commitment** — it's flexible and
should be revisited once the app flow (being built now against mocks) settles.
Notes on where it's likely to change are called out inline.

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
- **Database**: no final decision yet — deferred, per user request. Two
  candidates below; §2 assumes candidate A (documented architecture) but flags
  where candidate B (single Postgres) would differ.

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
  email                 -- unique, used as the addressable identity for friends
  username              -- editable display name, separate from email
  profile_photo_url
  created_at

Friendship
  user_id
  friend_user_id
  created_at
  -- undirected in practice but store as two rows (or one row + a query that
  -- checks both directions) so "my friends list" is a simple query either way.
  -- NOTE: current Flutter mock UI ("Friendship not required — search by name
  -- or email") lets you assign items to a non-friend by email lookup without
  -- a formal add step. Decide whether that stays true for the real backend,
  -- or whether an assignment to a non-friend should implicitly create a
  -- pending friendship / just resolve the user by email without any
  -- Friendship row at all. Leaning toward the latter — friending is a
  -- convenience shortcut for next time, not a gate on sharing.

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

## 3. API surface (proposal)

Mirrors the Flutter repository interface (`App/mycents_app/lib/data/
repository.dart`) — that abstract class is the intended seam; a
`RestApiRepository` implementing it against these endpoints replaces
`MockRepository` without touching UI code.

```
Auth
  (no custom auth endpoints — Firebase ID token in Authorization header,
   verified via middleware on every request below)

Receipts — capture → extract → categorize, two separate confirm steps
  POST   /api/receipts                         create receipt (mode: short|long)
  POST   /api/receipts/{id}/images              upload one page image
  POST   /api/receipts/{id}/extract             run OCR + extraction across all
                                                 uploaded images for this receipt,
                                                 merge/dedup items across images,
                                                 return editable draft (NOT yet
                                                 categorized)
  PATCH  /api/receipts/{id}/extraction          user edits to the draft
                                                 (merchant, items, totals) before
                                                 confirming
  POST   /api/receipts/{id}/categorize          run categorization pipeline on
                                                 the confirmed extraction
  PATCH  /api/receipts/{id}/items/{item_id}     user overrides a category/subcategory
  POST   /api/receipts/{id}/confirm             final confirm, receipt becomes
                                                 part of the user's expense history

Categorization reference data
  GET    /api/categories                        the 8 top-level + subcategories
  POST   /api/products                           manual category feedback,
                                                  writes back to Product DB
                                                  (closes the learning loop, see
                                                  test/backend/categorizer.py)

Friends
  GET    /api/friends
  POST   /api/friends                            add by email
  DELETE /api/friends/{id}
  GET    /api/users/search?email=...              resolve a non-friend by email
                                                    for one-off sharing

Splits
  POST   /api/splits                              create split for a receipt,
                                                    with per-item assignee list(s)
  GET    /api/splits/{id}
  PATCH  /api/splits/{id}/assignments/{aid}/respond   accept | reject
  PATCH  /api/splits/{id}/assignments/{aid}/insist     original user's "I'm
                                                         confident, ask again"
  PATCH  /api/splits/{id}/assignments/{aid}/reassign   original user edits who
                                                         the item is assigned to

Notifications
  GET    /api/notifications
  GET    /api/notifications/{id}                  expanded detail (merchant,
                                                    items, amount, from whom)
  PATCH  /api/notifications/{id}/read
```

---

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

An accepted `Assignment` contributes `share_amount` to the assignee's expense
history (a query joining `Assignment.final_status = accepted` across splits,
not a separate copy of the expense — avoids data duplication and keeps the
original receipt as the single source of truth for the line item).

---

## 6. Push notifications (FCM)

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
- Category DBs (`test/mycents-data/{product_db,brand_db,keyword_db}/*.json`)
  become the seed data for whichever store is chosen in §2.

---

## 8. Suggested build order (once this phase starts)

1. `server/app/core` — config, Firebase Admin SDK init, auth middleware.
2. `server/app/db` — connect to chosen store(s), entity models from §2.
3. Auth-gated user/friend endpoints — smallest slice that proves the
   Firebase-token-per-request plumbing works end to end with the Flutter app.
4. Port OCR/extraction/categorization services (§7) behind the two-step
   `/extract` → `/categorize` endpoints — swap `MockRepository` for
   `RestApiRepository` on the receipt capture flow only.
5. Splits + notifications + FCM (§5, §6) — the most stateful, highest-risk
   piece, tackled last once the simpler flows are proven against a real
   backend.
