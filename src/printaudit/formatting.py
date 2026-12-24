"""Small display helpers shared by the output modules."""

from __future__ import annotations

from datetime import datetime


def format_currency(amount: float, symbol: str = "", code: str = "") -> str:
    if symbol:
        return f"{symbol}{amount:,.2f}"
    if code:
        return f"{amount:,.2f} {code}"
    return f"{amount:,.2f}"


def format_date(value: datetime | None) -> str:
    return value.date().isoformat() if value else "-"
