import pytest

from app.extract import ExtractionError, _pdf_text, clean_filename, extract, kind_for, title_from
from tests.pdf_util import make_pdf

MB = 1024 * 1024


def test_kinds():
    assert kind_for("a.MD") == "markdown"
    assert kind_for("notes.markdown") == "markdown"
    assert kind_for("a.txt") == "text"
    assert kind_for("x.pdf") == "pdf"
    with pytest.raises(ExtractionError, match="Unsupported"):
        kind_for("evil.exe")
    with pytest.raises(ExtractionError):
        kind_for("noext")


def test_filenames_and_titles():
    assert clean_filename("../../etc/passwd.txt") == "passwd.txt"
    assert clean_filename("C:\\Users\\me\\doc.md") == "doc.md"
    assert clean_filename("a\x00b\n.md") == "ab.md"
    assert clean_filename("") == "document"
    assert title_from("my_great-notes.md") == "my great notes"
    assert title_from("x.md", "intro\n# The Manual #\n", "markdown") == "The Manual"
    assert title_from("x.txt", "# Not used", "text") == "x"


def test_text_and_markdown():
    e = extract("a.md", "# Hi\n\nbody ✓".encode(), max_bytes=MB)
    assert (e.kind, e.content_type, e.text) == ("markdown", "text/markdown", "# Hi\n\nbody ✓")
    assert extract("a.txt", b"\xef\xbb\xbfbom", max_bytes=MB).text == "bom"
    assert extract("a.txt", "caf\xe9".encode("latin-1"), max_bytes=MB).text == "café"
    assert extract("a.txt", "hi".encode("utf-16"), max_bytes=MB).text == "hi"


@pytest.mark.parametrize(
    ("name", "data", "message"),
    [
        ("a.txt", b"", "empty"),
        ("a.txt", b"   \n ", "No text"),
        ("a.txt", b"x" * (MB + 1), "larger"),
        ("a.txt", b"\x00\x01binary", "binary"),
        ("a.pdf", b"not a pdf", "not a PDF"),
        ("a.pdf", b"%PDF-1.4 garbage", "could not be read"),
    ],
)
def test_rejections(name, data, message):
    with pytest.raises(ExtractionError, match=message):
        extract(name, data, max_bytes=MB)


def test_pdf_pages_are_separated_by_form_feeds():
    data = make_pdf([["Alpha line one", "Alpha (two)"], ["Beta page"]])
    e = extract("x.pdf", data, max_bytes=MB)
    assert e.kind == "pdf"
    assert e.text.split("\f") == ["Alpha line one\nAlpha (two)", "Beta page"]


def test_pdf_without_text_layer():
    with pytest.raises(ExtractionError, match="scanned"):
        extract("x.pdf", make_pdf([[]]), max_bytes=MB)


def test_pdf_text_is_capped_in_characters():
    pdf = make_pdf([["A" * 80] * 40] * 5)  # ~16 000 characters from a few KB
    assert len(_pdf_text(pdf, max_chars=MB)) > 10_000
    with pytest.raises(ExtractionError, match="more than 1,000 characters"):
        _pdf_text(pdf, max_chars=1000)


def test_pdf_extraction_has_a_time_budget():
    ticks = iter(range(100))
    pdf = make_pdf([["page"]] * 5)
    with pytest.raises(ExtractionError, match="too long"):
        _pdf_text(pdf, max_chars=MB, time_budget=2.5, clock=lambda: float(next(ticks)))
