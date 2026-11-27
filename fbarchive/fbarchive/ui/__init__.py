"""The archive's own web UI (``python -m fbarchive serve``): search and filter the
archived posts. Separate from Parlamonitor; see :mod:`.server`."""

from .server import serve

__all__ = ["serve"]
