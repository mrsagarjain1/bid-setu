"""Text cleaning of tender PDFs and the page-aware chunker."""

from __future__ import annotations

import pytest

from bid_setu.ingest.chunker import PageInput, chunk_pages, detect_heading
from bid_setu.ingest.cleaning import clean_line, clean_page_text, strip_repeated_lines

# ----------------------------------------------------------------------------- cleaning


def test_clean_line_removes_legacy_font_noise_and_collapses_spaces():
    noisy = "भारत सरकार  \u0100\u0102\u0192\u01a0  Government\u00a0of\u200b India \ue001"
    assert clean_line(noisy) == "Government of India"


def test_clean_line_keeps_ordinary_accents_and_currency_signs():
    assert clean_line("Café price ₹ 4,24,800 (±5%)") == "Café price ₹ 4,24,800 (±5%)"


def test_clean_page_text_turns_space_only_lines_into_paragraph_breaks():
    raw = "23 \nSECTION-7 \n \nDATASHEET \nSl. No. \n \n . . . \n \nBID Due Date \n"
    cleaned = clean_page_text(raw)
    assert cleaned == "23\nSECTION-7\n\nDATASHEET\nSl. No.\n\nBID Due Date"
    assert "\n\n\n" not in cleaned


def test_clean_page_text_of_a_blank_or_symbol_page_is_empty():
    assert clean_page_text(" \n \n") == ""
    assert clean_page_text("-----\n.....\n( )") == ""


def test_strip_repeated_lines_removes_running_headers_and_page_numbers():
    pages = [
        f"NHIDCL tender document\nBody of page {n} has its own words here\nPage {n} of 12"
        for n in range(1, 13)
    ]
    cleaned = strip_repeated_lines(pages)
    assert all("NHIDCL tender document" not in page for page in cleaned)
    assert all("of 12" not in page for page in cleaned)
    assert cleaned[4] == "Body of page 5 has its own words here"


def test_strip_repeated_lines_leaves_short_documents_alone():
    pages = ["Header\nBody one", "Header\nBody two"]
    assert strip_repeated_lines(pages) == pages


def test_strip_repeated_lines_keeps_a_line_that_repeats_only_in_the_middle():
    pages = [f"Title {n}\nShared clause text\nFooter" for n in range(10)]
    pages = [p.replace("Shared clause text", "Line A\nShared clause text\nLine B") for p in pages]
    cleaned = strip_repeated_lines(pages)
    assert all("Shared clause text" in page for page in cleaned)


# ----------------------------------------------------------------------------- chunker


def _words(count: int, prefix: str = "w") -> str:
    return " ".join(f"{prefix}{i}" for i in range(count))


def test_chunk_pages_respects_size_overlap_and_page_ranges():
    pages = [PageInput(page_no=n, text=_words(180, f"p{n}_")) for n in range(1, 6)]
    chunks = chunk_pages(pages, max_words=300, overlap_words=60)
    assert len(chunks) >= 3
    assert all(c.word_count <= 300 for c in chunks)
    assert chunks[0].page_start == 1
    assert chunks[-1].page_end == 5
    assert [c.index for c in chunks] == list(range(len(chunks)))
    # consecutive chunks share words (the overlap)
    first_tail = set(chunks[0].text.split()[-60:])
    assert first_tail & set(chunks[1].text.split())


def test_chunk_pages_keeps_heading_of_the_clause_a_chunk_starts_under():
    text = "2.12 Bid security\n" + _words(140) + "\n\n3.1 Performance security\n" + _words(140, "q")
    chunks = chunk_pages([PageInput(page_no=49, text=text)], max_words=150, overlap_words=30)
    assert chunks[0].heading == "2.12 Bid security"
    assert chunks[1].heading == "3.1 Performance security"
    assert "2.12 Bid security" in chunks[0].text


def test_chunk_pages_marks_chunks_that_contain_ocr_pages():
    pages = [
        PageInput(page_no=1, text=_words(50), ocr=False),
        PageInput(page_no=2, text=_words(50, "o"), ocr=True),
    ]
    (chunk,) = chunk_pages(pages, max_words=500, overlap_words=50)
    assert chunk.from_ocr is True
    assert (chunk.page_start, chunk.page_end) == (1, 2)


def test_chunk_pages_splits_a_paragraph_longer_than_the_limit():
    giant = ". ".join(_words(20, f"s{i}_") for i in range(40))
    chunks = chunk_pages([PageInput(page_no=3, text=giant)], max_words=200, overlap_words=40)
    assert len(chunks) > 3
    assert all(c.word_count <= 200 for c in chunks)
    assert all(c.page_start == c.page_end == 3 for c in chunks)


def test_chunk_pages_skips_empty_pages_and_handles_no_text():
    assert chunk_pages([PageInput(page_no=1, text=""), PageInput(page_no=2, text="  \n ")]) == []
    chunks = chunk_pages([PageInput(1, ""), PageInput(2, "Only words here to keep.")])
    assert len(chunks) == 1
    assert chunks[0].page_start == 2


def test_chunk_pages_rejects_overlap_that_is_not_smaller_than_the_size():
    with pytest.raises(ValueError):
        chunk_pages([PageInput(1, "text")], max_words=100, overlap_words=100)


def test_chunk_pages_never_loses_a_word():
    original = _words(1234)
    chunks = chunk_pages([PageInput(page_no=1, text=original)], max_words=400, overlap_words=80)
    seen = set()
    for chunk in chunks:
        seen.update(chunk.text.split())
    assert seen == set(original.split())


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (["2.12 Bid security"], "2.12 Bid security"),
        (["SECTION-7", "DATASHEET"], "SECTION-7"),
        (["DATASHEET"], "DATASHEET"),
        (["Annexure-IV Format of bank guarantee"], "Annexure-IV Format of bank guarantee"),
        (["The bidder shall submit the bid security along with the bid."], None),
        (["1.", "Invitation of RFP"], None),
        (["3.4.2", "Eligibility of bidders"], "3.4.2 Eligibility of bidders"),
    ],
)
def test_detect_heading(lines, expected):
    assert detect_heading(lines) == expected
