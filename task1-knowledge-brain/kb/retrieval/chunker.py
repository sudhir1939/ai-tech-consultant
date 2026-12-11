"""Split articles into chunks that can be searched on their own.

Two strategies, so we can measure which one finds answers better (see EVALS.md):

  "heading" (default) - one chunk per section (## heading). Steps stay with their
                        heading. Tiny sections are merged into the next one so a
                        lone "IMPORTANT:" line is not a chunk by itself. Long
                        sections are split at paragraph breaks, repeating the
                        last paragraph as overlap so context is not lost.
  "fixed"             - plain windows of N characters with overlap. Simple baseline.

Every chunk carries its article title, category, folder and section heading, and
screenshot markers are replaced by the screenshot's description (when we have one),
so text and images are searchable together.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_CHARS = 1500
MIN_CHARS = 200
FIXED_SIZE = 800
FIXED_OVERLAP = 150

HEADING_RE = re.compile(r"^(#{2,5}) (.+)$", re.MULTILINE)
IMAGE_RE = re.compile(r"\[IMAGE (\d+)\]")


@dataclass(frozen=True)
class ArticleForChunking:
    article_id: str
    title: str
    category: str | None
    folder: str | None
    body_text: str
    image_descriptions: dict[int, str] = field(default_factory=dict)  # position -> text


@dataclass(frozen=True)
class Chunk:
    chunk_id: str  # "<article_id>:<n>", stable while the article is unchanged
    article_id: str
    position: int
    section: str
    text: str  # what we show and give to the model
    embed_text: str  # text + title/section header, used for search
    image_positions: tuple[int, ...]


def chunk_article(article: ArticleForChunking, strategy: str = "heading") -> list[Chunk]:
    if strategy == "heading":
        pieces = _by_heading(article.body_text, article.title)
    elif strategy == "fixed":
        pieces = [(article.title, p) for p in _fixed_windows(article.body_text)]
    else:
        raise ValueError(f"Unknown chunking strategy: {strategy}")

    chunks: list[Chunk] = []
    for n, (section, raw) in enumerate(pieces):
        positions = tuple(int(m) for m in IMAGE_RE.findall(raw))
        text = IMAGE_RE.sub(lambda m: _image_text(int(m.group(1)), article), raw).strip()
        if not text:
            continue
        where = " > ".join(x for x in (article.category, article.folder) if x)
        header = f"{article.title}\nSection: {section}\n" + (f"Topic: {where}\n" if where else "")
        chunks.append(
            Chunk(
                chunk_id=f"{article.article_id}:{n}",
                article_id=article.article_id,
                position=n,
                section=section,
                text=text,
                embed_text=header + "\n" + text,
                image_positions=positions,
            )
        )
    return chunks


def _image_text(position: int, article: ArticleForChunking) -> str:
    desc = article.image_descriptions.get(position)
    return f"[Screenshot {position}: {desc}]" if desc else f"[Screenshot {position}]"


def _by_heading(body: str, title: str) -> list[tuple[str, str]]:
    # 1. Cut the body at every heading line.
    sections: list[tuple[str, str]] = []
    last_end, current = 0, title
    for m in HEADING_RE.finditer(body):
        sections.append((current, body[last_end : m.start()]))
        current, last_end = m.group(2).strip(), m.end()
    sections.append((current, body[last_end:]))
    sections = [(h, t.strip()) for h, t in sections if t.strip()]

    # 2. Merge tiny sections into the next one (keeps notes with the steps they belong to).
    merged: list[tuple[str, str]] = []
    carry_heading, carry_text = "", ""
    for heading, text in sections:
        if carry_text:
            heading, text = carry_heading, f"{carry_text}\n\n## {heading}\n\n{text}"
            carry_text = ""
        if len(text) < MIN_CHARS:
            carry_heading, carry_text = heading, text
            continue
        merged.append((heading, text))
    if carry_text:
        if merged:
            h, t = merged[-1]
            merged[-1] = (h, f"{t}\n\n{carry_text}")
        else:
            merged.append((carry_heading, carry_text))

    # 3. Split sections that are too long, at paragraph breaks, with one paragraph overlap.
    result: list[tuple[str, str]] = []
    for heading, text in merged:
        result.extend((heading, part) for part in _split_long(text))
    return result


def _split_long(text: str) -> list[str]:
    if len(text) <= MAX_CHARS:
        return [text]
    paragraphs = [p for p in text.split("\n\n") if p.strip()]
    parts: list[str] = []
    current: list[str] = []
    for para in paragraphs:
        if current and len("\n\n".join([*current, para])) > MAX_CHARS:
            parts.append("\n\n".join(current))
            current = [current[-1]]  # overlap: repeat the last paragraph
        current.append(para)
    if current:
        parts.append("\n\n".join(current))
    return parts


def _fixed_windows(text: str) -> list[str]:
    step = FIXED_SIZE - FIXED_OVERLAP
    return [text[i : i + FIXED_SIZE] for i in range(0, max(len(text), 1), step) if text[i : i + FIXED_SIZE].strip()]
