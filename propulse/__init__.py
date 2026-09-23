"""ProPulse: a local-first, human-in-the-loop job application assistant.

The package is split into rings whose dependency direction is enforced by the
import-linter contracts in ``pyproject.toml`` (AD-1, AD-12). Only ``propulse.main``,
the composition root, may import ``propulse.adapters``.
"""
