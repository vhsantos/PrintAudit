"""JSON export module, for scripts and dashboards."""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime
from pathlib import Path

from ..analysis import AnalysisReport
from ..periods import dated_name
from .base import OutputModule, register_output


@register_output("json")
class JsonOutput(OutputModule):
    def render(self, report: AnalysisReport) -> None:
        path = dated_name(
            Path(self.context.config.json_path), self.context.label
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        data = dataclasses.asdict(report)
        data["period"] = self.context.label
        text = json.dumps(data, indent=2, ensure_ascii=False, default=_iso)
        path.write_text(text + "\n", encoding="utf-8")
        self.context.attachments.append(str(path))


def _iso(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Cannot serialize {type(value).__name__}")
