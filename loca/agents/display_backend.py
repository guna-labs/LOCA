"""Display brightness backend interface for Windows laptop panel.

Uses screen_brightness_control with WMI method only and clean COM object lifecycle.
Built in Prompt 5B, repaired in Prompt 5D.
"""

import gc
import logging
import threading
import time

try:
    import pythoncom
except ImportError:
    pythoncom = None

from loca.agents.audio_backend import BackendError

logger = logging.getLogger("loca")


class DisplayBackend:
    """Manages display brightness for the internal laptop panel via WMI."""

    def __init__(self) -> None:
        """Initialize display backend and ensure sbc is loaded on main thread."""
        try:
            import sys
            import screen_brightness_control
            if "wmi" in sys.modules and hasattr(sys.modules["wmi"], "obj"):
                sys.modules["wmi"].obj = None
        except ImportError:
            pass

    def get_brightness(self) -> int:
        """Reads current laptop panel brightness via WMI as an integer (0..100)."""
        try:
            import screen_brightness_control as sbc
        except ImportError as e:
            raise BackendError("Display brightness library is not installed or available.") from e

        is_worker = threading.current_thread() is not threading.main_thread()
        if is_worker and pythoncom is not None:
            pythoncom.CoInitialize()
        b_list = None
        try:
            if hasattr(sbc, "windows") and hasattr(sbc.windows, "WMI"):
                b_list = sbc.windows.WMI.get_brightness()
            else:
                b_list = sbc.get_brightness(method="wmi")
            if not b_list or b_list[0] is None:
                raise BackendError("No laptop display panel detected via WMI.")
            return int(b_list[0])
        except BackendError:
            raise
        except PermissionError as e:
            raise BackendError("Administrator rights are required to access display brightness.") from e
        except Exception as e:
            err_msg = str(e).lower()
            if "not supported" in err_msg or "novaliddisplay" in err_msg or "screenbrightnesserror" in err_msg:
                raise BackendError("Display or driver does not support WMI brightness control.") from e
            raise BackendError(f"Could not read display brightness: {e}") from e
        finally:
            del b_list
            gc.collect()
            if is_worker and pythoncom is not None:
                pythoncom.CoUninitialize()

    def set_brightness(self, level: int) -> None:
        """Sets laptop panel brightness via WMI (minimum 5, maximum 100)."""
        clamped = max(5, min(100, int(level)))
        try:
            import screen_brightness_control as sbc
        except ImportError as e:
            raise BackendError("Display brightness library is not installed or available.") from e

        is_worker = threading.current_thread() is not threading.main_thread()
        if is_worker and pythoncom is not None:
            pythoncom.CoInitialize()
        cur_list = None
        try:
            if hasattr(sbc, "windows") and hasattr(sbc.windows, "WMI"):
                sbc.windows.WMI.set_brightness(clamped)
            else:
                sbc.set_brightness(clamped, method="wmi")
            # Wait briefly for WMI ACPI register to update (up to 1.0s, polling every 50ms)
            deadline = time.time() + 1.0
            while time.time() < deadline:
                cur_list = None
                if hasattr(sbc, "windows") and hasattr(sbc.windows, "WMI"):
                    cur_list = sbc.windows.WMI.get_brightness()
                else:
                    cur_list = sbc.get_brightness(method="wmi")
                if cur_list and cur_list[0] is not None:
                    if abs(int(cur_list[0]) - clamped) <= 1:
                        break
                time.sleep(0.05)
        except PermissionError as e:
            raise BackendError("Administrator rights are required to adjust display brightness.") from e
        except Exception as e:
            err_msg = str(e).lower()
            if "not supported" in err_msg or "novaliddisplay" in err_msg or "screenbrightnesserror" in err_msg:
                raise BackendError("Display or driver does not support WMI brightness control.") from e
            raise BackendError(f"Could not adjust display brightness: {e}") from e
        finally:
            del cur_list
            gc.collect()
            if is_worker and pythoncom is not None:
                pythoncom.CoUninitialize()

