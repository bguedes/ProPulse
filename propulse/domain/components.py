"""The closed set of components that may emit audit entries (AD-18).

An emitter call names its component with this enum, so an unknown name fails type-checking
and, at runtime, envelope validation.
"""

from enum import StrEnum, unique


@unique
class Component(StrEnum):
    """Every component allowed to emit: the twelve AD-18 values, and the generation worker.

    ``generator`` (story 3.7) tags the generation jobs' own entries (``job.*``); each stage a
    job runs keeps tagging its entries with its own component.
    """

    WATCHER = "watcher"
    SCORER = "scorer"
    HYDRATOR = "hydrator"
    FIELD_ANTICIPATOR = "field_anticipator"
    CV_ADAPTER = "cv_adapter"
    ENSEMBLE = "ensemble"
    JUDGE = "judge"
    PACKAGE_ASSEMBLER = "package_assembler"
    GATEWAY = "gateway"
    API = "api"
    STORE = "store"
    LAUNCHER = "launcher"
    GENERATOR = "generator"
