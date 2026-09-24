"""Export adapter: the adapted CV written to the data directory, and path translation.

The host path Bruno sees is computed here and nowhere else (AD-15): :func:`host_path` turns a
container path under the data directory into a path under ``PROPULSE_HOST_DATA_DIR``.

Imported only by ``propulse.main`` and ``propulse.composition``. Never imports LangGraph,
LangChain, ``keyring``, ``playwright`` or ``companion``.
"""

from propulse.adapters.export.cv_file import (
    CV_FILE_NAME,
    OFFERS_DIR,
    FileExporter,
    host_path,
    on_host,
)

__all__ = ["CV_FILE_NAME", "OFFERS_DIR", "FileExporter", "host_path", "on_host"]
