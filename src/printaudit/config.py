"""Configuration handling for PrintAudit."""

from __future__ import annotations

import logging
import math
import os
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)


class ConfigError(RuntimeError):
    """Raised when the configuration file cannot be parsed or found."""


DEFAULT_CONF_PATHS: list[Path] = [
    Path("/etc/printaudit/printaudit.conf"),
    Path("/etc/printaudit.conf"),
    Path.cwd() / "printaudit.conf",
]


SECTIONS = ("queue", "queue_user", "user", "temporal", "job", "cost", "media")
CLI_MODES = ("plain", "rich")
SMTP_PASSWORD_ENV = "PRINTAUDIT_SMTP_PASSWORD"  # noqa: S105 - env var name


TRUE_VALUES = {"1", "true", "yes", "on"}
FALSE_VALUES = {"", "0", "false", "no", "off"}


def _bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in TRUE_VALUES:
        return True
    if normalized in FALSE_VALUES:
        return False
    # _cast turns this into a ConfigError naming the key
    raise ValueError(value)


def _split_csv(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def _rate(value: str) -> float:
    number = float(value)
    # float() takes "nan", "inf" and "1e999", which would poison every total
    if not math.isfinite(number) or number < 0:
        raise ValueError(value)
    return number


@dataclass
class EmailSettings:
    enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 25
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_password_file: str = ""
    use_tls: bool = False
    use_ssl: bool = False
    recipients: list[str] = field(default_factory=list)
    attach_csv: bool = False
    attach_html: bool = False
    report_in_body: bool = True
    html_body: bool = True
    zip_csv: bool = True
    subject: str = "PrintAudit Report"
    from_address: str = ""


@dataclass
class Config:
    page_log_path: Path = Path("/var/log/cups/page_log")
    work_start: int = 7
    work_end: int = 22
    enabled_sections: list[str] = field(default_factory=lambda: [*SECTIONS])
    outputs: list[str] = field(default_factory=lambda: ["cli"])
    cli_mode: str = "rich"  # plain|rich
    cli_max_rows: int = 15
    csv_dir: Path = Path("./reports")
    html_path: Path = Path("./reports/printaudit.html")
    html_use_chartjs: bool = False
    json_path: Path = Path("./reports/printaudit.json")
    cost_inference_rules: dict[str, str] = field(default_factory=dict)
    email: EmailSettings = field(default_factory=EmailSettings)
    # Cost calculation (optional)
    cost_default: float = 0.0
    cost_printer_rates: dict[str, float] = field(default_factory=dict)
    cost_label_rates: dict[str, float] = field(default_factory=dict)
    currency_symbol: str = ""
    currency_code: str = ""


# Config key -> (attribute, caster)
CORE_KEYS: dict[str, tuple[str, Callable[[str], Any]]] = {
    "core.page_log_path": ("page_log_path", Path),
    "core.work_start": ("work_start", int),
    "core.work_end": ("work_end", int),
    "core.enabled_sections": ("enabled_sections", _split_csv),
    "core.outputs": ("outputs", _split_csv),
    "core.cli_mode": ("cli_mode", str),
    "core.cli_max_rows": ("cli_max_rows", int),
    "core.csv_dir": ("csv_dir", Path),
    "core.html_path": ("html_path", Path),
    "core.html_use_chartjs": ("html_use_chartjs", _bool),
    "core.json_path": ("json_path", Path),
    "costs.default": ("cost_default", _rate),
    "costs.currency_symbol": ("currency_symbol", str),
    "costs.currency_code": ("currency_code", str),
}

EMAIL_KEYS: dict[str, tuple[str, Callable[[str], Any]]] = {
    "email.enabled": ("enabled", _bool),
    "email.smtp_host": ("smtp_host", str),
    "email.smtp_port": ("smtp_port", int),
    "email.smtp_user": ("smtp_user", str),
    "email.smtp_password": ("smtp_password", str),
    "email.smtp_password_file": ("smtp_password_file", str),
    "email.use_tls": ("use_tls", _bool),
    "email.use_ssl": ("use_ssl", _bool),
    "email.recipients": ("recipients", _split_csv),
    "email.attach_csv": ("attach_csv", _bool),
    "email.attach_html": ("attach_html", _bool),
    "email.report_in_body": ("report_in_body", _bool),
    "email.html_body": ("html_body", _bool),
    "email.zip_csv": ("zip_csv", _bool),
    "email.subject": ("subject", str),
    "email.from": ("from_address", str),
}

KNOWN_KEYS = {*CORE_KEYS, *EMAIL_KEYS}
KNOWN_PREFIXES = ("costs.printer.", "costs.label.", "cost_rules.")


def discover_config_file(explicit_path: Path | None = None) -> Path:
    """Return the first readable configuration file."""

    candidates: Iterable[Path]
    if explicit_path:
        candidates = [explicit_path]
    else:
        env_path = os.getenv("PRINTAUDIT_CONFIG")
        candidates = [Path(env_path)] if env_path else DEFAULT_CONF_PATHS

    for candidate in candidates:
        if candidate.is_file():
            return candidate

    raise ConfigError(
        "No configuration file found. Searched: "
        + ", ".join(str(p) for p in candidates)
    )


def parse_config(path: Path | None = None) -> Config:
    """Load configuration from disk (strictly section-based)."""

    conf_path = discover_config_file(path)
    raw = _read_config_file(conf_path)

    config = Config()
    _warn_unknown_keys(raw, conf_path)

    for key, (attr, caster) in CORE_KEYS.items():
        if key in raw:
            setattr(config, attr, _cast(key, raw[key], caster))

    _parse_cost_rates(config, raw)
    _parse_cost_rules(config, raw)
    _load_email_settings(config.email, raw)
    # The inline secret sits in the file even when something overrides it
    if config.email.smtp_password:
        _warn_if_world_readable(conf_path, "smtp_password")
    _validate(config)

    return config


def _cast(key: str, value: str, caster: Callable[[str], Any]) -> Any:
    try:
        return caster(value)
    except ValueError:
        raise ConfigError(f"Invalid value for {key}: {value!r}") from None


def _validate(config: Config) -> None:
    if not (0 <= config.work_start < config.work_end <= 24):
        raise ConfigError(
            "work_start/work_end must satisfy 0 <= start < end <= 24, "
            f"got {config.work_start}-{config.work_end}"
        )
    config.cli_mode = config.cli_mode.lower()
    if config.cli_mode not in CLI_MODES:
        raise ConfigError(
            f"Invalid cli_mode {config.cli_mode!r}; "
            f"use one of: {', '.join(CLI_MODES)}"
        )
    config.enabled_sections = [s.lower() for s in config.enabled_sections]
    unknown = set(config.enabled_sections) - set(SECTIONS)
    if unknown:
        raise ConfigError(
            f"Unknown enabled_sections: {', '.join(sorted(unknown))}; "
            f"available: {', '.join(SECTIONS)}"
        )
    if not 1 <= config.email.smtp_port <= 65535:
        raise ConfigError(
            f"Invalid smtp_port {config.email.smtp_port}; use 1-65535"
        )
    if config.cli_max_rows < 1:
        raise ConfigError(
            f"Invalid cli_max_rows {config.cli_max_rows}; use 1 or more"
        )


def resolve_smtp_password(email: EmailSettings) -> None:
    """Prefer the env var or a password file over a plain-text value.

    Called only when an email will be sent, so a secret that only the
    service can read (e.g. a systemd credential) doesn't block other runs.
    """

    env_password = os.getenv(SMTP_PASSWORD_ENV)
    password_file = email.smtp_password_file
    if env_password:
        email.smtp_password = env_password
    elif password_file:
        secret_path = Path(password_file)
        try:
            _warn_if_world_readable(secret_path, "the SMTP password")
            # Only drop the line ending; spaces can be part of the password
            text = secret_path.read_text(encoding="utf-8")
            email.smtp_password = text.rstrip("\r\n")
        except OSError as exc:
            raise ConfigError(
                f"Cannot read smtp_password_file {password_file}: {exc}"
            ) from exc


def _warn_if_world_readable(path: Path, what: str) -> None:
    # Group read is allowed so a service group (e.g. 0640) can read it
    if path.stat().st_mode & stat.S_IROTH:
        LOGGER.warning(
            "%s holds %s and is readable by every user; run chmod o-r on it "
            "or use smtp_password_file / %s",
            path,
            what,
            SMTP_PASSWORD_ENV,
        )


def _warn_unknown_keys(raw: dict[str, str], conf_path: Path) -> None:
    # A typo would otherwise fall back to the default without a word
    for key in raw:
        if key in KNOWN_KEYS or key.startswith(KNOWN_PREFIXES):
            continue
        section, _, name = key.partition(".")
        LOGGER.warning(
            "%s: unknown key %r in [%s]; it is ignored",
            conf_path,
            name,
            section,
        )


def _load_email_settings(email: EmailSettings, raw: dict[str, str]) -> None:
    for key, (attr, caster) in EMAIL_KEYS.items():
        if key in raw:
            setattr(email, attr, _cast(key, raw[key], caster))


def _read_config_file(conf_path: Path) -> dict[str, str]:
    """Read a config file into a flat key/value mapping with section keys."""

    raw: dict[str, str] = {}
    current_section: str | None = None

    with conf_path.open("r", encoding="utf-8") as handle:
        for lineno, line in enumerate(handle, start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue

            # Section header, e.g. [core], [email], [costs], [cost_rules]
            if stripped.startswith("[") and stripped.endswith("]"):
                name = stripped[1:-1].strip().lower()
                current_section = name or None
                continue

            if "=" not in stripped:
                raise ConfigError(
                    f"Invalid config line {lineno} in {conf_path}: {line!r}"
                )

            if current_section is None:
                raise ConfigError(
                    f"Config key outside section at line {lineno} in "
                    f"{conf_path}: {line!r}"
                )

            key, value = stripped.split("=", 1)
            key = key.strip().lower()
            value = value.strip()

            if current_section == "email":
                full_key = f"email.{key}"
            else:
                full_key = f"{current_section}.{key}"

            raw[full_key] = value

    return raw


def _parse_cost_rates(config: Config, raw: dict[str, str]) -> None:
    """Parse printer and label cost rates from the [costs] section."""

    for key, value in raw.items():
        if key.startswith("costs.printer."):
            printer = key.replace("costs.printer.", "").lower()
            if printer:
                config.cost_printer_rates[printer] = _cast(key, value, _rate)
        elif key.startswith("costs.label."):
            label = key.replace("costs.label.", "").lower()
            if label:
                config.cost_label_rates[label] = _cast(key, value, _rate)


def _parse_cost_rules(config: Config, raw: dict[str, str]) -> None:
    """Parse cost inference rules from the [cost_rules] section only."""

    prefix = "cost_rules."
    for key, value in raw.items():
        if key.startswith(prefix):
            rule_name = key.replace(prefix, "")
            if rule_name:
                config.cost_inference_rules[rule_name] = value
