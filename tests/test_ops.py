"""Tests for rotated logs, periods, dated outputs and CLI options."""

import csv
import gzip
import logging
from datetime import date
from pathlib import Path

import pytest

from printaudit import cli, periods
from printaudit.analysis.aggregator import UsageAggregator
from printaudit.config import parse_config
from printaudit.parser import expand_log_paths, parse_page_log, parse_page_logs

SAMPLE_LOG = Path(__file__).parent / "data" / "page_log_sample"
SAMPLE_VALID_LINES = 12


def _write_conf(tmp_path, body):
    path = tmp_path / "printaudit.conf"
    path.write_text(body)
    path.chmod(0o600)
    return path


def _fixed_today(monkeypatch, today):
    monkeypatch.setattr(
        cli,
        "resolve_period",
        lambda name: periods.resolve_period(name, today),
    )


# --- periods ---


@pytest.mark.parametrize(
    ("name", "today", "start", "end", "label"),
    [
        (
            "yesterday",
            date(2026, 3, 1),
            date(2026, 2, 28),
            date(2026, 2, 28),
            "2026-02-28",
        ),
        (
            "last-month",
            date(2026, 1, 1),
            date(2025, 12, 1),
            date(2025, 12, 31),
            "2025-12",
        ),
        (
            "last-month",
            date(2024, 3, 15),
            date(2024, 2, 1),
            date(2024, 2, 29),
            "2024-02",
        ),
        # Thursday 2026-12-24 -> Mon 14 .. Sun 20 December, ISO week 51
        (
            "last-week",
            date(2026, 12, 24),
            date(2026, 12, 14),
            date(2026, 12, 20),
            "2026-W51",
        ),
        # ISO week 1 of 2026 starts on Monday 2025-12-29
        (
            "last-week",
            date(2026, 1, 5),
            date(2025, 12, 29),
            date(2026, 1, 4),
            "2026-W01",
        ),
    ],
)
def test_resolve_period(name, today, start, end, label):
    assert periods.resolve_period(name, today) == periods.Period(
        start, end, label
    )


def test_dated_name():
    assert periods.dated_name(Path("r/report.html"), "2026-11") == Path(
        "r/report-2026-11.html"
    )
    assert periods.dated_name(Path("r/report.html"), "") == Path(
        "r/report.html"
    )


# --- inputs ---


def test_reads_plain_and_gz_rotated_logs(tmp_path):
    (tmp_path / "page_log").write_bytes(SAMPLE_LOG.read_bytes())
    (tmp_path / "page_log.1").write_bytes(SAMPLE_LOG.read_bytes())
    with gzip.open(tmp_path / "page_log.2.gz", "wb") as handle:
        handle.write(SAMPLE_LOG.read_bytes())
    (tmp_path / "other.log").write_text("not a page log\n")

    paths = expand_log_paths(tmp_path / "page_log*")
    assert [p.name for p in paths] == [
        "page_log",
        "page_log.1",
        "page_log.2.gz",
    ]
    assert len(list(parse_page_logs(paths))) == 3 * SAMPLE_VALID_LINES


def test_plain_path_still_works():
    assert expand_log_paths(SAMPLE_LOG) == [SAMPLE_LOG]


def test_no_matching_log_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="No page_log file matches"):
        expand_log_paths(tmp_path / "page_log*")


def test_bad_bytes_keep_the_job(tmp_path):
    log = tmp_path / "page_log"
    log.write_bytes(
        b"P alice 1 [03/Mar/2025:10:00:00 -0300] "
        b"total 2 - host Relat\xf3rio.pdf - -\n"
    )
    (entry,) = parse_page_log(log)
    assert entry.pages == 2
    assert entry.job_name == "Relat�rio.pdf"


def test_skipped_lines_give_one_summary(caplog):
    caplog.set_level(logging.WARNING, logger="printaudit")
    list(parse_page_log(SAMPLE_LOG))
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "skipped 1 unreadable line(s)" in warnings[0].getMessage()


def test_verbose_lists_skipped_lines(caplog):
    caplog.set_level(logging.DEBUG, logger="printaudit")
    list(parse_page_log(SAMPLE_LOG))
    assert f"{SAMPLE_LOG}:12 skipped" in caplog.text


# --- config / aggregation ---


def test_unknown_config_key_warns(tmp_path, caplog):
    conf = _write_conf(
        tmp_path,
        "[core]\nwork_strat=8\n[costs]\nprinter.Lab=0.1\n"
        "[cost_rules]\nsales=bob\n[email]\nsmtp_password_file=\n",
    )
    parse_config(conf)
    assert "unknown key 'work_strat' in [core]" in caplog.text
    assert caplog.text.count("unknown key") == 1


def test_cost_rules_split_once():
    aggregator = UsageAggregator(
        cost_rules={"sales": " Carol | x;y ", "empty": " , "}
    )
    assert aggregator._rule_tokens == [("sales", ["carol", "x", "y"])]
    for entry in parse_page_log(SAMPLE_LOG):
        aggregator.ingest(entry)
    labels = {stat.label for stat in aggregator.build_report().cost_stats}
    assert "sales" in labels


# --- command line ---


def test_period_names_files_and_filters(tmp_path, monkeypatch, capsys):
    _fixed_today(monkeypatch, date(2025, 3, 5))
    out = tmp_path / "csv"
    conf = _write_conf(
        tmp_path,
        f"[core]\npage_log_path={SAMPLE_LOG}\noutputs=csv\ncsv_dir={out}\n",
    )
    assert cli.main(["-c", str(conf), "--period", "yesterday"]) == 0
    with (out / "queue-2025-03-04.csv").open() as handle:
        requests = sum(int(row["requests"]) for row in csv.DictReader(handle))
    # Only the three 4 March jobs
    assert requests == 3
    assert "queue-2025-03-04.csv" in capsys.readouterr().out


def test_no_period_uses_run_date(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "run_label", lambda: "20250410")
    html = tmp_path / "report.html"
    conf = _write_conf(
        tmp_path,
        f"[core]\npage_log_path={SAMPLE_LOG}\noutputs=html\nhtml_path={html}\n",
    )
    assert cli.main(["-c", str(conf)]) == 0
    assert (tmp_path / "report-20250410.html").exists()


def test_quiet_hides_artifact_list(tmp_path, capsys):
    conf = _write_conf(
        tmp_path,
        f"[core]\npage_log_path={SAMPLE_LOG}\noutputs=html\n"
        f"html_path={tmp_path / 'r.html'}\n",
    )
    assert cli.main(["-c", str(conf), "-q"]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_period_and_dates_conflict(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--period", "last-month", "--start-date", "2025-01-01"])
    assert exc.value.code == 2
    assert "cannot be combined" in capsys.readouterr().err


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.startswith("printaudit ")


def test_missing_log_exits_non_zero(tmp_path, capsys):
    conf = _write_conf(
        tmp_path, f"[core]\npage_log_path={tmp_path / 'page_log*'}\n"
    )
    assert cli.main(["-c", str(conf)]) == 1
    assert "No page_log file matches" in capsys.readouterr().err


def test_literal_path_with_glob_chars(tmp_path):
    folder = tmp_path / "printer[1]"
    folder.mkdir()
    log = folder / "page_log"
    log.write_bytes(SAMPLE_LOG.read_bytes())
    assert expand_log_paths(log) == [log]


def test_truncated_gz_exits_non_zero(tmp_path, capsys):
    data = gzip.compress(SAMPLE_LOG.read_bytes())
    (tmp_path / "page_log.2.gz").write_bytes(data[: len(data) // 2])
    conf = _write_conf(
        tmp_path,
        f"[core]\npage_log_path={tmp_path / 'page_log*'}\noutputs=cli\n",
    )
    assert cli.main(["-c", str(conf), "-q"]) == 1
    assert "page_log.2.gz" in capsys.readouterr().err


def test_corrupt_gz_payload_exits_non_zero(tmp_path, capsys):
    data = gzip.compress(SAMPLE_LOG.read_bytes())
    # Keep the 10-byte header, break the compressed stream
    (tmp_path / "page_log.3.gz").write_bytes(data[:10] + b"\xff" * 40)
    conf = _write_conf(
        tmp_path,
        f"[core]\npage_log_path={tmp_path / 'page_log*'}\noutputs=cli\n",
    )
    assert cli.main(["-c", str(conf), "-q"]) == 1
    assert "page_log.3.gz" in capsys.readouterr().err
