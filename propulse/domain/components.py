"""The closed set of components that may emit audit entries (AD-18).

An emitter call names its component with this enum, so an unknown name fails type-checking
and, at runtime, envelope validation.
"""

from enum import StrEnum, unique


@unique
class Component(StrEnum):
    """Every component allowed to emit: the AD-18 values, the generator and the answer drafter.

    ``generator`` (story 3.7) tags the generation jobs' own entries (``job.*``); each stage a
    job runs keeps tagging its entries with its own component. ``answer_drafter`` (story 3.8)
    tags the answers stage's entries and Bruno's answer edits. ``careers`` (story 8.2) tags
    the careers fetcher's run entries. ``form_driver`` (story 6.1) tags the entry written for
    each form driver operation the container asks the host companion for.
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
    ANSWER_DRAFTER = "answer_drafter"
    CAREERS = "careers"
    FORM_DRIVER = "form_driver"
