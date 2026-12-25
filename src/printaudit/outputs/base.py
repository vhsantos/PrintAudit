"""Base classes for PrintAudit outputs."""

from __future__ import annotations

import sys
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from typing import TextIO

from ..analysis import AnalysisReport
from ..config import Config


@dataclass(init=False)
class OutputContext:
    config: Config
    attachments: list[str]
    stdout: TextIO
    label: str

    def __init__(
        self,
        config: Config,
        attachments: list[str] | None = None,
        stdout: TextIO | None = None,
        label: str = "",
    ) -> None:
        self.config = config
        self.attachments = [] if attachments is None else attachments
        # None keeps meaning "the current sys.stdout"
        self.stdout = sys.stdout if stdout is None else stdout
        # Added to file names so each period keeps its own report
        self.label = label


class OutputModule(ABC):
    name: str

    def __init__(self, context: OutputContext):
        self.context = context

    @abstractmethod
    def render(self, report: AnalysisReport) -> None:
        """Render output for the provided report."""


REGISTRY: dict[str, type[OutputModule]] = {}


def register_output(
    name: str,
) -> Callable[[type[OutputModule]], type[OutputModule]]:
    def decorator(cls: type[OutputModule]) -> type[OutputModule]:
        REGISTRY[name] = cls
        cls.name = name
        return cls

    return decorator


def get_output_module(name: str) -> type[OutputModule]:
    if name not in REGISTRY:
        raise KeyError(
            f"Unknown output module '{name}'. Available: {', '.join(REGISTRY)}"
        )
    return REGISTRY[name]


def list_outputs() -> list[str]:
    return sorted(REGISTRY.keys())
