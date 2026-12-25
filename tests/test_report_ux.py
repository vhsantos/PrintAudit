"""Tests for report UX: notes, unknown sections, JSON, HTML and email."""

import io
import json
import zipfile
from email import message_from_bytes
from email.policy import default
from pathlib import Path

import pytest

from printaudit.analysis.aggregator import UsageAggregator
from printaudit.config import Config, EmailSettings
from printaudit.emailer import EmailClient
from printaudit.outputs.base import OutputContext
from printaudit.outputs.cli import CliOutput
from printaudit.outputs.email_sender import EmailOutput
from printaudit.outputs.html_report import HtmlOutput
from printaudit.outputs.json_writer import JsonOutput
from printaudit.parser import parse_line, parse_page_log

SAMPLE_LOG = Path(__file__).parent / "data" / "page_log_sample"


def _sample_report():
    aggregator = UsageAggregator()
    for entry in parse_page_log(SAMPLE_LOG):
        aggregator.ingest(entry)
    return aggregator.build_report()


def _raw_queue_report(job_names=("a.pdf", "b.pdf")):
    # Like a raw Samba queue: always "total 1", no media or sides
    aggregator = UsageAggregator()
    for job_id, name in enumerate(job_names, start=1):
        aggregator.ingest(
            parse_line(
                f"P u {job_id} [03/Mar/2025:10:00:00 -0300] "
                f"total 1 - host {name} - -"
            )
        )
    return aggregator.build_report()


# --- analysis ---


def test_single_page_jobs_add_a_note():
    assert "page totals are job counts" in _raw_queue_report().warnings[0]


def test_real_page_counts_have_no_note():
    assert _sample_report().warnings == []


@pytest.mark.parametrize(
    ("title", "doc_type"),
    [
        ("Microsoft Word - Documento1", "docx"),
        ("Microsoft Excel - Pasta1", "xlsx"),
        ("Microsoft PowerPoint - Apresentação1", "pptx"),
        ("Microsoft Word - relatorio.pdf", "pdf"),
        ("smbprn.00001234 Microsoft Word - Documento1", "docx"),
        ("smbprn.00001234 notas.txt", "txt"),
        ("Untitled", "unknown"),
    ],
)
def test_document_type_from_windows_title(title, doc_type):
    report = _raw_queue_report([title])
    assert [stat.label for stat in report.document_types] == [doc_type]


# --- CLI / HTML ---


def test_cli_hides_unknown_only_breakdowns_and_shows_note():
    buffer = io.StringIO()
    cfg = Config(cli_mode="plain")
    CliOutput(OutputContext(config=cfg, stdout=buffer)).render(
        _raw_queue_report()
    )
    text = buffer.getvalue()
    assert "Note: Every job logged exactly 1 page" in text
    assert "Duplex:" not in text
    assert "Top clients:" in text


def test_html_has_viewport_dark_mode_daily_chart_and_sorting(tmp_path):
    cfg = Config(html_path=tmp_path / "r.html")
    HtmlOutput(OutputContext(config=cfg)).render(_raw_queue_report())
    page = (tmp_path / "r.html").read_text()
    assert 'name="viewport"' in page
    assert "prefers-color-scheme: dark" in page
    assert 'id="dailyChart"' in page
    assert "aria-sort" in page
    assert "page totals are job counts" in page
    assert "<h3>Duplex</h3>" not in page
    assert "<h3>Clients</h3>" in page


# --- JSON ---


def test_json_output(tmp_path):
    cfg = Config(json_path=tmp_path / "r.json")
    JsonOutput(OutputContext(config=cfg, label="2025-03")).render(
        _sample_report()
    )
    data = json.loads((tmp_path / "r-2025-03.json").read_text())
    assert data["period"] == "2025-03"
    assert data["totals"]["requests"] == 12
    assert data["totals"]["first_event"].startswith("2025-03-03T06:59:59")
    assert data["queue_stats"][0]["queue"]


# --- email ---


class CaptureSMTP:
    sent: list[bytes] = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send_message(self, message):
        CaptureSMTP.sent.append(message.as_bytes())
        return {}


def _send(tmp_path, monkeypatch, **email):
    import smtplib

    CaptureSMTP.sent = []
    monkeypatch.setattr(smtplib, "SMTP", CaptureSMTP)
    settings = EmailSettings(
        enabled=True,
        smtp_host="localhost",
        recipients=["ops@example.org"],
        attach_csv=True,
        attach_html=True,
        **email,
    )
    csv_a = tmp_path / "queue.csv"
    csv_a.write_text("queue\nJosé\n", encoding="utf-8")
    csv_b = tmp_path / "users.csv"
    csv_b.write_text("user\nu\n")
    page = tmp_path / "r.html"
    page.write_text("<html></html>")
    context = OutputContext(
        config=Config(email=settings),
        attachments=[str(csv_a), str(csv_b), str(page)],
        label="2025-03",
    )
    EmailOutput(context).render(_raw_queue_report())
    return message_from_bytes(CaptureSMTP.sent[0], policy=default)


def test_email_has_html_and_text_parts_and_zipped_csv(tmp_path, monkeypatch):
    message = _send(tmp_path, monkeypatch)
    text = message.get_body(("plain",)).get_content()
    html = message.get_body(("html",)).get_content()
    assert "Requests: 2" in text
    assert "<h3>Queues</h3>" in html
    assert "page totals are job counts" in html
    files = {part.get_filename(): part for part in message.iter_attachments()}
    assert set(files) == {"r.html", "printaudit-csv-2025-03.zip"}
    assert files["r.html"].get_content_type() == "text/html"
    assert files["printaudit-csv-2025-03.zip"].get_content_type() == (
        "application/zip"
    )
    archive = zipfile.ZipFile(
        io.BytesIO(files["printaudit-csv-2025-03.zip"].get_content())
    )
    assert sorted(archive.namelist()) == ["queue.csv", "users.csv"]


def test_email_text_only_and_plain_csv(tmp_path, monkeypatch):
    message = _send(tmp_path, monkeypatch, html_body=False, zip_csv=False)
    assert message.get_body(("html",)) is None
    names = {part.get_filename() for part in message.iter_attachments()}
    assert names == {"queue.csv", "users.csv", "r.html"}
    csv_part = next(
        p
        for p in message.iter_attachments()
        if p.get_filename() == "queue.csv"
    )
    assert csv_part.get_content_type() == "text/csv"


def test_client_accepts_in_memory_attachments(monkeypatch):
    import smtplib

    CaptureSMTP.sent = []
    monkeypatch.setattr(smtplib, "SMTP", CaptureSMTP)
    client = EmailClient(
        EmailSettings(
            enabled=True, smtp_host="localhost", recipients=["a@example.org"]
        )
    )
    client.send_report("s", "b", [("data.json", b"{}")])
    message = message_from_bytes(CaptureSMTP.sent[0], policy=default)
    (part,) = message.iter_attachments()
    assert part.get_content_type() == "application/json"


def test_csv_attachment_keeps_non_ascii(tmp_path, monkeypatch):
    message = _send(tmp_path, monkeypatch, zip_csv=False)
    part = next(
        p
        for p in message.iter_attachments()
        if p.get_filename() == "queue.csv"
    )
    assert part.get_content_charset() == "utf-8"
    assert "José" in part.get_content()


def test_html_email_includes_every_enabled_section(tmp_path, monkeypatch):
    html = _send(tmp_path, monkeypatch).get_body(("html",)).get_content()
    for title in ("Queue / user", "Hourly", "Daily", "Job sizes", "Costs"):
        assert f"<h3>{title}</h3>" in html


def test_table_marks_numeric_columns_for_sorting():
    table = HtmlOutput.table_html(
        ["Name", "Pages", "Amount"],
        [
            {"name": "a2", "pages": 3, "amount": "$1.50", "raw": 1.5},
            {"name": "b1", "pages": 10, "amount": "$12.00", "raw": 12.0},
        ],
        ["name", "pages", "amount"],
        {"amount": "raw"},
    )
    assert '<th data-type="text">Name</th>' in table
    assert '<th data-type="number">Pages</th>' in table
    assert '<th data-type="number">Amount</th>' in table
    assert '<td data-value="12.0">$12.00</td>' in table
    assert "<td>a2</td>" in table


def test_sort_script_uses_keyboard_buttons():
    from printaudit.outputs.html_report import SORT_SCRIPT

    assert "createElement('button')" in SORT_SCRIPT
    assert "dataset.type === 'number'" in SORT_SCRIPT


def test_text_body_keeps_notes_without_cli_report(tmp_path, monkeypatch):
    message = _send(tmp_path, monkeypatch, report_in_body=False)
    text = message.get_body(("plain",)).get_content()
    assert "Note: Every job logged exactly 1 page" in text


def test_html_charts_have_table_equivalents(tmp_path):
    report = _raw_queue_report()
    context = OutputContext(
        config=Config(html_path=str(tmp_path / "r.html")), attachments=[]
    )
    HtmlOutput(context).render(report)
    page = (tmp_path / "r.html").read_text()
    assert '<canvas id="dailyChart" aria-hidden="true">' in page
    assert "<summary>Daily table</summary>" in page
    assert '<th data-type="text">Work hours</th>' in page
