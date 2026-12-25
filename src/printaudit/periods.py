"""Report periods and the labels used to name output files."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

PERIODS = ("yesterday", "last-week", "last-month")


@dataclass(frozen=True)
class Period:
    start: date
    end: date  # inclusive
    label: str


def resolve_period(name: str, today: date | None = None) -> Period:
    """Return the closed date range a named period covers."""

    today = today or date.today()
    if name == "yesterday":
        day = today - timedelta(days=1)
        return Period(day, day, day.isoformat())
    if name == "last-week":
        # ISO weeks, Monday to Sunday, so the label matches the calendar
        start = today - timedelta(days=today.weekday() + 7)
        year, week, _ = start.isocalendar()
        return Period(start, start + timedelta(days=6), f"{year}-W{week:02d}")
    if name == "last-month":
        end = today.replace(day=1) - timedelta(days=1)
        start = end.replace(day=1)
        return Period(start, end, f"{start:%Y-%m}")
    raise ValueError(f"Unknown period {name!r}; use one of: {PERIODS}")


def run_label(today: date | None = None) -> str:
    return f"{today or date.today():%Y%m%d}"


def dated_name(path: Path, label: str) -> Path:
    """Insert the label before the suffix: report.html -> report-L.html."""

    if not label:
        return path
    return path.with_name(f"{path.stem}-{label}{path.suffix}")
