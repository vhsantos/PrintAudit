"""High-level orchestration for PrintAudit."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from .analysis import UsageAggregator
from .config import Config, resolve_smtp_password
from .emailer import check_login_allowed
from .outputs import OutputContext, get_output_module
from .parser import expand_log_paths, parse_page_logs


def run_report(
    config: Config,
    start_date: date | None = None,
    end_date: date | None = None,
    label: str = "",
) -> list[str]:
    """Run analysis pipeline and return generated artifact paths.

    ``label`` is added to output file names, e.g. ``report-2026-11.html``.
    """

    # Resolve every module first so a typo fails before anything is written
    names = _ordered_outputs(config.outputs)
    modules = [get_output_module(name) for name in names]

    # Same for email settings: fail before CSV/HTML files are written
    if "email" in names and config.email.enabled:
        resolve_smtp_password(config.email)
        check_login_allowed(config.email)

    aggregator = UsageAggregator(
        cost_rules=config.cost_inference_rules,
        work_start=config.work_start,
        work_end=config.work_end,
        cost_default=config.cost_default,
        cost_printer_rates=config.cost_printer_rates,
        cost_label_rates=config.cost_label_rates,
    )
    paths = expand_log_paths(config.page_log_path)

    for entry in parse_page_logs(paths):
        entry_date = entry.timestamp.date()
        if start_date and entry_date < start_date:
            continue
        if end_date and entry_date > end_date:
            continue
        aggregator.ingest(entry)

    report = aggregator.build_report()
    context = OutputContext(config=config, label=label)

    for module_cls in modules:
        module_cls(context).render(report)

    return context.attachments


def _ordered_outputs(outputs: Iterable[str]) -> list[str]:
    # Ensure email runs last if present
    sanitized = [name.strip().lower() for name in outputs if name.strip()]
    if "email" in sanitized:
        sanitized = [name for name in sanitized if name != "email"] + ["email"]
    return sanitized
