"""Typed exceptions for SIMPLIS Automation v4."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SimplisError(Exception):
    message: str
    code: str = "simplis_error"
    details: dict[str, Any] = field(default_factory=dict)
    exit_code: int = 2

    def __str__(self) -> str:
        return self.message

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
            },
        }


class ValidationError(SimplisError):
    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message, "validation_error", details, 2)


class RuntimeConfigError(SimplisError):
    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message, "runtime_error", details, 3)


class SchematicError(SimplisError):
    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message, "schematic_error", details, 4)


class SimulationError(SimplisError):
    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message, "simulation_error", details, 5)
