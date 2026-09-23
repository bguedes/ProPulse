"""Typed errors that adapters raise across the ports boundary.

Messages never carry a secret: no database key, no credential, no user data.
"""


class StoreError(Exception):
    """Base error for every failure of the encrypted store."""


class StoreKeyRejected(StoreError):  # noqa: N818 - name fixed by the spec
    """The key does not open the database, or the file is not a SQLCipher database."""


class StoreUnavailable(StoreError):  # noqa: N818 - name fixed by the spec
    """The store cannot be used: WAL was refused, or the file could not be read or written."""


class AuditAppendOnlyViolation(StoreError):  # noqa: N818 - name fixed by the spec
    """The database refused to change a recent ``audit_log`` row or any ``audit_archive`` row."""


class LlmError(Exception):
    """Base error for every failure of a model call.

    Messages name the role, provider, model or HTTP status, never a prompt or an output.
    """


class LlmUnavailable(LlmError):  # noqa: N818 - name fixed by the spec
    """No answer could be obtained: no server, a timeout, a refused request or no cloud key.

    Attributes:
        transient: ``True`` when trying again may succeed (a timeout, a connection error, a
            429 or a 5xx); ``False`` when it cannot (a missing key, another 4xx).
    """

    def __init__(self, message: str, *, transient: bool = False) -> None:
        """Build the error from a displayable message and whether a retry may help."""
        super().__init__(message)
        self.transient = transient


class LlmSchemaViolation(LlmError):  # noqa: N818 - name fixed by the spec
    """The model answered, but not with JSON matching the schema; truncation included."""


class LlmRefused(LlmUnavailable):  # noqa: N818 - name fixed by the spec
    """The model refused to answer; the stage degrades instead of being rerouted."""

    def __init__(self, message: str) -> None:
        """Build the error; a refusal is never transient."""
        super().__init__(message, transient=False)
