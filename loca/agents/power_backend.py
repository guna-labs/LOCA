"""Power backend for workstation lock and system sleep via native Windows APIs.

Imports ctypes strictly within this module. Guarded so non-Windows or missing
APIs never prevent LOCA from starting.
Built in Prompt 5F.
"""

from typing import Any

try:
    import ctypes
except ImportError:
    ctypes = None  # type: ignore[assignment]

__all__ = ["PowerError", "lock_workstation", "suspend"]


class PowerError(Exception):
    """Raised when a power management API fails or is unavailable."""


def lock_workstation() -> bool:
    """Locks the current Windows workstation session using user32.LockWorkStation.

    Returns:
        True on success.

    Raises:
        PowerError: If the API fails or is not supported on this platform.
    """
    if ctypes is None or not hasattr(ctypes, "windll"):
        raise PowerError("Workstation lock is not supported on this system.")

    try:
        user32 = ctypes.windll.user32
        res = user32.LockWorkStation()
        if not res:
            err = ctypes.GetLastError()
            raise PowerError(f"Failed to lock workstation (error code {err}).")
        return True
    except PowerError:
        raise
    except Exception as e:
        raise PowerError(f"Failed to lock workstation: {e}") from None


def suspend() -> bool:
    """Suspends the system (sleep state, not hibernate) using powrprof.SetSuspendState.

    Calls SetSuspendState(bHibernate=False, bForce=False, bWakeupEventsDisabled=False).

    Returns:
        True on success.

    Raises:
        PowerError: If the API fails or is not supported on this platform.
    """
    if ctypes is None or not hasattr(ctypes, "windll"):
        raise PowerError("System sleep is not supported on this system.")

    try:
        powrprof = ctypes.windll.powrprof
        set_suspend_state = powrprof.SetSuspendState
        set_suspend_state.argtypes = [ctypes.c_bool, ctypes.c_bool, ctypes.c_bool]
        set_suspend_state.restype = ctypes.c_bool

        # bHibernate=False (sleep), bForce=False (no force), bWakeupEventsDisabled=False
        res = set_suspend_state(False, False, False)
        if not res:
            err = ctypes.GetLastError()
            raise PowerError(f"Failed to put computer to sleep (error code {err}).")
        return True
    except PowerError:
        raise
    except Exception as e:
        raise PowerError(f"Failed to put computer to sleep: {e}") from None
