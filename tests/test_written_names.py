"""The names in a spoken reply's transcript, written as the shop writes them."""

import pytest

from tests.test_product_names import shop

WRITTEN = [
    ("هل أضيف الآيفون ستة عشر للسلة؟", "هل أضيف iPhone 16 للسلة؟"),
    ("آيفون ستعش برو بخمسة آلاف", "iPhone 16 Pro بخمسة آلاف"),
    ("جالكسي إس ستة وعشرين ألترا، ممتاز", "Galaxy S26 Ultra، ممتاز"),
    ("The iPhone sixteen is in stock.", "The iPhone 16 is in stock."),
    # The number after a name is its price, not part of it.
    ("الآيفون ستة عشر أربعة آلاف ريال", "iPhone 16 أربعة آلاف ريال"),
    # Two products share the code: the brand and the code, not one of them.
    ("سماعة سوني إكس إم ستة", "سماعة Sony XM6"),
    # A transcript once wrote an Arabic number in Russian.
    ("الآيفون семнадцать ممتاز", "الآيفون ممتاز"),
    # Vowel marks do not split a word, and a name without a number is written when all of it
    # was said.
    ("الآيفون سِتَّة عشر ممتاز", "iPhone 16 ممتاز"),
    ("بوز كيو سي ألترا ممتازة", "Bose QuietComfort Ultra ممتازة"),
    ("جالكسي ألترا أكبر", "جالكسي ألترا أكبر"),
    # The shop writes this name in Arabic.
    ("عطر فيلورا نوكتيرن 100 مل", "عطر فيلورا نوكتيرن 100 مل"),
    ("كاميرا Sony \u03b17 IV", "كاميرا Sony \u03b17 IV"),
    # Not sold here, only a line, or already as written: left alone.
    ("الآيفون ثلاثة عشر", "الآيفون ثلاثة عشر"),
    ("عندنا الآيفون بسعر ألف", "عندنا الآيفون بسعر ألف"),
    ("Apple iPhone 16 Pro ممتاز", "Apple iPhone 16 Pro ممتاز"),
]


@pytest.mark.parametrize(("said", "written"), WRITTEN)
def test_a_name_is_written_as_the_shop_has_it(said: str, written: str) -> None:
    assert shop().written_names.write(said) == written


@pytest.mark.parametrize(("said", "written"), WRITTEN)
@pytest.mark.parametrize("size", [1, 3, 7])
def test_a_name_that_arrives_in_pieces_is_written_the_same(
    said: str, written: str, size: int
) -> None:
    names, shown, still_open = shop().written_names, "", ""
    for i in range(0, len(said), size):
        words, still_open = names.write_open(still_open + said[i : i + size])
        shown += words
    assert shown + names.write_open(still_open, done=True)[0] == written
