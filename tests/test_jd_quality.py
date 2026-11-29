"""Offline tests for short-description detection (core/jd_clean.py)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from core.jd_clean import THIN_JD_CHARS, is_thin, jd_body  # noqa: E402

# Real descriptions saved from Naukri / Indeed alert emails on 2026-11-29.
NAUKRI = ("0 - 2 years of experience required.\n\n(Imported from a naukri job-alert email: "
          "Data Scientist at Fractal Analytics and 3 other jobs for you)")
INDEED = ("The role involves developing automated data solutions and creating dashboards. "
          "It is a full-time office position.\n\n(Imported from a indeed job-alert email: "
          "Data Analyst/Developer (VBA, Power Query, Power BI, Python) @ Qnity)")


def test_alert_snippets_are_thin():
    assert is_thin(NAUKRI)
    assert is_thin(INDEED)


def test_empty_and_missing_are_thin():
    assert is_thin("")
    assert is_thin(None)


def test_import_note_does_not_count_toward_length():
    # A long email subject must not push a one-line snippet over the limit.
    padded = "Short role summary.\n\n(Imported from a naukri job-alert email: " + "x" * 600 + ")"
    assert jd_body(padded) == "Short role summary."
    assert is_thin(padded)


def test_full_description_is_not_thin():
    full = "Responsibilities: build SQL pipelines and Power BI dashboards. " * 10
    assert len(full) > THIN_JD_CHARS
    assert not is_thin(full)
