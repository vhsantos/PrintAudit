"""Command-line entry point for PrintAudit."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Iterable
from datetime import date, datetime
from importlib import metadata
from pathlib import Path

from . import config
from .emailer import EmailDeliveryError
from .outputs import list_outputs
from .parser import expand_log_paths
from .periods import PERIODS, resolve_period, run_label
from .reporting import run_report


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="printaudit",
        description="PrintAudit - Analyze CUPS page_log usage statistics.",
    )
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        help=(
            "Path to printaudit.conf "
            "(defaults to /etc/printaudit/printaudit.conf)."
        ),
    )
    parser.add_argument(
        "-o",
        "--outputs",
        help=(
            "Comma-separated override for output modules (e.g., cli,csv,html)."
        ),
    )
    parser.add_argument(
        "--cli-mode",
        choices=["plain", "rich"],
        help="Override CLI renderer style.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse config and show summary without running analyses.",
    )
    parser.add_argument(
        "--list-outputs",
        action="store_true",
        help="List available output modules and exit.",
    )
    parser.add_argument(
        "--start-date",
        type=str,
        help="Only include entries on/after YYYY-MM-DD.",
    )
    parser.add_argument(
        "--end-date",
        type=str,
        help="Only include entries on/before YYYY-MM-DD.",
    )
    parser.add_argument(
        "--period",
        choices=PERIODS,
        help=(
            "Report a whole past period and name the files after it "
            "(e.g. report-2026-11.html). Replaces --start/--end-date."
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {_version()}"
    )
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show files read and every skipped log line.",
    )
    verbosity.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Only print errors (the report output itself is kept).",
    )
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose, args.quiet)

    if args.period and (args.start_date or args.end_date):
        parser.error("--period cannot be combined with --start/--end-date")

    if args.list_outputs:
        print("Available outputs: " + ", ".join(list_outputs()))
        return 0

    try:
        loaded = config.parse_config(args.config)
    except config.ConfigError as exc:
        parser.error(str(exc))

    if args.outputs:
        loaded.outputs = [
            item.strip() for item in args.outputs.split(",") if item.strip()
        ]
    if args.cli_mode:
        loaded.cli_mode = args.cli_mode

    unknown = [
        name for name in loaded.outputs if name.lower() not in list_outputs()
    ]
    if unknown:
        parser.error(
            f"Unknown output(s): {', '.join(unknown)}. "
            f"Available: {', '.join(list_outputs())}"
        )

    if args.dry_run:
        print("PrintAudit configuration:")
        print(f"  page_log_path: {loaded.page_log_path}")
        try:
            count = len(expand_log_paths(loaded.page_log_path))
            print(f"  log files    : {count} found")
        except FileNotFoundError:
            print("  log files    : none found")
        print(
            f"  work hours   : {loaded.work_start:02d}-{loaded.work_end:02d}"
        )
        print(f"  outputs      : {', '.join(loaded.outputs)}")
        print(f"  cli_mode     : {loaded.cli_mode}")
        print(f"  csv_dir      : {loaded.csv_dir}")
        print(f"  html_path    : {loaded.html_path}")
        if loaded.email.enabled:
            print(
                "  email        : enabled -> "
                f"{loaded.email.smtp_host}:{loaded.email.smtp_port} "
                f"{_tls_label(loaded.email)} "
                f"recipients={','.join(loaded.email.recipients)}"
            )
        else:
            print("  email        : disabled")
        return 0

    start_date: date | None
    end_date: date | None
    if args.period:
        period = resolve_period(args.period)
        start_date, end_date = period.start, period.end
        label = period.label
    else:
        start_date = _parse_date(args.start_date) if args.start_date else None
        end_date = _parse_date(args.end_date) if args.end_date else None
        label = run_label()

    try:
        attachments = run_report(
            loaded, start_date=start_date, end_date=end_date, label=label
        )
    except config.ConfigError as exc:
        parser.error(str(exc))
    except EmailDeliveryError as exc:
        print(f"printaudit: email delivery failed: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"printaudit: {exc}", file=sys.stderr)
        return 1
    if attachments and not args.quiet:
        print("Artifacts generated:")
        for path in attachments:
            print(f"  {path}")
    return 0


def _setup_logging(verbose: bool, quiet: bool) -> None:
    level = logging.DEBUG if verbose else logging.WARNING
    if quiet:
        level = logging.ERROR
    logging.basicConfig(format="printaudit: %(levelname)s: %(message)s")
    # Set on our logger so it works even if a handler already exists
    logging.getLogger("printaudit").setLevel(level)


def _version() -> str:
    try:
        return metadata.version("printaudit")
    except metadata.PackageNotFoundError:
        return "unknown"


def _tls_label(email: config.EmailSettings) -> str:
    if email.use_ssl:
        return "ssl"
    return "starttls" if email.use_tls else "no-tls"


def _parse_date(raw: str) -> date:
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError as exc:  # pragma: no cover - argument parsing
        raise SystemExit(f"Invalid date '{raw}'. Use YYYY-MM-DD.") from exc


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
