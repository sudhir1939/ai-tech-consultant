"""Turn a raw transcript into numbered turns, and cut long ones into overlapping parts.

Understands the common exports:
  Maria: hello                     Maria (00:01:02): hello          [00:01:02] Maria: hello
  Zoom/Teams .vtt and .srt         Otter style: "Maria  0:03" on its own line, text below
Text without any speaker names still works: each paragraph becomes a turn by "Unknown".
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

_TIME = r"\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?"
_NAME = r"[^\W\d_][\w.'’\- ]{0,38}?(?: ?\([^()\d\n][^()\n]{0,29}\))?"
_INLINE = re.compile(rf"^(?:[\[(]?{_TIME}[\])]?\s*[-–]?\s*)?(?P<name>{_NAME})\s*(?:[\[(]{_TIME}[\])])?\s*:\s+(?P<text>\S.*)$")
_HEADER = re.compile(rf"^(?P<name>{_NAME})\s+[\[(]?{_TIME}[\])]?$")
_VTT_VOICE = re.compile(r"^<v (?P<name>[^>]+)>(?P<text>.*?)(?:</v>)?$")
_SKIP = re.compile(rf"^(?:WEBVTT.*|NOTE\b.*|\d+|{_TIME}\s*-->.*)$")


_NOT_NAMES = {"note", "notes", "ps", "agenda", "date", "attendees", "participants", "subject", "time", "topic", "summary"}


class TranscriptError(ValueError):
    """The text cannot be used as a transcript. The message is shown to the user."""


@dataclass(frozen=True)
class Turn:
    n: int
    speaker: str
    text: str

    def render(self) -> str:
        return f"[{self.n}] {self.speaker}: {self.text}"


def _speaker_line(line: str) -> re.Match[str] | None:
    return _VTT_VOICE.match(line) or _INLINE.match(line) or _HEADER.match(line)


def _speakers(lines: list[str]) -> set[str]:
    """"One more thing: we need..." looks like a speaker line. A real speaker talks more than once,
    or at least looks like a name (up to 3 words, each with a capital)."""
    counts = Counter(m["name"].strip() for line in lines if not _SKIP.match(line) and (m := _speaker_line(line)))
    return {
        name for name, n in counts.items()
        if name.lower() not in _NOT_NAMES
        and (n > 1 or (len(name.split()) <= 3 and all(w[0].isupper() for w in re.findall(r"\w+", name))))
    }


def parse_transcript(raw: str, max_chars: int = 400_000) -> list[Turn]:
    if len(raw) > max_chars:
        raise TranscriptError(f"The transcript is too long ({len(raw):,} characters; the limit is {max_chars:,}).")
    lines = [line.strip() for line in raw.replace("\r\n", "\n").lstrip("\ufeff").split("\n")]
    speakers = _speakers(lines)
    turns: list[tuple[str, str]] = []
    speaker, parts = "", []

    def close() -> None:
        text = " ".join(" ".join(parts).split())
        if not text:
            return
        if turns and turns[-1][0] == (speaker or "Unknown") and speaker:
            turns[-1] = (turns[-1][0], f"{turns[-1][1]} {text}")  # caption files split one sentence over many cues
        else:
            turns.append((speaker or "Unknown", text))

    for line in lines:
        if not line or _SKIP.match(line):
            if not line and not speaker:
                close()
                parts = []
            continue
        match = _speaker_line(line)
        if match and match["name"].strip() in speakers:
            close()
            speaker = match["name"].strip()
            parts = [match.groupdict().get("text") or ""]
        else:
            parts.append(line)
    close()

    if sum(len(t.split()) for _, t in turns) < 30:
        raise TranscriptError("This is too short to be a meeting transcript (at least 30 words are needed).")
    pieces = [(s, piece) for s, text in turns for piece in _split_long(text)]
    return [Turn(i, s, t) for i, (s, t) in enumerate(pieces, 1)]


def _split_long(text: str, max_words: int = 150) -> list[str]:
    """A monologue, or a transcript without speaker names, must not become one giant turn."""
    pieces: list[str] = []
    current: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        words = sentence.split()
        for start in range(0, len(words), max_words):  # a "sentence" without any punctuation
            part = words[start : start + max_words]
            if current and len(current) + len(part) > max_words:
                pieces.append(" ".join(current))
                current = []
            current += part
    return [*pieces, " ".join(current)]


def split_turns(turns: list[Turn], chunk_words: int, overlap: int) -> list[list[Turn]]:
    """Parts of about `chunk_words` words. Each part repeats the last turns of the one before, so a
    request that runs across the cut is seen whole at least once."""
    total = sum(len(t.text.split()) for t in turns)
    parts = -(-total // chunk_words)  # rounded up
    chunk_words = min(chunk_words, total // max(parts, 1) + 60)  # equal parts, not full ones and a tiny rest
    chunks: list[list[Turn]] = []
    start = 0
    while start < len(turns):
        end, words = start, 0
        while end < len(turns) and (end == start or words + len(turns[end].text.split()) <= chunk_words):
            words += len(turns[end].text.split())
            end += 1
        chunks.append(turns[start:end])
        if end >= len(turns):
            break
        start = max(end - overlap, start + 1)
    return chunks


def _words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def quote_is_real(quote: str, turn_number: int, turns: list[Turn]) -> bool:
    """True if the client really said this, at that turn (or the one next to it)."""
    wanted = _words(quote)
    if not wanted:
        return False
    return wanted in _words(" ".join(t.text for t in turns if abs(t.n - turn_number) <= 1))
