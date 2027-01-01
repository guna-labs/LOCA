"""Cooperative cancellation and stop control for LOCA.

Provides Cancelled exception and StopFlag wrapping threading.Event.
Built in Prompt 3.
"""

import threading


class Cancelled(Exception):
    """Raised when an operation is cancelled cooperatively via StopFlag."""
    pass


class StopFlag:
    """Wraps a threading.Event providing cooperative cancellation checks."""

    def __init__(self):
        self._event = threading.Event()

    def set(self):
        """Signals cancellation."""
        self._event.set()

    def request_stop(self):
        """Signals cancellation (alias for set)."""
        self._event.set()

    def clear(self):
        """Clears the cancellation signal."""
        self._event.clear()

    def reset(self):
        """Clears the cancellation signal (alias for clear)."""
        self._event.clear()

    def is_set(self) -> bool:
        """Returns True if cancellation has been requested."""
        return self._event.is_set()

    def check(self):
        """Raises Cancelled if the stop flag is set."""
        if self._event.is_set():
            raise Cancelled("Operation cancelled by user.")
