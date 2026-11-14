"""The voice clip runner's scoring helpers."""

import pytest

from evals.voice.run import spoken_digits


@pytest.mark.parametrize(
    ("spoken", "written"),
    [
        ("hold it for twenty seconds.", "hold it for 20 seconds."),
        ("under two thousand five hundred, please", "under 2500, please"),
        ("one hundred and fifty riyals", "150 riyals"),
        ("اضغط خمس ثواني", "اضغط 5 ثواني"),
        ("تحت المية وخمسين ريال", "تحت ال 100 و 50 ريال"),
        ("someone often stays alone", "someone often stays alone"),
    ],
)
def test_the_clip_score_reads_spoken_numbers_as_digits(spoken: str, written: str) -> None:
    # Only the eval's second score uses this: text checks expect "20 seconds", speech says it.
    assert spoken_digits(spoken) == written
