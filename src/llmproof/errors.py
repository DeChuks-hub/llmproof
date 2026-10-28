"""Errors and exit codes shared by the command-line modules."""

from __future__ import annotations

# 0: no proof of a bug found. 1: at least one proven finding. 2: the check could not run.
EXIT_OK, EXIT_PROOF, EXIT_STOPPED, EXIT_INTERRUPTED = 0, 1, 2, 130


class UsageError(Exception):
    """A problem with the command line or the project setup; shown without a traceback (exit 2)."""
