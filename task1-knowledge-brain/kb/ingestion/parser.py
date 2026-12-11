"""Turn one help-center article page (HTML) into clean, structured data.

We keep only <article id="article-body"> and throw away menus, banners and
footers, because that noise would pollute search later.

The body becomes markdown-like text:
    ## Heading
    Paragraph text
    - list item
    cell | cell | cell
    [IMAGE 1]
The [IMAGE n] markers keep each screenshot in its place, so we know which
heading it sits under and what text surrounds it.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin

from bs4 import BeautifulSoup, NavigableString, Tag

CONTEXT_CHARS = 300  # how much text before/after an image we keep
SKIP_TAGS = {"script", "style", "noscript", "iframe", "svg", "button", "form"}
BLOCK_TAGS = {"p", "div", "section", "blockquote", "pre", "ul", "ol", "table", "br", "hr"}


@dataclass
class ParsedImage:
    position: int
    src: str
    alt: str
    section: str
    context_before: str = ""
    context_after: str = ""


@dataclass
class ParsedArticle:
    article_id: str
    url: str
    title: str
    category: str | None
    folder: str | None
    body_text: str
    images: list[ParsedImage] = field(default_factory=list)

    @property
    def content_hash(self) -> str:
        """Same text + same images -> same hash. Used to skip unchanged articles."""
        raw = self.title + "\n" + self.body_text + "\n" + "\n".join(i.src for i in self.images)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ParseError(ValueError):
    """The page does not look like an article (layout changed, or an error page)."""


def parse_article(html: str, url: str, article_id: str) -> ParsedArticle:
    soup = BeautifulSoup(html, "lxml")
    body = soup.find("article", id="article-body")
    if not isinstance(body, Tag):
        raise ParseError(f"No article body found at {url}")

    title_tag = body.find("h1")
    title = _clean(title_tag.get_text(" ")) if isinstance(title_tag, Tag) else ""
    if not title:
        raise ParseError(f"No title found at {url}")

    # Remove parts of the body that are not content.
    for junk in body.select("h1, p.the-article-link"):
        junk.decompose()

    category, folder = _breadcrumb(soup)

    images: list[ParsedImage] = []
    out: list[str] = []
    _render(body, out, images, base_url=url, section=title)
    text = _tidy("".join(out))
    _attach_image_context(text, images)

    return ParsedArticle(article_id, url, title, category, folder, text, images)


def _breadcrumb(soup: BeautifulSoup) -> tuple[str | None, str | None]:
    """Breadcrumb looks like: Solution home > Section: Emails > Email Accounts > Article."""
    crumbs = soup.select(".breadcrumb a")
    names = [_clean(a.get_text(" ")) for a in crumbs]
    category = names[1].removeprefix("Section:").strip() if len(names) > 1 else None
    folder = names[2] if len(names) > 2 else None
    return category or None, folder or None


def _render(
    node: Tag, out: list[str], images: list[ParsedImage], base_url: str, section: str
) -> str:
    """Walk the HTML tree in reading order and write text into `out`.

    Returns the current section heading, so images know where they are.
    """
    for child in node.children:
        if isinstance(child, NavigableString):
            out.append(re.sub(r"\s+", " ", str(child)))
            continue
        if not isinstance(child, Tag) or child.name in SKIP_TAGS:
            continue

        name = child.name
        if name in {"h2", "h3", "h4", "h5"}:
            heading = _clean(child.get_text(" "))
            if heading:
                level = int(name[1])
                out.append(f"\n\n{'#' * level} {heading}\n\n")
                section = heading
        elif name == "img":
            _add_image(child, out, images, base_url, section)
        elif name == "li":
            out.append("\n- ")
            section = _render(child, out, images, base_url, section)
        elif name == "tr":
            cells = [_clean(c.get_text(" ")) for c in child.find_all(["th", "td"])]
            out.append("\n" + " | ".join(cells))
            for img in child.find_all("img"):  # screenshots inside tables still count
                _add_image(img, out, images, base_url, section)
        else:
            if name in BLOCK_TAGS:
                out.append("\n")
            section = _render(child, out, images, base_url, section)
            if name in BLOCK_TAGS:
                out.append("\n")
    return section


def _add_image(
    img: Tag, out: list[str], images: list[ParsedImage], base_url: str, section: str
) -> None:
    src = img.get("data-src") or img.get("src") or ""
    if not isinstance(src, str) or not src or src.startswith("data:"):
        return  # inline/embedded images have no URL we can cite
    pos = len(images) + 1
    alt = img.get("alt")
    images.append(ParsedImage(pos, urljoin(base_url, src), alt if isinstance(alt, str) else "", section))
    out.append(f"\n[IMAGE {pos}]\n")


def _attach_image_context(text: str, images: list[ParsedImage]) -> None:
    for img in images:
        marker = f"[IMAGE {img.position}]"
        idx = text.find(marker)
        if idx == -1:
            continue
        before = re.sub(r"\[IMAGE \d+\]", "", text[:idx])
        after = re.sub(r"\[IMAGE \d+\]", "", text[idx + len(marker) :])
        img.context_before = _clean(before)[-CONTEXT_CHARS:]
        img.context_after = _clean(after)[:CONTEXT_CHARS]


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\xa0", " ")).strip()


def _tidy(s: str) -> str:
    s = s.replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in s.splitlines()]
    s = "\n".join(lines)
    s = re.sub(r"\n- \n", "\n", s)  # empty list items
    return re.sub(r"\n{3,}", "\n\n", s).strip()
