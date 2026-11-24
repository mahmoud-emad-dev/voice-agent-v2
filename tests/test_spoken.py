"""The spoken form given to the cascade's text-to-speech (application/spoken.py)."""

from pathlib import Path

import pytest
import yaml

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


def test_the_tts_script_holds_what_the_cascade_would_send() -> None:
    """evals/voice/tts_script.yaml: each line's `text` is the spoken form of its `written`."""
    script = yaml.safe_load(Path("evals/voice/tts_script.yaml").read_text(encoding="utf-8"))
    for line in script["lines"]:
        assert spoken_form(line["written"]) == line["text"], line["id"]
