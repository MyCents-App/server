# MyCents — Data Description

Measured from the live Supabase database on **7 September 2026**. Every figure
here is a query result, not an estimate; regenerate them all with
`scripts/data_description.py` (see §8).

This document describes **what is in the database and where it came from**. For
how to connect see [`DATABASE.md`](./DATABASE.md); for schema decisions see
[`README.md`](./README.md) and [`HANDOVER.md`](./HANDOVER.md).

---

## 1. At a glance

| Table | Rows | Purpose |
|---|---:|---|
| `products` | 5,186 | Stage 1 exact match, stage 2 fuzzy match |
| `keywords` | 2,313 | Stage 4 keyword match |
| `brands` | 189 | Stage 0 shop context, stage 3 brand lookup |
| `merchants` | 47 | Service providers with no retail SKU |
| `expense_items` | 26 | Live user data |
| `notifications` | 16 | Live user data |
| `assignments` | 10 | Live user data |
| `bill_splits` | 8 | Live user data |
| `receipts` / `receipt_images` | 7 / 7 | Live user data |
| `users` | 3 | Live user data |
| `friendships` | 1 | Live user data |
| `rag_insights` | 0 | Not implemented |

**7,735 rows of reference data** against **71 rows of live user data**. The
reference tables are what the categorisation pipeline matches against; they are
seeded from scrapes and curation, not produced by users — with one exception,
the learning loop, described in §2.4.

---

## 2. Products — 5,186 rows

The catalogue behind pipeline stages 1 (exact match) and 2 (trigram fuzzy
match).

### 2.1 Where the products came from

| Retailer | Products | Share | Avg name length | With subcategory |
|---|---:|---:|---:|---:|
| 7-Eleven (allonline) | 3,934 | 75.9% | 48.4 | 0 |
| Makro (makro-pro) | 861 | 16.6% | 42.9 | 861 |
| Big C | 240 | 4.6% | 47.3 | 240 |
| Watsons TH | 149 | 2.9% | 48.3 | 149 |
| Learning loop (`user_added`) | 2 | 0.04% | **19.5** | 2 |

7-Eleven dominates the catalogue at three quarters of all rows, which matches
where people actually shop day to day — and means the catalogue's blind spots
are 7-Eleven's blind spots.

### 2.2 Products per retailer, by category

```
7-Eleven    Shopping 1,438 · Food & Dining 1,060 · Health & Wellness 836
            Groceries 491 · Education 109
Makro       Food & Dining 551 · Shopping 110 · Groceries 100 · Health & W. 100
Big C       Food & Dining 164 · Health & Wellness 40 · Groceries 36
Watsons     Health & Wellness 149
```

Each retailer contributes a different shape. Watsons is purely health and
beauty; Makro is mostly food; 7-Eleven is the only source with Education rows
(109 — stationery and books, which is why `Education` survives in the enum).

### 2.3 Products per category, all retailers

| Category | Products | Share | Distinct brands | Avg name length |
|---|---:|---:|---:|---:|
| Food & Dining | 1,776 | 34.2% | 547 | 44.6 |
| Shopping | 1,548 | 29.8% | 227 | 45.9 |
| Health & Wellness | 1,125 | 21.7% | 389 | 52.4 |
| Groceries | 627 | 12.1% | 154 | 51.3 |
| Education | 109 | 2.1% | 30 | 42.0 |
| Entertainment | 1 | 0.02% | 0 | 22.0 |
| Transport | 0 | 0% | — | — |
| Bills & Utilities | 0 | 0% | — | — |

**Transport and Bills & Utilities have no products at all, by design.** There
is no retail SKU for a bus fare or an electricity bill. Those two categories are
reached through `merchants` and `keywords` instead — see §5.

**Entertainment has exactly one product**, and it came from the learning loop
rather than a scrape. Against 750 Entertainment *keywords* (§4.1), this is the
sharpest imbalance in the reference data.

### 2.4 Subcategories

Populated for **1,252 of 5,186 rows (24.1%)** by migration `0008`. Before that
migration it was 2 rows (0.04%).

| Category | Subcategory | Products |
|---|---|---:|
| Food & Dining | Drinks & beverages | 214 |
| | Meat & seafood | 140 |
| | Snacks & sweets | 114 |
| | Condiments & cooking | 103 |
| | Dairy & eggs | 54 |
| | Instant & frozen | 50 |
| | Fresh produce | 40 |
| Groceries | Household supplies | 136 |
| Health & Wellness | Pharmacy & medicine | 122 |
| | Personal care | 104 |
| | Supplements & vitamins | 63 |
| Shopping | Pet supplies | 40 |
| | Home & furniture | 30 |
| | Clothing & shoes | 20 |
| | Electronics & gadgets | 20 |

Values are derived from each retailer's own taxonomy (`makro_leaf_category`,
`bigc_category`, `watsons_category`), never guessed from a product name.

> **7-Eleven's 3,934 rows are NULL and will stay that way** until a better
> source exists. That scrape carries a top-level category and nothing else, and
> its product URLs are flat slugs with no aisle path. Since 7-Eleven is both
> 76% of the catalogue and the most-scanned shop, **the practical benefit of
> the backfill is currently near zero** — the products people's receipts
> actually match are the ones still missing a subcategory.

### 2.5 Name length — the gap that shapes the whole project

| Length | Products |
|---|---:|
| 7 chars | 1 |
| 11–19 | 56 |
| 20–29 | 395 |
| 30–39 | 1,155 |
| 40–49 | **1,509** |
| 50–59 | 1,104 |
| 60–69 | 570 |
| 70–79 | 258 |
| 80–89 | 100 |
| 90–99 | 26 |
| 100–126 | 12 |

Catalogue names average **47.4 characters**; a receipt from a till prints about
**19**. Only **200 of 5,186 products (3.9%)** are 25 characters or shorter.

This single fact explains three design decisions: why stage 1 (exact match)
almost never fires on real receipts, why the learning loop exists at all, and
why the stage 5 classifier trains on deliberately truncated copies of these
names.

The two `user_added` rows — written by the learning loop from real user
corrections — average **19.5 characters**. They are the only rows in the entire
catalogue shaped like the text a receipt actually contains.

### 2.6 Brands within the product catalogue

The 20 most-represented brands:

| Brand | Products | | Brand | Products |
|---|---:|---|---|---:|
| SMARTHOME | 89 | | Frolina | 39 |
| MAKRO | 88 | | Charm | 38 |
| Worldtech | 57 | | BLL | 37 |
| ARO | 55 | | Brand's | 36 |
| Aconatic | 49 | | Simplus | 33 |
| Sofy | 42 | | JOYOUS | 28 |
| Sharp | 41 | | Ceflar | 28 |
| Nescafe | 41 | | Satin | 28 |
| Hitachi | 40 | | Toshiba | 28 |
| DODOLOVE | 40 | | Amaze One | 27 |

Note these are *product* brands (appliances, household goods), not the shop
brands in the `brands` table. `MAKRO` and `ARO` are the retailer's own labels.

### 2.7 Known data gaps

| Gap | Rows | Consequence |
|---|---:|---|
| No second-language name (`name_alt`) | 4,365 (84%) | Only Makro published both languages |
| No brand | 103 (2%) | One row carries a literal `#N/A` from a spreadsheet error |
| No price | 123 (2%) | Mostly Big C |
| Latin-only name (no Thai) | 243 (5%) | Can never match Thai OCR at stage 1 |

Text fields are whitespace-normalised on import. Several 7-Eleven names
contained U+00A0 non-breaking spaces and five contained literal newlines — OCR
emits an ordinary space, so those products would silently never have matched.
**Do not remove that normalisation if the ETL is re-run.**

---

## 3. Brands — 189 rows

Shop and product brands. Drives stage 0 (receipt-wide shop context) and stage 3
(brand mention inside an item name).

### 3.1 Brands per category and subcategory

| Category | Count | Subcategories |
|---|---:|---|
| Food & Dining | 83 | Coffee & cafe 21 · Restaurants 19 · Fast food 13 · Bakery & desserts 9 · Drinks & beverages 5 · Food & Beverage 3 · Meat & seafood 2 · Convenience store 2 · Dairy & eggs 2 · Hypermarket 2 · Instant & frozen 2 · Snacks 1 · Supermarket 1 · Wholesale 1 |
| Shopping | 64 | **Retail 60** · Clothing & shoes 3 · Beauty & cosmetics 1 |
| Entertainment | 20 | Entertainment 9 · Travel & Hospitality 5 · Streaming services 4 · Movies & cinema 2 |
| Health & Wellness | 8 | Personal care 5 · Pharmacy & personal care 2 · Pharmacy & medicine 1 |
| Transport | 8 | Public transit 3 · Ride-hailing 2 · Automotive 1 · Fuel & parking 1 · Transport 1 |
| Bills & Utilities | 6 | Internet & phone 4 · Electricity 1 · Water 1 |

### 3.2 The 83 brands that can drive stage 0

Stage 0 only fires for merchants that sell a single category of thing. A KFC
receipt is entirely food; a 7-Eleven receipt is toothpaste, batteries and a
sandwich. The gate is an allow-list of subcategories:

| Subcategory | Count | Brands |
|---|---:|---|
| Coffee & cafe | 21 | Bearhouse, black canyon, Cafe Amazon, cha tra mue, chatramue, Class Cafe, d'oro, Dakasi, Fire Tiger, Inthanin, Kamu Kamu, KOI The, mikucha, MIXUE, o'briens cafe, ochaya, Punthai Coffee, Starbucks, tiger sugar, True Coffee, กรีนบีนส์ |
| Restaurants | 19 | bar-b-q plaza, chaixi bameekiao, Coca Suki, din tai fung, Fuji Restaurant, Hachiban Ramen, Katsuya, Laem Charoen Seafood, MK Restaurant, Mo-Mo-Paradise, Ootoya, Santa Fe Steak, Shabu Indy, Shabushi, Sizzler, Suki Teenoi, Sukishi, Yayoi, Zen Restaurant |
| Fast food | 13 | A&W, Auntie Anne's, Bonchon, Burger King, chester's, Dairy Queen, KFC, McDonald's, Pizza Hut, Popeyes, Subway, Texas Chicken, the pizza company |
| Bakery & desserts | 9 | After You, Baskin-Robbins, Daddy Dough, Dunkin', Krispy Kreme, Mister Donut, Puff & Pie, S&P, Swensen's |
| Internet & phone | 4 | 3BB, AIS, DTAC, True Move H |
| Streaming services | 4 | Disney+, Netflix, Spotify, YouTube Premium |
| Clothing & shoes | 3 | Adidas, Nike, Uniqlo |
| Public transit | 3 | ARL, BTS, MRT |
| Ride-hailing | 2 | Bolt, Grab |
| Movies & cinema | 2 | Major Cineplex, SF Cinema |
| Fuel & parking | 1 | PTT |
| Electricity | 1 | MEA |
| Water | 1 | MWA |

The remaining **106 brands are deliberately excluded** — every convenience
store, hypermarket, supermarket and pharmacy, plus the 60 generic `Retail`
rows. A wrong receipt-level default mislabels *every* line on that receipt, so
unknown subcategories fail closed.

### 3.3 Provenance — the two halves are not equal

| Source | Brands | Aliases | Match tokens | With a Thai form |
|---|---:|---:|---:|---:|
| manual (curated) | 96 | 285 | 381 | **62 (65%)** |
| wikidata | 93 | 67 | 160 | **3 (3%)** |

The curated half carries four times the aliases and almost all the Thai
spellings. The wikidata half is also where the 60 unusable `Retail` rows sit —
museums, record labels and universities scraped indiscriminately.

**541 total match tokens** (189 names + 352 aliases) are what stage 3 searches.

---

## 4. Keywords — 2,313 rows

Stage 4, the last item-level stage before the classifier. Matched as a
substring for Thai and with word boundaries for Latin.

**220 of them now carry a subcategory** (migration 0011), so a stage-4 match
can name a second level. All 220 are hand-curated rows; every
google-taxonomy row is deliberately NULL, as are eight curated keywords too
generic to place — `food`, `อาหาร`, `ข้าว`, `salad`, `ค่าเดินทาง`, `บันเทิง`,
and `นม`/`ไข่`, which were filing bubble milk tea as `Dairy & eggs` because
`ไข่มุก` means "pearl". Reasons are recorded in
`seed/keyword_subcategories.json`.

### 4.1 Keywords per category, by language

| Category | Total | Thai | English | Thai share | Avg weight | Avg length |
|---|---:|---:|---:|---:|---:|---:|
| Entertainment | 750 | 3 | 747 | 0.4% | 0.70 | 16.7 |
| Food & Dining | 454 | 47 | 407 | 10.4% | 0.73 | 10.3 |
| Health & Wellness | 343 | 10 | 333 | 2.9% | 0.76 | 16.0 |
| Shopping | 242 | **0** | 242 | **0.0%** | 0.71 | 13.9 |
| Transport | 188 | 4 | 184 | 2.1% | 0.72 | 20.5 |
| Education | 170 | 2 | 168 | 1.2% | 0.71 | 14.6 |
| Groceries | 118 | 4 | 114 | 3.4% | 0.72 | 16.9 |
| Bills & Utilities | 48 | 5 | 43 | 10.4% | 0.77 | 14.4 |

**Only 75 of 2,313 keywords are Thai — 3.2%** — while the receipts the app is
built for are overwhelmingly Thai. This is the largest single weakness in the
reference data.

> **Shopping has zero Thai keywords.** This is not a curiosity: in a 20-receipt
> evaluation, `ถุงเท้าธูรกิจชาย` (men's business socks) was categorised as
> Food & Dining because the Thai keyword `ชา` ("tea") matched as a substring
> inside `ชาย` ("male"). There was no correct Thai route to Shopping for it to
> take.

### 4.2 Provenance

| Source | Keywords | Thai | Weight range |
|---|---:|---:|---|
| google-taxonomy | 2,087 | **0** | 0.70–0.75 |
| manual | 226 | **75** | 0.60–0.97 |

Every Thai keyword was written by hand. The Google taxonomy contributed 90% of
the rows and none of the Thai — and it is also the source of the 750
Entertainment keywords, all sitting at the minimum weight.

2,310 of 2,313 (99.9%) clear the pipeline's 0.70 threshold and are live.

### 4.3 The complete Thai vocabulary — all 75 keywords

**Food & Dining (47)**
`กล้วย · ก๋วยเตี๋ยว · กาแฟ · กุ้ง · แกง · ไก่ · ขนม · ขนมปัง · ข้าว · ข้าวกล่อง · ข้าวผัด · ไข่ · เครื่องดื่ม · เครื่องดื่มชูกำลัง · ช็อกโกแลต · ชา · ชาบู · ซาลาเปา · แซนด์วิช · ทูน่า · นม · น้าแข็ง · น้ำ · น้ำแข็ง · น้ำอัดลม · เนื้อ · เนื้อย่าง · เนื้อวัว · บุฟเฟ่ต์ · เบเกอรี่ · เบียร์ · ปลา · ปูอัด · ผลไม้ · ผัก · ผัด · ลูกชิ้นปลา · ลูกอม · ไส้กรอก · หมู · หมูกระทะ · หมูล้วน · หมูลัวน · หมูสไลซ์ · เหล้า · อาหาร · ไอศกรีม`

**Health & Wellness (10)**
`ครีม · เซรั่ม · แปรงสีฟัน · ยา · ยาแก้ปวด · ยาแก้แพ้ · ยาหยอดตา · โลชั่น · วิตามิน · สบู่`

**Bills & Utilities (5)**
`ค่าโทรศัพท์ · ค่าน้ำ · ค่าไฟ · เติมเงิน · อินเทอร์เน็ต`

**Groceries (4)**
`กระดาษชำระ · น้ำยาถูพื้น · น้ำยาล้างจาน · ผงซักฟอก`

**Transport (4)**
`ค่าเดินทาง · ค่าโดยสาร · ตั๋ว · รถไฟฟ้า`

**Entertainment (3)**
`คาราโอเกะ · บันเทิง · ภาพยนตร์`

**Education (2)**
`ค่าเรียน · หนังสือ`

**Shopping (0)** — none.

Two entries are OCR-era misspellings kept deliberately (`น้าแข็ง` alongside
`น้ำแข็ง`, `หมูลัวน` alongside `หมูล้วน`): receipts really do print them that
way, so removing them would lose matches.

---

## 5. Merchants — 47 rows

Service providers that have no retail SKU, so they can never be reached by
stages 1–2. This table is why Transport and Bills & Utilities are categorisable
at all.

**Bills & Utilities (15)**

| Type | Merchants |
|---|---|
| mobile-internet | AIS, dtac, True Corporation / TrueMove H |
| insurance | AIA, FWD Insurance, Muang Thai Insurance |
| loan | Car Loan Payment, Home Loan / Mortgage Payment |
| water | Metropolitan Waterworks Authority (MWA), Provincial Waterworks Authority (PWA) |
| electricity | Metropolitan Electricity Authority (MEA), Provincial Electricity Authority (PEA) |
| internet | 3BB |
| internet-phone | NT (National Telecom / TOT-CAT) |
| housing | Condo/Apartment Management Fee |

**Transport (20)**

| Type | Merchants |
|---|---|
| fuel | Bangchak, Caltex, Esso, PTT Station, Shell |
| airline | AirAsia, Nok Air, Thai Airways, Thai Vietjet Air |
| ride-hailing | Bolt, Grab, inDrive |
| public-transit | Airport Rail Link, BTS Skytrain, MRT |
| transit-card | Rabbit Card |
| bus | Bangkok Mass Transit Authority (BMTA bus) |
| rail | State Railway of Thailand |
| taxi | Bangkok Taxi Meter |
| toll | Expressway Toll / EasyPass |

**Entertainment (12)**

| Type | Merchants |
|---|---|
| streaming-video | Disney+ Hotstar, Netflix, Viu, WeTV, YouTube Premium |
| streaming-music | Apple Music, Spotify |
| cinema | Major Cineplex, SF Cinema |
| games | PlayStation Store, Steam |
| app-store | App Store / Google Play |

---

## 6. Live user data

A small production dataset from real use on a physical device.

| | |
|---|---:|
| Users | 3 |
| Receipts (with 7 images) | 7 |
| Expense items | 26 |
| — awaiting user review | 9 (34.6%) |
| — corrected by a user | 2 |
| — entered manually | 4 |
| Bill splits / assignments | 8 / 10 |
| Notifications | 16 |
| Friendships | 1 |
| Products contributed by the learning loop | 2 |

The learning loop is observable here: two user corrections on the review screen
became two new `products` rows with `source='user_added'`, and those items are
now stage-1 exact matches for every user.

---

## 7. What the data says about the pipeline

Three conclusions this description supports, each worth stating in the report:

1. **The catalogue is the wrong shape for receipts.** 47.4 characters against
   19, with only 3.9% of products short enough to resemble a till-printed name.
   Stage 1 exact matching can therefore almost never fire, which is what the
   learning loop and the stage 5 classifier exist to work around.

2. **The Thai keyword vocabulary is thin — 75 words, 3.2% of the table — and
   Shopping has none at all.** Every Thai keyword was hand-written; the 2,087
   imported ones are English. This directly caused the one misclassification in
   a 20-receipt evaluation.

3. **The two reference sources are badly out of balance.** Entertainment has
   750 keywords and 1 product; Transport and Bills have 236 keywords and no
   products at all. Keyword coverage does not follow where people actually
   spend, because it came from a general-purpose taxonomy rather than from
   receipts.

---

## 8. Regenerating these numbers

Everything above is a query result. The profiling script lives at
`scripts/data_description.py` and is read-only:

```bash
cd server && uv run python scripts/data_description.py
```

Re-run it before quoting any of these figures in the report — the live user
data changes with every test session, and `products` grows whenever the
learning loop fires.
