"""Overlap de-duplication for multi-page captures.

The headline case is a real receipt: a CP Axtra shop shot as two overlapping
photos on 13 Aug 2026, whose shared region was read so differently by the two
OCR passes that the engine's line-level stitch found no seam at all.
"""

from decimal import Decimal

from app.services.page_overlap import dedupe_overlapping_items


class Item:
    """Minimal stand-in for a request line."""

    def __init__(self, name: str, price: str) -> None:
        self.name = name
        self.price = Decimal(price)

    def __repr__(self) -> str:  # keeps assertion output readable
        return f"{self.name}@{self.price}"


def REAL_RECEIPT_ITEMS():
    """Milo's CP Axtra receipt of 13 Aug 2026, in capture order."""
    return [
        Item("สะโพกหมู กก.ละ", "71.75"),
        Item("เอโร่ผักกาดขาวนึ่ง 1กก", "49.00"),
        Item("สาลี่น้ำผึ้ง - แพ็คละ", "99.00"),
        Item("บิกูวะ 1000กรัม*1", "139.00"),
        Item("เอโร่ ไข่ไก่ เบอร์ 1 x 15 ฟอง", "95.00"),
        Item("บัตเตอร์เบลนด์ออร์คิด เค็ม200x1", "79.00"),
        Item("ผักกวางตุ้ง 500 กรัม แพ็คละ", "109.00"),
        Item("สันในไก่ กก.ละ", "25.00"),
        Item("ปลานิลเป็นขนาด 700-900ก. กก.ละ", "65.50"),
        Item("กะหล่ำปลี แพ็คละ", "99.00"),
        Item("หอมแยกปอกเปลือก 1กิโลกรัม", "45.00"),
        Item("ซูกิบิ กิมจิผักกาดขาว 500 ก x 1", "101.00"),
        Item("ผักบุ้งจีน 500 กรัม แพ็คละ", "25.00"),
        Item("เห็ดเข็มทอง 500 กรัม", "29.00"),
        Item("แครอทหั่นดอก 500 G แพ็คละ ลดราคา", "29.00"),
        # --- the page-2 overlap begins here ---
        Item("หอมแยกปอกเปลือก 1กิโลกรัม", "45.00"),
        Item("ปลานิลเป็นขนาด 700-900ก. กก.ละ", "65.50"),
        Item("ผักกวางตุ้ง 500 กรัม แพ็คละ", "25.00"),
        Item("แครอทหั่นตอก 500 G แพ็คละ ลดราคา", "29.00"),
        Item("เห็ดนางรม 200 กรัม แพ็คละ", "29.00"),
        Item("ชี-วิท บิ๊กแพ็ค เลมอน 1000มลx1", "120.00"),
        Item("เอโร่ข้าวหอมมะลิใหม่ต้นฤดู100%5กก", "215.00"),
        Item("เอโร่มันฝรั่งตัดเสี้ยว 1กก", "79.00"),
    ]


def names(items):
    return [i.name for i in items]


def test_real_cp_axtra_receipt_drops_its_seam():
    """The receipt that prompted this: 23 lines, ฿47.50 over its total.

    The seam is two lines whose prices match to the satang. They go, and the
    remaining gap is left alone — the same capture read `ผักกวางตุ้ง` at two
    different prices and lost a ฿17.00 line, and neither is a duplicate.
    """
    items = REAL_RECEIPT_ITEMS()

    result = dedupe_overlapping_items(items, Decimal("1620.25"), page_count=2)

    # Three lines repeat exactly and go.
    assert result.removed_count == 3
    assert [i.price for i in result.removed] == [
        Decimal("45.00"), Decimal("65.50"), Decimal("29.00")
    ]
    # The third is `แครอทหั่นตอก` against `แครอทหั่นดอก` — one product, one
    # mis-read character, same price. Exactly what the similarity ratio is for.
    assert result.removed[2].name.startswith("แครอท")
    assert result.after == Decimal("1528.25")

    # ผักกวางตุ้ง is the same product read at two prices — ฿109.00 on one page
    # and ฿25.00 on the other. Kept and flagged: nothing here can say which
    # price is real, and deleting the wrong copy cannot be undone.
    assert result.suspect_count == 2
    assert {i.price for i in result.suspects} == {Decimal("109.00"), Decimal("25.00")}
    assert all(i.name.startswith("ผักกวางตุ้ง") for i in result.suspects)


def test_a_single_photo_receipt_is_never_examined():
    """No second page, no seam.

    This is what protects an ordinary shop: two of the same thing, or a till
    printing one line twice, is never even looked at.
    """
    items = REAL_RECEIPT_ITEMS()

    result = dedupe_overlapping_items(items, Decimal("1620.25"), page_count=1)

    assert result.removed_count == 0
    assert len(result.kept) == len(items)


def test_two_of_the_same_thing_are_kept_when_the_total_says_so():
    """A shopper really can buy two identical items.

    The total agrees with both lines, so neither is an artefact of the camera.
    This is the case a name-only rule would corrupt.
    """
    items = [Item("Coke", "20.00"), Item("Coke", "20.00"), Item("Chips", "15.00")]

    result = dedupe_overlapping_items(items, Decimal("55.00"), page_count=2)

    assert result.removed_count == 0
    assert names(result.kept) == ["Coke", "Coke", "Chips"]


def test_a_lone_repeat_is_kept_even_when_the_sum_is_under_the_total():
    """One repeat is not a seam, whatever the total says."""
    items = [Item("Coke", "20.00"), Item("Coke", "20.00")]

    result = dedupe_overlapping_items(items, Decimal("100.00"), page_count=2)

    assert result.removed_count == 0


def test_a_missing_total_does_not_stop_the_pass():
    """The total is reported, not required — detection is positional."""
    items = [Item("Coke", "20.00"), Item("Coke", "20.00")]

    result = dedupe_overlapping_items(items, None, page_count=2)

    assert result.removed_count == 0
    assert result.before == result.after == Decimal("40.00")


def test_a_whole_duplicated_page_is_removed():
    """The clean case the engine's stitch is supposed to catch."""
    page = [Item("Rice", "100.00"), Item("Eggs", "50.00"), Item("Milk", "30.00")]
    items = page + [Item(i.name, str(i.price)) for i in page]

    result = dedupe_overlapping_items(items, Decimal("180.00"), page_count=2)

    assert result.removed_count == 3
    assert result.after == Decimal("180.00")
    assert names(result.kept) == ["Rice", "Eggs", "Milk"]


def test_the_first_occurrence_is_the_one_kept():
    """Order is preserved and the surviving copies are the earlier ones, so
    the items stay in the sequence the pages were captured in."""
    items = [
        Item("A", "10.00"),
        Item("B", "5.00"),
        Item("A", "10.00"),
        Item("B", "5.00"),
    ]

    result = dedupe_overlapping_items(items, Decimal("15.00"), page_count=2)

    assert names(result.kept) == ["A", "B"]


def test_the_seam_goes_even_when_the_total_still_disagrees():
    """A leftover gap is somebody else's bug.

    After the duplicates go the items are ฿5.00 short — a mis-read price or a
    dropped line. Keeping the duplicates would not fix that, and would leave
    the receipt wrong in two ways instead of one.
    """
    items = [
        Item("Rice", "100.00"),
        Item("Eggs", "50.00"),
        Item("Rice", "100.00"),
        Item("Eggs", "50.00"),
    ]

    result = dedupe_overlapping_items(items, Decimal("155.00"), page_count=2)

    assert result.removed_count == 2
    assert names(result.kept) == ["Rice", "Eggs"]
    assert result.after == Decimal("150.00")


def test_a_single_repeated_line_is_never_treated_as_a_seam():
    """One repeat is not evidence of anything.

    A shopper who buys two of the same thing produces exactly this, and so
    does a one-line overlap. Nothing positional separates them, so the pass
    declines rather than guess — even though the sum is over the total.
    """
    items = [Item("A", "10.00"), Item("B", "5.00"), Item("A", "10.00")]

    result = dedupe_overlapping_items(items, Decimal("15.00"), page_count=2)

    assert result.removed_count == 0


def test_names_differing_only_in_whitespace_or_case_still_match():
    items = [
        Item("Fresh Milk", "30.00"),
        Item("Bread", "20.00"),
        Item("fresh   milk", "30.00"),
        Item("BREAD", "20.00"),
    ]

    result = dedupe_overlapping_items(items, Decimal("50.00"), page_count=2)

    assert result.removed_count == 2
    assert names(result.kept) == ["Fresh Milk", "Bread"]


def test_an_ocr_variant_inside_the_seam_is_matched():
    """`ดอก` vs `ตอก` is one product read two ways.

    Inside a seam, with the price identical, a near-identical name is
    evidence of a re-read rather than a coincidence — so the run continues
    through it instead of stopping one line early.
    """
    items = [
        Item("นมสด 1 ลิตร", "60.00"),
        Item("แครอทหั่นดอก 500 G แพ็คละ ลดราคา", "29.00"),
        # page 2 repeats both, the second with a mis-read character
        Item("นมสด 1 ลิตร", "60.00"),
        Item("แครอทหั่นตอก 500 G แพ็คละ ลดราคา", "29.00"),
        Item("ไข่ไก่ เบอร์ 1", "95.00"),
    ]

    result = dedupe_overlapping_items(items, Decimal("184.00"), page_count=2)

    assert result.removed_count == 2
    assert result.after == Decimal("184.00")
    assert names(result.kept) == [
        "นมสด 1 ลิตร",
        "แครอทหั่นดอก 500 G แพ็คละ ลดราคา",
        "ไข่ไก่ เบอร์ 1",
    ]


def test_similar_names_at_the_same_price_are_not_merged():
    """Similarity is not licence to merge different products.

    Two sizes of the same drink at one price read alike but score well below
    the threshold, so the seam ends at the first of them.
    """
    items = [
        Item("Milk 1L", "60.00"),
        Item("Coke 325ml", "20.00"),
        # page 2: one true repeat, then a DIFFERENT product priced the same
        Item("Milk 1L", "60.00"),
        Item("Coke 500ml", "20.00"),
    ]

    result = dedupe_overlapping_items(items, Decimal("100.00"), page_count=2)

    # Only one line repeats, and a one-line run is not a seam.
    assert result.removed_count == 0
    assert names(result.kept) == ["Milk 1L", "Coke 325ml", "Milk 1L", "Coke 500ml"]


def test_a_price_difference_flags_rather_than_deletes():
    """A disagreeing price does not end the seam — it makes a suspect.

    This is the case that motivated the flag: a photo that cuts between a
    product's name and its price line leaves the model to supply a price from
    elsewhere, so one line comes back twice at two prices. Both copies are
    kept, and both are marked, because nothing here can say which is real.
    """
    items = [
        Item("Rice 5kg", "215.00"),
        Item("Greens 500g", "25.00"),
        # page 2 repeats both, the second at a price it read differently
        Item("Rice 5kg", "215.00"),
        Item("Greens 500g", "109.00"),
    ]

    result = dedupe_overlapping_items(items, Decimal("349.00"), page_count=2)

    assert result.removed_count == 1          # the rice is provable
    assert result.suspect_count == 2          # both greens are flagged
    assert {i.price for i in result.suspects} == {Decimal("25.00"), Decimal("109.00")}
    assert len(result.kept) == 3              # nothing unprovable was deleted


def test_identical_items_far_apart_are_not_touched():
    """The case a scatter-based rule corrupts.

    Water bought at the start of a shop and again at the end is two real
    lines. They are not adjacent, so they are not a seam — and the sum being
    over the total (a mis-read price elsewhere) must not license deleting one.
    """
    items = [
        Item("Water", "20.00"),
        Item("Bread", "45.00"),
        Item("Cheese", "120.00"),
        Item("Water", "20.00"),
    ]

    result = dedupe_overlapping_items(items, Decimal("150.00"), page_count=2)

    assert result.removed_count == 0
    assert names(result.kept) == ["Water", "Bread", "Cheese", "Water"]


def test_the_run_ends_at_the_first_line_that_is_not_a_repeat():
    """Once the seam breaks it cannot resume.

    `Rice` below the break repeats a line above it, but it sits past the end
    of the overlap, so it is page-2 content that happens to look the same —
    a second bag of rice — and stays.
    """
    items = [
        Item("Rice", "100.00"),
        Item("Eggs", "50.00"),
        Item("Milk", "30.00"),
        # page 2 begins: two repeats, then new content
        Item("Eggs", "50.00"),
        Item("Milk", "30.00"),
        Item("Soap", "25.00"),
        Item("Rice", "100.00"),
    ]

    result = dedupe_overlapping_items(items, Decimal("305.00"), page_count=2)

    assert result.removed_count == 2
    assert [i.name for i in result.removed] == ["Eggs", "Milk"]
    assert names(result.kept) == ["Rice", "Eggs", "Milk", "Soap", "Rice"]
    assert result.after == Decimal("305.00")


def test_a_repeat_inside_the_run_must_match_the_first_page():
    """A run line matches something ABOVE the seam, never another run line.

    The two sodas are both page-2 content — the second repeats the first, but
    the first is not from page 1, so it cannot extend the seam past where the
    overlap actually ended.
    """
    items = [
        Item("Rice", "100.00"),
        Item("Eggs", "50.00"),
        Item("Milk", "30.00"),
        # page 2: two true repeats, then new content that happens to repeat
        # itself
        Item("Eggs", "50.00"),
        Item("Milk", "30.00"),
        Item("Soda", "20.00"),
        Item("Soda", "20.00"),
    ]

    result = dedupe_overlapping_items(items, Decimal("220.00"), page_count=2)

    assert result.removed_count == 2
    assert [i.name for i in result.removed] == ["Eggs", "Milk"]
    assert names(result.kept) == ["Rice", "Eggs", "Milk", "Soda", "Soda"]
    assert result.after == Decimal("220.00")
