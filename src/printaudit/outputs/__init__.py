"""Output module registry."""

# Ensure built-in modules register themselves
from . import (  # noqa: F401
    cli,
    csv_writer,
    email_sender,
    html_report,
    json_writer,
)
from .base import OutputContext, OutputModule, get_output_module, list_outputs

__all__ = [
    "OutputContext",
    "OutputModule",
    "get_output_module",
    "list_outputs",
]
