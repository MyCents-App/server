-- =====================================================================
-- MyCents — 0010: mark lines that a multi-page capture may have doubled
-- =====================================================================
-- A long receipt shot as overlapping photos comes back with the shared
-- region extracted twice. `app/services/page_overlap.py` deletes the copies
-- it can PROVE — same price to the satang, near-identical name, sitting in a
-- contiguous run at the page seam.
--
-- It cannot prove the rest, and the case it cannot prove is common. On a real
-- CP Axtra capture the first photo ended on `กะหล่ำปลี แพ็คละ` with the price
-- printed on the NEXT line, below the frame. With no price to read, the model
-- reused ฿95.00 from the egg tray above it, while the second photo read the
-- true ฿17.00. One cabbage, two lines, two different prices — a real
-- duplicate that no price comparison can match.
--
-- Guessing which price is right would be inventing data, and deleting the
-- wrong copy is unrecoverable. So the pair is KEPT and marked, and the review
-- screen points the user straight at it instead of asking them to re-read a
-- 23-line receipt against the paper.
--
-- False on every existing row, which is correct: nothing already stored was
-- examined, and a flag is a claim about one capture, not about the item.
-- =====================================================================

begin;

alter table expense_items
  add column if not exists is_duplicate_suspect boolean not null default false;

comment on column expense_items.is_duplicate_suspect is
  'This line may be the same purchase as another line on the same receipt, '
  'doubled by an overlapping multi-photo capture. Set at ingest by '
  'app/services/page_overlap.py when the names match but the prices do not, '
  'so the review screen can highlight it. Never set for a single-photo '
  'receipt: without a page seam there is nothing to double.';

commit;
