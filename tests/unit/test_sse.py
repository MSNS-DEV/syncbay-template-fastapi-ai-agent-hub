import json

import pytest

from app.sse import comment, delta_text, format_event, iter_sse_data


def test_format_event_frames_json_on_one_line():
    frame = format_event("token", {"t": "line1\nline2 ü"})
    assert frame.endswith(b"\n\n")
    lines = frame.decode().split("\n")
    assert lines[0] == "event: token"
    assert lines[1].startswith("data: ")
    assert json.loads(lines[1][6:]) == {"t": "line1\nline2 ü"}
    assert lines[2:] == ["", ""]


def test_format_event_rejects_bad_names():
    with pytest.raises(ValueError, match="event name"):
        format_event("a\nb", {})
    with pytest.raises(ValueError, match="event name"):
        format_event("", {})


def test_comment():
    assert comment("hi") == b": hi\n\n"


async def _lines(items):
    for item in items:
        yield item


async def collect(lines):
    return [d async for d in iter_sse_data(_lines(lines))]


async def test_iter_sse_data_parses_frames():
    lines = [
        ": keep-alive",
        'data: {"a":1}',
        "",
        "event: x",
        "data:first",
        "data: second\r",
        "",
        "",
        "data: [DONE]",
    ]
    assert await collect(lines) == ['{"a":1}', "first\nsecond", "[DONE]"]


def test_delta_text():
    assert delta_text({"choices": [{"delta": {"content": "hi"}}]}) == "hi"
    assert delta_text({"choices": [{"delta": {"role": "assistant"}}]}) == ""
    assert delta_text({"choices": []}) == ""
    assert delta_text({"choices": ["x"]}) == ""
    assert delta_text({}) == ""
    assert delta_text({"choices": [{"delta": {"content": None}}]}) == ""
