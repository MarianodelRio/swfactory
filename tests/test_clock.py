"""Tests for swfactory.core.clock"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta

from swfactory.core.clock import iso, parse, parse_time, now


def test_iso_parse_roundtrip():
    """iso(epoch) then parse returns the same second in UTC."""
    import time
    epoch = time.time()
    ts = iso(epoch)
    parsed = parse(ts)
    assert parsed.second == int(epoch) % 60


def test_parse_raises_valueerror():
    """parse raises ValueError for text written any other way."""
    try:
        parse("2026-12-30 10:00")
        assert False, "Should have raised ValueError"
    except ValueError:
        pass


def test_parse_time_naive_string_utc():
    """parse_time gives a UTC-aware datetime for a naive ISO string."""
    result = parse_time("2026-12-30T10:00:00")
    assert result is not None
    assert result.tzinfo is not None
    assert result.tzinfo.utcoffset(result) == timedelta(0)


def test_parse_time_with_offset():
    """parse_time keeps a given offset (+02:00)."""
    result = parse_time("2026-12-30T10:00:00+02:00")
    assert result is not None
    assert result.tzinfo is not None
    # Should preserve the offset
    offset = result.tzinfo.utcoffset(result)
    assert offset is not None
    assert offset.total_seconds() == 2 * 3600


def test_parse_time_none_inputs():
    """parse_time returns None for non-string, empty string, and junk."""
    assert parse_time(None) is None
    assert parse_time("") is None
    assert parse_time("not-a-date") is None
    assert parse_time(12345) is None


def test_now_shape():
    """now returns a string matching the ISO format."""
    result = now()
    assert isinstance(result, str)
    assert len(result) == 20
    assert result[4] == "-"
    assert result[7] == "-"
    assert result[10] == "T"
    assert result[13] == ":"
    assert result[16] == ":"