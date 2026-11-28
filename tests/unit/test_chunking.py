import itertools

from app.chunking import (
    CHARS_PER_TOKEN,
    chunk_document,
    chunk_sections,
    estimate_tokens,
    split_markdown_sections,
)


def test_estimate_tokens():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2


def test_markdown_sections_keep_heading_path():
    text = (
        "Intro line\n\n# Guide\n\nAbout.\n\n## Install\n\nRun it.\n\n## Use\n\nCall it.\n# Other\nX"
    )
    sections = split_markdown_sections(text)
    assert [(s.heading, s.text) for s in sections] == [
        ("", "Intro line"),
        ("Guide", "About."),
        ("Guide > Install", "Run it."),
        ("Guide > Use", "Call it."),
        ("Other", "X"),
    ]


def test_headings_inside_code_fences_are_ignored():
    text = "# Real\n\n```bash\n# not a heading\necho hi\n```\n"
    sections = split_markdown_sections(text)
    assert len(sections) == 1
    assert "# not a heading" in sections[0].text


def test_small_document_is_one_chunk():
    chunks = chunk_document("Hello world.\n\nSecond paragraph.", kind="text")
    assert len(chunks) == 1
    assert chunks[0].content == "Hello world.\n\nSecond paragraph."
    assert chunks[0].ord == 0


def test_chunks_respect_size_and_overlap():
    paragraphs = [f"Paragraph {i} " + "word " * 60 for i in range(30)]
    chunks = chunk_document(
        "\n\n".join(paragraphs), kind="text", chunk_tokens=200, overlap_tokens=40
    )
    assert len(chunks) > 3
    for c in chunks:
        assert len(c.content) <= 200 * CHARS_PER_TOKEN
    # every chunk after the first starts with text carried over from the previous one
    for prev, cur in itertools.pairwise(chunks):
        head = cur.content[:40]
        assert head in prev.content
    # nothing is lost
    joined = " ".join(c.content for c in chunks)
    for i in range(30):
        assert f"Paragraph {i} " in joined
    assert [c.ord for c in chunks] == list(range(len(chunks)))


def test_long_paragraph_without_breaks_is_hard_split():
    text = "x" * 5000
    chunks = chunk_document(text, kind="text", chunk_tokens=200, overlap_tokens=20)
    assert all(len(c.content) <= 800 for c in chunks)
    assert sum(len(c.content.replace("\n", "")) for c in chunks) >= 5000


def test_long_paragraph_splits_on_sentences():
    text = " ".join(f"Sentence number {i} ends here." for i in range(200))
    chunks = chunk_document(text, kind="text", chunk_tokens=100, overlap_tokens=10)
    assert len(chunks) > 5
    assert all(c.content.rstrip().endswith(".") for c in chunks)


def test_pdf_pages_become_sections():
    chunks = chunk_document("Page one text\fPage two text\f\f", kind="pdf")
    assert [(c.heading, c.content) for c in chunks] == [
        ("Page 1", "Page one text"),
        ("Page 2", "Page two text"),
    ]


def test_embedding_input_includes_heading():
    [chunk] = chunk_document("# Title\n\nBody", kind="markdown")
    assert chunk.embedding_input == "Title\n\nBody"


def test_empty_input_gives_no_chunks():
    assert chunk_document("  \n\n ", kind="markdown") == []
    assert chunk_sections([]) == []


def test_overlap_must_be_smaller_than_chunk():
    import pytest

    with pytest.raises(ValueError, match="overlap"):
        chunk_sections([], chunk_tokens=100, overlap_tokens=100)
