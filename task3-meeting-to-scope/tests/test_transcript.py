from __future__ import annotations

from pathlib import Path

import pytest

from scoper.transcript import TranscriptError, parse_transcript, quote_is_real, split_turns

FILLER = "we talked about many things that matter for the new website and the team was happy with all of it in the end, which was nice to hear after such a long week"
SAMPLES = Path(__file__).parent.parent / "samples"


@pytest.mark.parametrize("line", [
    "Maria: {}", "[00:01:02] Maria: {}", "Maria (00:01:02): {}", "00:01:02 Maria: {}", "Maria  0:03\n{}", "<v Maria>{}</v>",
])
def test_common_formats(line: str) -> None:
    raw = f"{line.format(FILLER)}\nJohn Smith: {FILLER}\n"
    assert [(t.speaker, t.text) for t in parse_transcript(raw)] == [("Maria", FILLER), ("John Smith", FILLER)]


def test_srt_numbers_and_times_are_dropped_and_cues_joined() -> None:
    raw = f"1\n00:00:01,000 --> 00:00:02,000\nMaria: {FILLER}\n\n2\n00:00:02,000 --> 00:00:04,000\nMaria: and one more\n"
    turns = parse_transcript(raw)
    assert len(turns) == 1 and turns[0].text == f"{FILLER} and one more"


def test_a_sentence_with_a_colon_is_not_a_speaker() -> None:
    turns = parse_transcript(f"Maria: {FILLER}\nand one more thing: we need a map\nJohn: {FILLER}\nMaria: ok")
    assert {t.speaker for t in turns} == {"Maria", "John"}
    assert "one more thing: we need a map" in turns[0].text


def test_text_without_speakers_still_works_and_is_cut_into_turns() -> None:
    turns = parse_transcript((FILLER + ". ") * 60)
    assert len(turns) > 5 and all(len(t.text.split()) <= 150 for t in turns)


@pytest.mark.parametrize("raw", ["", "   \n\n", "Maria: hi"])
def test_too_short(raw: str) -> None:
    with pytest.raises(TranscriptError, match="too short"):
        parse_transcript(raw)


def test_too_long() -> None:
    with pytest.raises(TranscriptError, match="too long"):
        parse_transcript("word " * 1000, max_chars=100)


def test_long_transcript_parts_overlap_and_cover_everything() -> None:
    turns = parse_transcript("\n".join(f"{'Maria' if n % 2 else 'John'}: number {n} {FILLER}" for n in range(400)))
    parts = split_turns(turns, 1200, 4)
    assert len(parts) > 5
    assert {t.n for p in parts for t in p} == {t.n for t in turns}
    assert all(b[0].n == a[-1].n - 3 for a, b in zip(parts, parts[1:], strict=False))
    assert all(sum(len(t.text.split()) for t in p) <= 1200 for p in parts)


def test_quote_check() -> None:
    turns = parse_transcript(f"Maria: {FILLER}\nJohn: I'd like a map, please.")
    assert quote_is_real("i'd like a MAP please", 2, turns)
    assert quote_is_real("like a map", 1, turns)  # one turn off is fine
    assert not quote_is_real("I'd like a shop", 2, turns)
    assert not quote_is_real("...", 2, turns)


def test_samples_parse() -> None:
    for f in SAMPLES.iterdir():
        assert len(parse_transcript(f.read_text(encoding="utf8"))) > 10
