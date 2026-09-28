"""The gate report's typed form, ``GET /api/gate`` (story 2.8).

``data`` is :class:`GateData`: ``green``, the three checks in gate order, the roles that leave
the machine (each with its ``provider_label`` serialised, the name the gate page shows) and
``first_run``. The shell reads it to render the first-run panels: the server decides every
panel's state, the client evaluates no check.

``first_run`` is ``{cv_version, welcomed}`` in normal mode, read through a
:class:`FirstRunSource` the composition root injects: the latest imported CV version, or
``None``, and whether the welcome line was already shown (``ui.welcomed``). In error mode (no
store is open) it is ``None``. A store failure while reading it is recorded as
``api.request_failed`` and answers ``None`` too: the gate report itself never fails on it.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum, unique
from typing import Final

from pydantic import BaseModel, ConfigDict

from propulse.api.common import report_failure
from propulse.api.envelope import Envelope
from propulse.api.settings import read_welcomed
from propulse.domain.llm import HostedRoute, LlmRole, Provider
from propulse.domain.preconditions import CheckResult, GateReport
from propulse.ports.settings import SettingsRepository

FIRST_RUN_UNREADABLE: Final = "first_run_unreadable"


@unique
class ServeMode(StrEnum):
    """Which app is served: ``normal`` once the store opened, ``error`` without one.

    In normal mode the shell is served while the gate is red, so it can render the first-run
    panels; in error mode only the server-rendered gate page is.
    """

    NORMAL = "normal"
    ERROR = "error"


class HostedLine(BaseModel):
    """One route that leaves the machine, as the gate report serves it."""

    model_config = ConfigDict(frozen=True)

    role: LlmRole
    provider: Provider
    endpoint: str | None
    model: str
    data_policy: str
    fallback: bool
    provider_label: str

    @classmethod
    def of(cls, route: HostedRoute) -> "HostedLine":
        """The line of ``route``, its label resolved."""
        return cls(
            role=route.role,
            provider=route.provider,
            endpoint=route.endpoint,
            model=route.model,
            data_policy=route.data_policy,
            fallback=route.fallback,
            provider_label=route.provider_label,
        )


class FirstRun(BaseModel):
    """What the first-run panels need beyond the checks.

    Attributes:
        cv_version: The latest imported CV version; ``None`` before the first import.
        welcomed: Whether the one-time welcome line was already shown.
    """

    model_config = ConfigDict(frozen=True)

    cv_version: int | None
    welcomed: bool


class GateData(BaseModel):
    """The gate report: the checks, the hosted routes and, in normal mode, the first run."""

    model_config = ConfigDict(frozen=True)

    green: bool
    checks: tuple[CheckResult, ...]
    hosted: tuple[HostedLine, ...]
    first_run: FirstRun | None


class GateEnvelope(Envelope[GateData]):
    """The envelope of ``GET /api/gate``."""


@dataclass(frozen=True)
class FirstRunSource:
    """Where ``first_run`` is read.

    Attributes:
        cv_version: The latest imported CV version, or ``None``.
        settings: Bruno's settings, whose ``ui`` document holds ``welcomed``.
    """

    cv_version: Callable[[], int | None]
    settings: SettingsRepository

    def read(self) -> FirstRun | None:
        """The first-run state, or ``None`` when it could not be read (recorded)."""
        try:
            return FirstRun(cv_version=self.cv_version(), welcomed=read_welcomed(self.settings))
        except Exception as err:  # the gate report must answer; the cause is recorded by type
            report_failure(FIRST_RUN_UNREADABLE, err)
            return None


def gate_data(report: GateReport, first_run: FirstRun | None = None) -> GateData:
    """The typed gate report of ``report``."""
    return GateData(
        green=report.green,
        checks=report.results,
        hosted=tuple(HostedLine.of(route) for route in report.hosted),
        first_run=first_run,
    )
