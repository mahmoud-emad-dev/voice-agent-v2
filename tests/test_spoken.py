"""The spoken form given to the cascade's text-to-speech (application/spoken.py)."""

import pytest

from vagent.application.spoken import spoken_form


@pytest.mark.parametrize(
    ("reply", "spoken"),
    [
        ("The Sony is SAR 1,299 today.", "The Sony is 1299 riyals today."),
        ("It costs $12.99.", "It costs 12.99 dollars."),
        ("سعره 425 SAR بس", "سعره 425 ريال بس"),
        ("السعر 2,499 ج.م", "السعر 2499 جنيه"),
        ("بـ 349ر.س", "بـ 349 ريال"),
        ("256GB and 5000 mAh", "256 gigabytes and 5000 milliamp hours"),
        ("ذاكرة 256GB", "ذاكرة 256 جيجا"),
    ],
)
def test_prices_and_units_are_said_as_people_say_them(reply: str, spoken: str) -> None:
    assert spoken_form(reply) == spoken


def test_names_and_plain_text_are_left_alone() -> None:
    for reply in ("Pixel 8 Pro", "AirPods Max", "the SARA collection", "WD-40", "نعم، موجود"):
        assert spoken_form(reply) == reply
