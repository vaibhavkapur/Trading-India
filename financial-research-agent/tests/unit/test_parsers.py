import pytest

from research_agent.adapters.parsers import ParseFailure, parse_document

HTML = b"""<html><head><title>ignored</title><style>p {color: red}</style><script>var x = "1,000";</script></head>
<body><h1>Sample Limited</h1><p>(Rs. in Lakhs)</p>
<table><caption>Consolidated results</caption>
<thead><tr><th rowspan="2">Particulars</th><th colspan="2">Quarter ended</th><th>Year ended</th></tr>
<tr><th>31.03.2025</th><th>31.12.2024</th><th>31.03.2025</th></tr></thead>
<tbody><tr><td>Revenue from operations</td><td>1,000.50</td><td>(20.00)</td><td>4,000.00</td></tr>
<tr><td>Net profit<td>10.00<td>-<td>40.00
</tbody></table><p>Note one &amp; only.</p></body></html>"""


def test_html_tables_expand_spans_and_combine_header_rows() -> None:
    parsed = parse_document("text/html", HTML)
    (table,) = parsed.tables
    assert table.caption == "Consolidated results"
    assert table.columns == (
        "Particulars",
        "Quarter ended 31.03.2025",
        "Quarter ended 31.12.2024",
        "Year ended 31.03.2025",
    )
    assert [row.cells for row in table.rows] == [
        ("Revenue from operations", "1,000.50", "(20.00)", "4,000.00"),
        ("Net profit", "10.00", "-", "40.00"),  # unclosed cells and rows are still read
    ]
    assert "(Rs. in Lakhs)" in table.context


def test_every_row_and_block_is_an_exact_span_of_the_canonical_text() -> None:
    parsed = parse_document("text/html", HTML)
    for row in parsed.tables[0].rows:
        span = parsed.canonical_text[row.start : row.end]
        assert span.startswith("| " + row.cells[0])
        assert all(cell in span for cell in row.cells)
    texts = [parsed.canonical_text[b.start : b.end] for b in parsed.blocks]
    assert "Sample Limited" in texts
    assert "Note one & only." in texts
    assert all(texts), "no empty blocks"


def test_script_style_and_head_content_never_reach_the_canonical_text() -> None:
    text = parse_document("text/html", HTML).canonical_text
    assert "var x" not in text
    assert "color: red" not in text
    assert "ignored" not in text


def test_parsing_is_deterministic() -> None:
    assert parse_document("text/html", HTML) == parse_document("text/html", HTML)


def test_plain_text_pipe_tables() -> None:
    raw = (
        b"Sample Traders Limited\n\n"
        b"Statement of results (Rs. in Crore)\n\n"
        b"| Particulars | Quarter ended 31.03.2025 | Year ended 31.03.2025 |\n"
        b"|---|---|---|\n"
        b"| Revenue from operations | 12.5 | 50.0 |\n\n"
        b"The results were approved by the Board.\n"
    )
    parsed = parse_document("text/plain", raw)
    (table,) = parsed.tables
    assert table.columns == ("Particulars", "Quarter ended 31.03.2025", "Year ended 31.03.2025")
    assert table.rows[0].cells == ("Revenue from operations", "12.5", "50.0")
    assert any("Rs. in Crore" in line for line in table.context)


@pytest.mark.parametrize(
    ("media_type", "raw", "code"),
    [
        ("application/pdf", b"%PDF-1.7", "unsupported_media_type"),
        ("application/vnd.ms-excel", b"\xd0\xcf", "unsupported_media_type"),
        ("text/html", b"\xff\xfe\x00bad", "undecodable_content"),
        ("text/plain", b"   \n  ", "empty_document"),
        ("text/html", b"<html><body><script>1</script></body></html>", "empty_document"),
    ],
)
def test_unreadable_content_fails_with_a_reason(media_type: str, raw: bytes, code: str) -> None:
    with pytest.raises(ParseFailure) as caught:
        parse_document(media_type, raw)
    assert caught.value.code == code


def test_oversized_spans_do_not_explode() -> None:
    raw = b"<table><tr><th colspan='100000'>A</th></tr><tr><td rowspan='100000'>1</td></tr></table>"
    parsed = parse_document("text/html", raw)
    assert len(parsed.tables[0].columns) <= 60
    assert len(parsed.canonical_text) < 10_000
