"""Cleans text read from tender PDFs: garbled letterheads, stray symbols, repeated page headers."""

from __future__ import annotations

import re
from collections import Counter

_SPACES = re.compile(r"[ \t\u00a0\u2000-\u200a\u202f\u205f\u3000]+")
# Hindi letterheads in these PDFs use legacy fonts, so they come out as Devanagari and Latin
# Extended-A/B noise. Combining marks, zero-width characters and private-use symbols go with them.
_NOISE_CHARS = re.compile(
    "["
    "\u0900-\u097f"  # Devanagari
    "\u0100-\u024f"  # Latin Extended-A and B
    "\u0300-\u036f"  # combining diacritical marks
    "\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff\ufffd"  # zero-width and bidi controls
    "\ue000-\uf8ff"  # private use
    "]"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_DIGITS = re.compile(r"\d+")


def clean_line(line: str) -> str:
    """Remove noise characters and collapse spaces in one line."""
    line = _CONTROL.sub(" ", line)
    line = _NOISE_CHARS.sub("", line)
    return _SPACES.sub(" ", line).strip()


def clean_page_text(raw: str) -> str:
    """Clean one page: drop noise, keep line breaks, collapse runs of blank lines to one.

    PyMuPDF separates text blocks with lines that hold only a space, which become the blank lines
    that later mark paragraph boundaries.
    """
    out: list[str] = []
    previous_blank = True
    for original in raw.splitlines():
        line = clean_line(original)
        if line and not any(ch.isalnum() for ch in line):
            line = ""  # lines made only of dots, dashes or brackets
        if not line:
            if not previous_blank:
                out.append("")
            previous_blank = True
            continue
        out.append(line)
        previous_blank = False
    return "\n".join(out).strip()


def _signature(line: str) -> str:
    return _DIGITS.sub("#", line.casefold())


def strip_repeated_lines(pages: list[str], *, edge_lines: int = 3) -> list[str]:
    """Remove running headers and footers such as 'Page 75 of 149' from every page.

    A line counts as a header or footer when, ignoring digits, it sits within the first or last
    few lines of at least a third of the pages. Only documents of eight pages or more are touched.
    """
    if len(pages) < 8:
        return pages

    def edge_size(content_lines: int) -> int:
        # A header or footer is a few lines, never more than a third of the page.
        return min(edge_lines, content_lines // 3)

    split = [page.split("\n") for page in pages]
    appearances: Counter[str] = Counter()
    for lines in split:
        seen: set[str] = set()
        content = [line for line in lines if line.strip()]
        size = edge_size(len(content))
        if size:
            for line in [*content[:size], *content[-size:]]:
                seen.add(_signature(line))
        appearances.update(seen)

    threshold = max(4, len(pages) // 3)
    repeated = {sig for sig, count in appearances.items() if count >= threshold and sig.strip()}
    if not repeated:
        return pages

    cleaned: list[str] = []
    for lines in split:
        positions = [i for i, line in enumerate(lines) if line.strip()]
        size = edge_size(len(positions))
        edge_positions = set(positions[:size]) | set(positions[-size:]) if size else set()
        kept = [
            line
            for i, line in enumerate(lines)
            if not (i in edge_positions and _signature(line) in repeated)
        ]
        text = "\n".join(kept)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        cleaned.append(text)
    return cleaned
