"""Phase 43 (§58.10, §58.17): what the taste pages say is about music. No sentence names a trait of a person, a mood of theirs or
their health, and none calls a taste good or bad."""

from __future__ import annotations

import re
import string

import pytest

from sonara.services.insights import jobs, registry
from sonara.services.insights.taste import sentences

# words that would be about the person, or a judgement
BANNED = re.compile(
    r"\b(personalit\w*|character\w*|psycholog\w*|mental\w*|health\w*|emotion\w*|feel\w*|felt|mood\w*|happ(y|ier|iness)|sad\w*|"
    r"depress\w*|anxi\w*|stress\w*|lonel\w*|angry|anger|calm(er|ness)?|introver\w*|extrover\w*|open-minded|narrow-minded|"
    r"adventurous|curious|curiosity|boring|bored|lazy|obsess\w*|addict\w*|nostalgi\w*|sentimental|romantic|loyal\w*|"
    r"you are|you're|type of person|kind of person|good taste|bad taste|better|worse|best|sophisticated|unique|special|"
    r"dislike\w*|hate\w*|should|impressive|amazing|congratulations)\b",
    re.IGNORECASE,
)


def test_no_sentence_is_about_the_person() -> None:
    for key, text in sentences.SENTENCES.items():
        assert not (found := BANNED.search(text)), f"{key}: {found.group(0) if found else ''}"
        fields = {name for _, name, _, _ in string.Formatter().parse(text) if name}
        assert all(re.fullmatch(r"[a-z]+", f) for f in fields), key
    for key, (label, reason) in sentences.NOT_MEASURED.items():
        assert not BANNED.search(label) and not BANNED.search(reason) and reason.endswith("."), key


def test_neither_is_a_definition_of_taste() -> None:
    jobs.load_modules()
    allowed = {"diversity_score", "recommendation_skips"}  # "isn't worse than", "a skip isn't a dislike"
    for key, item in registry.DEFINITIONS.items():
        if item.group == "taste" and key not in allowed:
            assert not (found := BANNED.search(f"{item.label} {item.sentence}")), (
                f"{key}: {found.group(0) if found else ''}"
            )


def test_the_notes_say_what_the_numbers_are_not() -> None:
    assert "nothing about you as a person" in sentences.NOTES["taste"]
    assert "not how you feel" in sentences.NOTES["sound"]
    assert "isn't worse" in sentences.NOTES["diversity"]


@pytest.mark.parametrize(
    ("value", "text"), [(12.0, "12"), (12.5, "12.5"), (0.0, "0"), (100.0, "100"), (10.04, "10")]
)
def test_numbers_in_sentences(value: float, text: str) -> None:
    assert sentences.number(value) == text
    assert sentences.say("exploration", percent=value) == f"{text} % of the songs you played were new to you."
