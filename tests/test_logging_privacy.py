from __future__ import annotations

import logging

import pytest

from companion.logging import PrivacyFilter


@pytest.mark.parametrize(
    "raw,hidden",
    [
        ("title=Test Scene 001", "Test"),
        ('{"title": "Test Scene 001", "x": 1}', "Test Scene"),
        ("performers: [Performer A]", "Performer A"),
        ('"studioTitle": "Studio A"', "Studio A"),
        ("file at /data/media/whisparr/Studio A/file.mkv done", "/data/media"),
        ("X-Api-Key: abcdef123456", "abcdef123456"),
        ("Authorization: Bearer tok_123456", "tok_123456"),
        (r"pad C:\media\a\b.mkv klaar", "media"),
    ],
)
def test_sensitive_values_masked(raw: str, hidden: str) -> None:
    out = PrivacyFilter().scrub(raw)
    assert hidden not in out
    assert "***" in out


def test_registered_secret_masked_anywhere() -> None:
    f = PrivacyFilter(["supersecretkey"])
    assert "supersecretkey" not in f.scrub("url=http://x/?k=supersecretkey&a=1")


def test_ids_counts_survive() -> None:
    assert PrivacyFilter().scrub("webhook ontvangen: event=Grab movie_id=42 aantal=3") == (
        "webhook ontvangen: event=Grab movie_id=42 aantal=3"
    )


def test_filter_applies_to_records_and_drops_exception_text() -> None:
    f = PrivacyFilter(["geheimpje"])
    try:
        raise ValueError("path=/data/x/y bevat geheimpje")
    except ValueError:
        import sys

        rec = logging.LogRecord("t", logging.ERROR, "f", 1, "fout %s", ("title=Abc",), sys.exc_info())
    f.filter(rec)
    assert "Abc" not in rec.msg and rec.exc_info is None and "geheimpje" not in rec.msg
