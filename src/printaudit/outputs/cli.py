"""CLI output formats."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from textwrap import indent
from typing import TextIO

from ..analysis import AnalysisReport
from ..analysis.aggregator import TemporalPoint, only_unknown
from ..formatting import format_currency, format_date
from .base import OutputModule, register_output


@register_output("cli")
class CliOutput(OutputModule):
    """Plain or rich CLI report."""

    def render(self, report: AnalysisReport) -> None:
        rich = (self.context.config.cli_mode or "plain").lower() == "rich"
        if rich:
            self._print_rich_header(report)
        else:
            self._print_plain_header(report)
        for warning in report.warnings:
            print(f"Note: {warning}", file=self.context.stdout)
        if report.warnings:
            print("", file=self.context.stdout)
        for section in self._enabled_sections():
            section(report, self.context.stdout, rich)

    def _enabled_sections(
        self,
    ) -> list[Callable[[AnalysisReport, TextIO, bool], None]]:
        sections = {
            "queue": self._print_queue_section,
            "queue_user": self._print_queue_user_section,
            "user": self._print_user_section,
            "temporal": self._print_temporal_section,
            "job": self._print_job_section,
            "cost": self._print_cost_section,
            "media": self._print_media_section,
        }
        enabled = set(self.context.config.enabled_sections)
        return [fn for name, fn in sections.items() if name in enabled]

    def _print_plain_header(self, report: AnalysisReport) -> None:
        out = self.context.stdout
        totals = report.totals
        start = format_date(totals.first_event)
        end = format_date(totals.last_event)
        print("EXECUTIVE SUMMARY", file=out)
        print(
            f"Requests: {totals.requests} | Pages: {totals.pages} | "
            f"Window: {start} -> {end}",
            file=out,
        )
        print("", file=out)

    def _print_rich_header(self, report: AnalysisReport) -> None:
        out = self.context.stdout
        totals = report.totals
        start = format_date(totals.first_event)
        end = format_date(totals.last_event)
        print("=" * 72, file=out)
        print(f"PrintAudit Summary ({start} -> {end})", file=out)
        totals_line = (
            f"Total Requests: {totals.requests:>6} | "
            f"Total Pages: {totals.pages:>6}"
        )
        print(totals_line, file=out)
        print("=" * 72, file=out)

    def _print_queue_section(
        self, report: AnalysisReport, out: TextIO, rich: bool
    ) -> None:
        print("QUEUE ANALYSIS", file=out)
        rows = [
            [
                stat.queue,
                f"{stat.requests_pct:5.1f}%",
                f"{stat.pages_pct:5.1f}%",
                stat.requests,
                stat.pages,
            ]
            for stat in report.queue_stats
        ]
        self._emit_table(
            out,
            ["Queue", "%Req", "%Pages", "Req", "Pages"],
            rows,
            rich,
        )
        print("", file=out)

    def _print_queue_user_section(
        self, report: AnalysisReport, out: TextIO, rich: bool
    ) -> None:
        if not report.queue_user_stats:
            return
        print("Queue-User breakdown:", file=out)
        for item in report.queue_user_stats[:10]:
            line = f"{item.queue:<20} {item.user:<20} {item.pages:>6} pages"
            print(indent(line, "  "), file=out)
        print("", file=out)

    def _print_user_section(
        self, report: AnalysisReport, out: TextIO, rich: bool
    ) -> None:
        max_rows = self.context.config.cli_max_rows
        print("USER ANALYSIS", file=out)
        rows = [
            [
                stat.user,
                stat.requests,
                stat.pages,
                f"{stat.pages_per_request:5.2f}",
            ]
            for stat in report.user_stats
        ]
        self._emit_table(
            out,
            ["User", "Req", "Pages", "Pages/Req"],
            rows,
            rich,
            limit=max_rows,
        )
        print("", file=out)

    def _print_temporal_section(
        self, report: AnalysisReport, out: TextIO, rich: bool
    ) -> None:
        print("TEMPORAL ANALYSIS", file=out)
        print("Hour usage:", file=out)
        self._emit_temporal(out, report.hourly, rich)
        print("Daily usage:", file=out)
        self._emit_temporal(out, report.daily, rich)
        print("", file=out)

    def _print_job_section(
        self, report: AnalysisReport, out: TextIO, rich: bool
    ) -> None:
        print("JOB ANALYSIS", file=out)
        job_rows = [
            [
                bucket.label,
                f"{bucket.pct_requests:5.1f}%",
                bucket.request_count,
            ]
            for bucket in report.job_buckets
        ]
        self._emit_table(out, ["Job Size", "%Req", "Requests"], job_rows, rich)
        copy_rows = [
            [
                bucket.label,
                f"{bucket.pct_requests:5.1f}%",
                bucket.request_count,
            ]
            for bucket in report.copy_buckets
        ]
        print("Copies:", file=out)
        self._emit_table(out, ["Copies", "%Req", "Requests"], copy_rows, rich)
        print("", file=out)

    def _print_cost_section(
        self, report: AnalysisReport, out: TextIO, rich: bool
    ) -> None:
        print("COST ANALYSIS", file=out)
        rows = [
            [
                stat.label,
                stat.pages,
                self._format_currency(stat.amount),
                ", ".join(f"{u}:{p}" for u, p in stat.per_user),
            ]
            for stat in report.cost_stats
        ]
        self._emit_table(
            out, ["Label", "Pages", "Cost", "Top Users"], rows, rich
        )
        print("", file=out)

    def _format_currency(self, amount: float) -> str:
        config = self.context.config
        return format_currency(
            amount, config.currency_symbol, config.currency_code
        )

    def _print_media_section(
        self, report: AnalysisReport, out: TextIO, rich: bool
    ) -> None:
        print("MEDIA & CLIENT ANALYSIS", file=out)
        limit = self.context.config.cli_max_rows
        breakdowns = [
            ("Media:", "Media", report.media_stats, None),
            ("Top clients:", "Client", report.client_stats, limit),
            ("Document types:", "Extension", report.document_types, None),
            ("Duplex:", "Mode", report.duplex_stats, None),
        ]
        shown = False
        for title, header, stats, rows_limit in breakdowns:
            # The default CUPS log often has no media or sides at all
            if only_unknown(stats):
                continue
            shown = True
            print(title, file=out)
            rows = [[stat.label, stat.pages] for stat in stats]
            self._emit_table(out, [header, "Pages"], rows, rich, rows_limit)
        if not shown:
            print("  (no data)", file=out)
        print("", file=out)

    def _emit_table(
        self,
        out: TextIO,
        headers: Sequence[str],
        rows: Sequence[Sequence[object]],
        rich: bool,
        limit: int | None = None,
    ) -> None:
        if not rows:
            print("  (no data)", file=out)
            return
        display_rows = rows if limit is None else rows[:limit]
        if not rich:
            for row in display_rows:
                line = "  " + " | ".join(str(cell) for cell in row)
                print(line, file=out)
            if limit is not None and len(rows) > limit:
                print(f"  ... ({len(rows)} rows)", file=out)
            return

        widths = [len(header) for header in headers]
        for row in display_rows:
            for idx, cell in enumerate(row):
                widths[idx] = max(widths[idx], len(str(cell)))

        def fmt_row(row: Sequence[object]) -> str:
            return " | ".join(
                str(cell).ljust(widths[idx]) for idx, cell in enumerate(row)
            )

        bar = "-+-".join("-" * width for width in widths)
        print("  " + fmt_row(headers), file=out)
        print("  " + bar, file=out)
        for row in display_rows:
            print("  " + fmt_row(row), file=out)
        if limit is not None and len(rows) > limit:
            print(f"  ... ({len(rows)} rows)", file=out)

    def _emit_temporal(
        self, out: TextIO, data: list[TemporalPoint], rich: bool
    ) -> None:
        if not data:
            print("  (no data)", file=out)
            return
        if not rich:
            for point in data[:24]:
                marker = "" if point.within_hours in {None, True} else " !"
                msg = (
                    f"  {point.key}: {point.requests} req / "
                    f"{point.pages} pages{marker}"
                )
                print(msg, file=out)
            return
        headers = ["Key", "Requests", "Pages"]
        rows = []
        for point in data:
            if point.within_hours is None:
                flag = ""
            else:
                flag = "in-hours" if point.within_hours else "off-hours"
            rows.append([point.key, point.requests, point.pages, flag])
        self._emit_table(out, headers + ["Flag"], rows, True)
