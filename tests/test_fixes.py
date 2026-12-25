"""Regression tests for correctness and security fixes."""

import csv
import io
import os
import smtplib
import ssl
from pathlib import Path

import pytest

from printaudit import cli, config
from printaudit.analysis.aggregator import UsageAggregator
from printaudit.config import Config, ConfigError, EmailSettings, parse_config
from printaudit.emailer import EmailClient, EmailDeliveryError
from printaudit.outputs.base import OutputContext
from printaudit.outputs.cli import CliOutput
from printaudit.outputs.csv_writer import CsvOutput
from printaudit.outputs.email_sender import EmailOutput
from printaudit.outputs.html_report import HtmlOutput
from printaudit.parser import parse_line, parse_page_log

SAMPLE_LOG = Path(__file__).parent / "data" / "page_log_sample"


def _sample_report(**kwargs):
    aggregator = UsageAggregator(**kwargs)
    for entry in parse_page_log(SAMPLE_LOG):
        aggregator.ingest(entry)
    return aggregator.build_report()


def _write_conf(tmp_path, body):
    path = tmp_path / "printaudit.conf"
    path.write_text(body)
    path.chmod(0o600)
    return path


# --- parsing / aggregation ---


def test_sample_log_totals():
    report = _sample_report()
    assert report.totals.requests == 12  # one broken line skipped
    assert report.totals.pages == 519


def test_buckets_keep_definition_order():
    report = _sample_report()
    assert [b.label for b in report.job_buckets] == [
        "0-10",
        "11-20",
        "21-30",
        "51-100",
        "101-200",
        "200+",
    ]
    assert [b.label for b in report.copy_buckets] == ["1", "3"]


def test_work_end_is_exclusive():
    report = _sample_report(work_start=7, work_end=22)
    within = {p.key: p.within_hours for p in report.hourly}
    assert within["06:00"] is False
    assert within["07:00"] is True
    assert within["21:00"] is True
    assert within["22:00"] is False


def test_empty_report_renders_dash_window():
    report = UsageAggregator().build_report()
    buffer = io.StringIO()
    CliOutput(OutputContext(config=Config(), stdout=buffer)).render(report)
    assert "None" not in buffer.getvalue()
    assert "(- -> -)" in buffer.getvalue()


# --- config ---


@pytest.mark.parametrize(
    "body, message",
    [
        ("[core]\nwork_start=seven\n", "core.work_start"),
        ("[costs]\nprinter.lab=cheap\n", "costs.printer.lab"),
        ("[core]\nwork_start=22\nwork_end=7\n", "work_start/work_end"),
        ("[core]\ncli_mode=fancy\n", "cli_mode"),
        ("[core]\nenabled_sections=queue,bogus\n", "bogus"),
        ("[email]\nenabled=tru\n", "email.enabled"),
        ("[email]\nsmtp_port=70000\n", "smtp_port"),
        ("[core]\ncli_max_rows=0\n", "cli_max_rows"),
        ("[costs]\ndefault=nan\n", "costs.default"),
        ("[costs]\nprinter.lab=inf\n", "costs.printer.lab"),
        ("[costs]\nlabel.it=1e999\n", "costs.label.it"),
        ("[costs]\ndefault=-0.1\n", "costs.default"),
    ],
)
def test_invalid_config_raises_config_error(tmp_path, body, message):
    with pytest.raises(ConfigError, match=message):
        parse_config(_write_conf(tmp_path, body))


def test_smtp_password_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv(config.SMTP_PASSWORD_ENV, "from-env")
    conf = _write_conf(tmp_path, "[email]\nsmtp_password=in-file\n")
    email = parse_config(conf).email
    config.resolve_smtp_password(email)
    assert email.smtp_password == "from-env"


def test_smtp_password_from_file(tmp_path, monkeypatch):
    monkeypatch.delenv(config.SMTP_PASSWORD_ENV, raising=False)
    secret = tmp_path / "smtp.secret"
    secret.write_text(" from file \n")
    secret.chmod(0o640)
    conf = _write_conf(tmp_path, f"[email]\nsmtp_password_file={secret}\n")
    email = parse_config(conf).email
    config.resolve_smtp_password(email)
    assert email.smtp_password == " from file "


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_warns_when_password_config_is_readable(tmp_path, monkeypatch, caplog):
    monkeypatch.delenv(config.SMTP_PASSWORD_ENV, raising=False)
    conf = _write_conf(tmp_path, "[email]\nsmtp_password=secret\n")
    conf.chmod(0o644)
    parse_config(conf)
    assert "readable by every user" in caplog.text


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_warns_on_inline_password_even_when_overridden(
    tmp_path, monkeypatch, caplog
):
    monkeypatch.setenv(config.SMTP_PASSWORD_ENV, "from-env")
    conf = _write_conf(tmp_path, "[email]\nsmtp_password=secret\n")
    conf.chmod(0o644)
    parse_config(conf)
    assert "smtp_password and is readable" in caplog.text


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_warns_when_password_file_is_world_readable(
    tmp_path, monkeypatch, caplog
):
    monkeypatch.delenv(config.SMTP_PASSWORD_ENV, raising=False)
    secret = tmp_path / "smtp.secret"
    secret.write_text("pw\n")
    secret.chmod(0o644)
    email = parse_config(
        _write_conf(tmp_path, f"[email]\nsmtp_password_file={secret}\n")
    ).email
    config.resolve_smtp_password(email)
    assert "the SMTP password and is readable" in caplog.text


# --- outputs ---


def test_cli_respects_enabled_sections():
    cfg = Config(enabled_sections=["user"])
    buffer = io.StringIO()
    CliOutput(OutputContext(config=cfg, stdout=buffer)).render(
        _sample_report()
    )
    text = buffer.getvalue()
    assert "USER ANALYSIS" in text
    assert "QUEUE ANALYSIS" not in text
    assert "COST ANALYSIS" not in text


def test_cli_currency_keeps_cents():
    cfg = Config(currency_symbol="$", cost_default=0.01)
    report = _sample_report(cost_default=0.01)
    buffer = io.StringIO()
    CliOutput(OutputContext(config=cfg, stdout=buffer)).render(report)
    assert "$0.12" in buffer.getvalue()  # acme-001: 12 pages x 0.01


def test_html_escapes_log_values(tmp_path):
    cfg = Config(html_path=tmp_path / "report.html")
    HtmlOutput(OutputContext(config=cfg)).render(_sample_report())
    page = (tmp_path / "report.html").read_text()
    assert "<img/src=x>" not in page
    assert "&lt;img/src=x&gt;" in page
    assert "</script>.pdf" not in page


def test_html_chartjs_is_pinned_with_sri(tmp_path):
    cfg = Config(html_path=tmp_path / "report.html", html_use_chartjs=True)
    HtmlOutput(OutputContext(config=cfg)).render(_sample_report())
    page = (tmp_path / "report.html").read_text()
    assert "chart.js@4.6.4" in page
    assert 'integrity="sha384-' in page


def test_csv_neutralizes_formulas_and_rounds_amounts(tmp_path):
    cfg = Config(csv_dir=tmp_path)
    report = _sample_report(cost_default=0.1)
    CsvOutput(OutputContext(config=cfg)).render(report)
    with (tmp_path / "users.csv").open() as handle:
        users = [row["user"] for row in csv.DictReader(handle)]
    assert "'=cmd" in users
    assert "=cmd" not in users
    with (tmp_path / "cost.csv").open() as handle:
        amounts = [row["amount"] for row in csv.DictReader(handle)]
    assert all(len(a.split(".")[-1]) <= 2 for a in amounts)


# --- email ---


class FakeSMTP:
    instances: list["FakeSMTP"] = []
    refused: dict[str, tuple[int, bytes]] = {}

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.context = host, port, context
        self.tls_context = None
        self.logged_in = False
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        self.tls_context = context

    def login(self, user, password):
        self.logged_in = True

    def send_message(self, message):
        return FakeSMTP.refused


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSMTP.instances = []
    FakeSMTP.refused = {}
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


def _email(**overrides):
    settings = EmailSettings(
        enabled=True,
        smtp_host="mail.example.org",
        recipients=["ops@example.org"],
    )
    for key, value in overrides.items():
        setattr(settings, key, value)
    return settings


def test_starttls_verifies_certificates(fake_smtp):
    client = EmailClient(
        _email(use_tls=True, smtp_user="u", smtp_password="p")
    )
    client.send_report("s", "b")
    context = fake_smtp.instances[0].tls_context
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert fake_smtp.instances[0].logged_in


def test_use_ssl_connects_with_verified_context(fake_smtp):
    EmailClient(_email(use_ssl=True, smtp_port=465)).send_report("s", "b")
    smtp = fake_smtp.instances[0]
    assert smtp.context.verify_mode == ssl.CERT_REQUIRED
    assert smtp.tls_context is None  # no STARTTLS on an SSL socket


def test_refuses_plaintext_login_to_remote_host(fake_smtp):
    client = EmailClient(_email(smtp_user="u", smtp_password="p"))
    with pytest.raises(EmailDeliveryError, match="without encryption"):
        client.send_report("s", "b")
    assert fake_smtp.instances == []


def test_allows_plaintext_login_to_localhost(fake_smtp):
    client = EmailClient(
        _email(smtp_host="localhost", smtp_user="u", smtp_password="p")
    )
    client.send_report("s", "b")
    assert fake_smtp.instances[0].logged_in


def test_partly_refused_recipients_raise(fake_smtp):
    fake_smtp.refused = {"bad@example.org": (550, b"no such user")}
    client = EmailClient(_email(smtp_host="localhost"))
    with pytest.raises(EmailDeliveryError, match="bad@example.org"):
        client.send_report("s", "b")


# --- command line ---


def test_unknown_output_fails_before_writing(tmp_path, capsys):
    conf = _write_conf(
        tmp_path,
        f"[core]\npage_log_path={SAMPLE_LOG}\ncsv_dir={tmp_path / 'csv'}\n",
    )
    with pytest.raises(SystemExit) as exc:
        cli.main(["-c", str(conf), "-o", "csv,pdf"])
    assert exc.value.code == 2
    assert "Unknown output(s): pdf" in capsys.readouterr().err
    assert not (tmp_path / "csv").exists()


def test_email_failure_exits_non_zero(tmp_path, capsys, monkeypatch):
    conf = _write_conf(
        tmp_path,
        f"[core]\npage_log_path={SAMPLE_LOG}\noutputs=email\n"
        "[email]\nenabled=true\nrecipients=ops@example.org\n",
    )

    def boom(self, message):
        raise EmailDeliveryError("connection refused")

    monkeypatch.setattr(EmailClient, "_send", boom)
    assert cli.main(["-c", str(conf)]) == 1
    assert "email delivery failed" in capsys.readouterr().err


# --- review follow-ups ---


@pytest.mark.parametrize("user", ["safe;=1+1;end", 'safe;"=1+1;end'])
def test_csv_semicolon_import_has_no_formula(tmp_path, user):
    cfg = Config(csv_dir=tmp_path)
    aggregator = UsageAggregator()
    aggregator.ingest(
        parse_line(
            f"P {user} 1 [03/Mar/2025:10:00:00 -0300] total 1 - host a.pdf - -"
        )
    )
    CsvOutput(OutputContext(config=cfg)).render(aggregator.build_report())
    # users.csv has the name first, queue_user.csv in a later column
    for name in ("users.csv", "queue_user.csv"):
        with (tmp_path / name).open() as handle:
            rows = list(csv.reader(handle, delimiter=";"))
        cells = [cell for row in rows for cell in row]
        assert not any(cell.startswith("=") for cell in cells)


def test_unreadable_password_file_only_matters_for_email(tmp_path):
    missing = tmp_path / "nope.secret"
    conf = _write_conf(
        tmp_path,
        f"[core]\npage_log_path={SAMPLE_LOG}\noutputs=html\n"
        f"html_path={tmp_path / 'r.html'}\n"
        f"[email]\nenabled=true\nrecipients=ops@example.org\n"
        f"smtp_password_file={missing}\n",
    )
    assert cli.main(["-c", str(conf), "-q"]) == 0
    with pytest.raises(SystemExit) as exc:
        cli.main(["-c", str(conf), "-q", "-o", "html,email"])
    assert exc.value.code == 2


def test_plaintext_login_fails_before_writing(tmp_path, capsys, fake_smtp):
    out = tmp_path / "csv"
    conf = _write_conf(
        tmp_path,
        f"[core]\npage_log_path={SAMPLE_LOG}\noutputs=csv,email\n"
        f"csv_dir={out}\n[email]\nenabled=true\nsmtp_host=mail.example.org\n"
        "smtp_user=u\nsmtp_password=p\nrecipients=ops@example.org\n",
    )
    assert cli.main(["-c", str(conf)]) == 1
    assert "without encryption" in capsys.readouterr().err
    assert not out.exists()
    assert fake_smtp.instances == []


def test_empty_report_email(monkeypatch):
    sent = {}

    def capture(self, subject, body, attachments=None, html_body=None):
        sent["body"] = body

    monkeypatch.setattr(EmailClient, "send_report", capture)
    cfg = Config(email=_email())
    EmailOutput(OutputContext(config=cfg)).render(
        UsageAggregator().build_report()
    )
    assert "Requests: 0" in sent["body"]
    assert "Window: - -> -" in sent["body"]


def test_direct_client_uses_password_env(fake_smtp, monkeypatch):
    monkeypatch.setenv(config.SMTP_PASSWORD_ENV, "from-env")
    client = EmailClient(_email(smtp_user="u", use_tls=True))
    client.send_report("s", "b")
    assert client.settings.smtp_password == "from-env"
