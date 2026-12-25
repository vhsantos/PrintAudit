"""Email dispatcher output module."""

from __future__ import annotations

import zipfile
from html import escape
from io import BytesIO, StringIO
from pathlib import Path

from ..analysis import AnalysisReport
from ..analysis.aggregator import only_unknown
from ..emailer import Attachment, EmailClient
from ..formatting import format_currency, format_date
from ..periods import dated_name
from .base import OutputContext, OutputModule, register_output
from .cli import CliOutput
from .html_report import HtmlOutput


@register_output("email")
class EmailOutput(OutputModule):
    def render(self, report: AnalysisReport) -> None:
        settings = self.context.config.email
        if not settings.enabled:
            return

        client = EmailClient(settings)
        attachments = self._select_attachments()
        subject = settings.subject or "PrintAudit Report"
        totals = report.totals
        start_date = format_date(totals.first_event)
        end_date = format_date(totals.last_event)
        body = (
            "PrintAudit summary\n"
            f"Requests: {totals.requests}\n"
            f"Pages: {totals.pages}\n"
            f"Window: {start_date} -> {end_date}\n"
        )
        if settings.report_in_body:
            cli_output = self._render_cli_output(report).strip()
            if cli_output:
                body = f"{body}\n{cli_output}\n"
        else:
            # The CLI report already prints these notes
            body += "".join(f"Note: {w}\n" for w in report.warnings)
        html_body = (
            self._render_html_body(report) if settings.html_body else None
        )
        # Failures propagate so the CLI can exit non-zero
        client.send_report(subject, body, attachments, html_body=html_body)

    def _select_attachments(self) -> list[Path | Attachment]:
        paths = [Path(p) for p in self.context.attachments]
        settings = self.context.config.email
        csvs = [p for p in paths if p.suffix == ".csv" and settings.attach_csv]
        selected: list[Path | Attachment] = [
            p
            for p in paths
            if p.suffix in {".htm", ".html"} and settings.attach_html
        ]
        if csvs and settings.zip_csv:
            selected.append(self._zip(csvs))
        else:
            selected.extend(csvs)
        return selected

    def _zip(self, paths: list[Path]) -> Attachment:
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in paths:
                archive.write(path, arcname=path.name)
        name = dated_name(Path("printaudit-csv.zip"), self.context.label)
        return name.name, buffer.getvalue()

    def _render_html_body(self, report: AnalysisReport) -> str:
        totals = report.totals
        config = self.context.config
        parts = [
            "<h2>PrintAudit summary</h2>",
            f"<p>Requests: {totals.requests} | Pages: {totals.pages} | "
            f"Window: {format_date(totals.first_event)} &rarr; "
            f"{format_date(totals.last_event)}</p>",
        ]
        parts += [f"<p><b>Note:</b> {escape(w)}</p>" for w in report.warnings]
        if config.email.report_in_body:
            table = HtmlOutput.table_html
            sections = config.enabled_sections
            if "queue" in sections:
                parts.append("<h3>Queues</h3>")
                parts.append(
                    table(
                        ["Queue", "Requests", "Pages"],
                        [vars(s) for s in report.queue_stats[:10]],
                        ["queue", "requests", "pages"],
                    )
                )
            if "user" in sections:
                parts.append("<h3>Top users</h3>")
                parts.append(
                    table(
                        ["User", "Requests", "Pages"],
                        [vars(s) for s in report.user_stats][
                            : config.cli_max_rows
                        ],
                        ["user", "requests", "pages"],
                    )
                )
            if "queue_user" in sections:
                parts.append("<h3>Queue / user</h3>")
                parts.append(
                    table(
                        ["Queue", "User", "Pages"],
                        [vars(s) for s in report.queue_user_stats[:10]],
                        ["queue", "user", "pages"],
                    )
                )
            if "temporal" in sections:
                parts.append("<h3>Hourly</h3>")
                parts.append(HtmlOutput.hourly_table(report))
                parts.append("<h3>Daily</h3>")
                parts.append(
                    table(
                        ["Date", "Requests", "Pages"],
                        [vars(p) for p in report.daily],
                        ["key", "requests", "pages"],
                    )
                )
            if "job" in sections:
                for title, buckets in (
                    ("Job sizes", report.job_buckets),
                    ("Copies", report.copy_buckets),
                ):
                    parts.append(f"<h3>{title}</h3>")
                    parts.append(
                        table(
                            ["Bucket", "% Requests", "Requests"],
                            [vars(b) for b in buckets],
                            ["label", "pct_requests", "request_count"],
                        )
                    )
            if "media" in sections:
                for title, stats in (
                    ("Media", report.media_stats),
                    ("Top clients", report.client_stats),
                    ("Document types", report.document_types),
                    ("Duplex", report.duplex_stats),
                ):
                    # Same rule as the CLI/HTML: skip all-unknown breakdowns
                    if only_unknown(stats):
                        continue
                    parts.append(f"<h3>{title}</h3>")
                    parts.append(
                        table(
                            ["Label", "Pages"],
                            [vars(s) for s in stats[: config.cli_max_rows]],
                            ["label", "pages"],
                        )
                    )
            if "cost" in sections:
                parts.append("<h3>Costs</h3>")
                parts.append(
                    table(
                        ["Label", "Pages", "Amount"],
                        [
                            {
                                "label": s.label,
                                "pages": s.pages,
                                "amount": format_currency(
                                    s.amount,
                                    config.currency_symbol,
                                    config.currency_code,
                                ),
                            }
                            for s in report.cost_stats
                        ],
                        ["label", "pages", "amount"],
                    )
                )
        return EMAIL_HTML.format(body="\n".join(parts))

    def _render_cli_output(self, report: AnalysisReport) -> str:
        buffer = StringIO()
        cli_context = OutputContext(
            config=self.context.config,
            attachments=list(self.context.attachments),
            stdout=buffer,
        )
        CliOutput(cli_context).render(report)
        return buffer.getvalue()


# Inline styles only: many mail clients drop <style> blocks
EMAIL_HTML = """<!DOCTYPE html>
<html><body style="font-family:Arial,sans-serif;color:#222">
{body}
</body></html>
"""
