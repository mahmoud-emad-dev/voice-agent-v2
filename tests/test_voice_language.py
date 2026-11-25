"""The voice set's language checks: another script, the wrong reply language, dialect drift."""

import pytest

from evals.voice.language import allowed_terms, check, egyptian_words
from evals.voice.run import numbers

SHOP = allowed_terms(["Samsung Galaxy S25 Ultra", "AirPods Pro"])


def test_an_arabic_reply_may_keep_the_shops_brand_names() -> None:
    result = check("عندنا Galaxy S25 Ultra بسعر ممتاز", "ar", SHOP)

    assert result == {"main": "ar", "other_scripts": [], "stray_latin": [], "wrong": False}


def test_an_arabic_reply_mostly_in_english_is_the_wrong_language() -> None:
    result = check("Sure, here are the best phones we have for you", "ar", SHOP)

    assert result["wrong"] and result["main"] == "en"
    assert "phones" in result["stray_latin"]


@pytest.mark.parametrize(
    ("text", "script"),
    [("Привет, чем помочь?", "cyrillic"), ("我想要手机", "cjk"), ("मुझे फोन चाहिए", "devanagari")],
)
def test_any_other_script_is_a_wrong_language_event(text: str, script: str) -> None:
    result = check(text, "ar")

    assert result["wrong"] and script in result["other_scripts"]


def test_persian_letters_in_an_arabic_transcript_are_another_language() -> None:
    # "أبغى" heard as Persian: the Arabic script, with letters Arabic does not use.
    assert check("می خواهم", "ar")["other_scripts"] == ["persian"]


def test_a_transcript_of_mixed_speech_may_be_in_either_language() -> None:
    assert not check("show me the colors يا أخي", "mixed")["wrong"]
    assert check("Seen, seen", "ar")["wrong"]  # "زين زين" heard as German
    assert not check("", "ar")["wrong"]  # nothing heard: nothing to judge


def test_egyptian_words_are_found_with_and_without_a_leading_and() -> None:
    assert egyptian_words("السماعة دي حلوة أوي ودلوقتي عليها خصم") == ["دي", "أوي", "ودلوقتي"]
    assert egyptian_words("هذي السماعة زينة والحين عليها خصم") == []


def test_numbers_are_found_whole_in_words_or_digits_or_tool_arguments() -> None:
    calls = [{"args": {"max_price": 3000.0}}]

    assert numbers(["3000", "256"], "أبغى ميتين جوال", calls) == {"3000": True, "256": False}
    assert numbers(["300"], "بأقل من 3,000", []) == {"300": False}
    assert numbers(["512"], "مساحة ٥١٢ جيجا", []) == {"512": True}
