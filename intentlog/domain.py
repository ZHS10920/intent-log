"""Domain boundary shared by the research harness and domain adapters (AC-17)."""

from dataclasses import dataclass
from typing import Any, List


class ParseError(ValueError):
    pass


class ModelResponseError(ParseError):
    def __init__(self, message, usage=None):
        super().__init__(message)
        self.usage = usage


class ModelTransportError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class ValidationError(ValueError):
    pass


class BudgetError(RuntimeError):
    pass


@dataclass(frozen=True)
class Material:
    id: str
    hash: str
    units: List[Any]


@dataclass(frozen=True)
class RawOutput:
    """Parsed transport envelope; content itself is never written to the log."""

    content: Any
    usage: dict
    latency_s: float
