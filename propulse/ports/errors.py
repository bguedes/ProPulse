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
