"""Splits the pages of one document into overlapping chunks that remember their pages and clause."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class PageInput:
    page_no: int
    text: str
    ocr: bool = False


@dataclass(frozen=True)
class ChunkDraft:
    index: int
    page_start: int
    page_end: int
    heading: str | None
    text: str
    word_count: int
    from_ocr: bool


@dataclass
class _Segment:
    page: int
    text: str
    words: list[str]
    heading: str | None
    ocr: bool
    overlap: bool = False


_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")
_SENTENCE_BREAK = re.compile(r"(?<=[.!?;:])\s+(?=[A-Z0-9(\[])")
_PURE_NUMBER = re.compile(r"^\d+(?:\.\d+)+\.?$")
_NUMBERED_HEADING = re.compile(r"^(?:\d+\.){1,5}\d*\s+\S")
_KEYWORD_HEADING = re.compile(
    r"^(?i:section|appendix|annex(?:ure)?|schedule|part|chapter|form)[\s\-–:]*"
    r"(?:[0-9]{1,3}|[IVXL]{1,6}|[A-Z]{1,2})(?:[\-\s(:]|$)"
)


def _is_caps_heading(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return len(letters) >= 4 and all(c.isupper() for c in letters) and len(text) <= 80


def detect_heading(lines: Sequence[str]) -> str | None:
    """Return the clause or section title that a paragraph starts with, if it starts with one."""
    if not lines:
        return None
    first = lines[0].strip()
    if _PURE_NUMBER.match(first) and len(lines) >= 2 and len(lines[1].split()) <= 12:
        candidate = f"{first} {lines[1].strip()}"
    else:
        candidate = first
    candidate = candidate.rstrip(": ").strip()
    words = candidate.split()
    if not 1 <= len(words) <= 14 or len(candidate) > 110:
        return None
    if _NUMBERED_HEADING.match(candidate) and not candidate.endswith("."):
        return candidate
    if _KEYWORD_HEADING.match(candidate) and len(words) <= 10 and not candidate.endswith("."):
        return candidate
    if _is_caps_heading(candidate) and len(words) <= 10:
        return candidate
    return None


def _split_long(segment: _Segment, limit: int) -> Iterator[_Segment]:
    """Split a segment longer than `limit` words at sentence ends, then at words as a last resort."""
    if len(segment.words) <= limit:
        yield segment
        return
    pieces: list[list[str]] = []
    current: list[str] = []
    for sentence in _SENTENCE_BREAK.split(segment.text):
        sentence_words = sentence.split()
        if not sentence_words:
            continue
        if len(sentence_words) > limit:
            if current:
                pieces.append(current)
                current = []
            for start in range(0, len(sentence_words), limit):
                pieces.append(sentence_words[start : start + limit])
            continue
        if len(current) + len(sentence_words) > limit:
            pieces.append(current)
            current = []
        current.extend(sentence_words)
    if current:
        pieces.append(current)
    for words in pieces:
        yield _Segment(
            page=segment.page,
            text=" ".join(words),
            words=words,
            heading=segment.heading,
            ocr=segment.ocr,
        )


def _segments(pages: Sequence[PageInput], limit: int) -> Iterator[_Segment]:
    heading: str | None = None
    for page in pages:
        if not page.text.strip():
            continue
        for paragraph in _PARAGRAPH_BREAK.split(page.text):
            lines = [line.strip() for line in paragraph.split("\n") if line.strip()]
            if not lines:
                continue
            found = detect_heading(lines)
            if found:
                heading = found
            text = "\n".join(lines)
            yield from _split_long(
                _Segment(
                    page=page.page_no,
                    text=text,
                    words=text.split(),
                    heading=heading,
                    ocr=page.ocr,
                ),
                limit,
            )


def _overlap_tail(segments: Sequence[_Segment], count: int) -> list[_Segment]:
    """The last `count` words of a finished chunk, to start the next chunk with."""
    if count <= 0:
        return []
    tail: list[_Segment] = []
    remaining = count
    for segment in reversed(segments):
        if remaining <= 0:
            break
        if len(segment.words) <= remaining:
            tail.insert(
                0,
                _Segment(
                    segment.page, segment.text, segment.words, segment.heading, segment.ocr, True
                ),
            )
            remaining -= len(segment.words)
        else:
            part = segment.words[-remaining:]
            tail.insert(
                0,
                _Segment(segment.page, " ".join(part), part, segment.heading, segment.ocr, True),
            )
            remaining = 0
    return tail


def _finalize(index: int, segments: Sequence[_Segment]) -> ChunkDraft:
    fresh = [s for s in segments if not s.overlap]
    lead = fresh[0] if fresh else segments[0]
    text = "\n\n".join(s.text for s in segments)
    return ChunkDraft(
        index=index,
        page_start=min(s.page for s in segments),
        page_end=max(s.page for s in segments),
        heading=lead.heading,
        text=text,
        word_count=sum(len(s.words) for s in segments),
        from_ocr=any(s.ocr for s in segments),
    )


def chunk_pages(
    pages: Sequence[PageInput],
    *,
    max_words: int = 500,
    overlap_words: int = 100,
) -> list[ChunkDraft]:
    """Cut pages into chunks of at most `max_words` words that overlap by `overlap_words`.

    Paragraphs stay whole where they can. Each chunk records the first and last PDF page it
    covers and the clause or section heading it starts under.
    """
    if overlap_words >= max_words:
        raise ValueError("overlap_words must be smaller than max_words")
    segment_limit = max_words - overlap_words
    chunks: list[ChunkDraft] = []
    buffer: list[_Segment] = []
    buffer_words = 0

    for segment in _segments(pages, segment_limit):
        if buffer and buffer_words + len(segment.words) > max_words:
            chunks.append(_finalize(len(chunks), buffer))
            buffer = _overlap_tail(buffer, overlap_words)
            buffer_words = sum(len(s.words) for s in buffer)
        buffer.append(segment)
        buffer_words += len(segment.words)

    if any(not s.overlap for s in buffer):
        chunks.append(_finalize(len(chunks), buffer))
    return chunks
