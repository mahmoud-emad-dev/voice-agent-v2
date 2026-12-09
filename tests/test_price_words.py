import pytest

from vagent.application.tools.price_words import price_words, with_price_words


@pytest.mark.parametrize(
    ("amount", "arabic", "english"),
    [
        (4598, "أربعة آلاف وخمسمية وثمانية وتسعين", "four thousand five hundred ninety-eight"),
        (499, "أربعمية وتسعة وتسعين", "four hundred ninety-nine"),
        (2000, "ألفين", "two thousand"),
        (12005, "اثنعش ألف وخمسة", "twelve thousand five"),
        (149.95, "مية وتسعة وأربعين فاصلة خمسة وتسعين", "one hundred forty-nine point nine five"),
        (9.05, "تسعة فاصلة صفر خمسة", "nine point zero five"),
    ],
)
def test_a_price_is_written_as_it_is_said(amount: float, arabic: str, english: str) -> None:
    assert price_words(amount, "ar") == arabic
    assert price_words(amount, "en") == english


def test_every_money_field_gets_its_words_and_a_count_does_not() -> None:
    search = with_price_words({"total": 5, "products": [{"id": "a", "price": 499.0}]}, "ar")
    assert search["products"][0]["price_in_words"] == "أربعمية وتسعة وتسعين"
    assert search["products"][0]["price"] == 499.0
    assert "total_in_words" not in search
    order = with_price_words({"total": 69.0, "currency": "SAR", "delivery": None}, "en")
    assert order["total_in_words"] == "sixty-nine"
    placed = with_price_words({"order_id": "1870"}, "ar")
    assert placed["order_id_in_words"] == "ألف وثمانمية وسبعين"
