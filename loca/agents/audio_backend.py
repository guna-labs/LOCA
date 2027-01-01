"""Audio backend interface for Windows master volume, mute, and default endpoint.

Uses pycaw and comtypes with per-call COM threading management.
Built in Prompt 5B.
"""

from contextlib import contextmanager
import logging
from typing import Any

logger = logging.getLogger("loca")


class BackendError(Exception):
    """Raised when an audio or display backend operation fails."""
    pass


@contextmanager
def com_scope():
    """Initializes COM for the current thread and ensures release on exit."""
    need_uninit = False
    try:
        import comtypes
        comtypes.CoInitialize()
        need_uninit = True
    except Exception as e:
        logger.debug(f"CoInitialize notice: {e}")
    try:
        yield
    finally:
        if need_uninit:
            try:
                import comtypes
                comtypes.CoUninitialize()
            except Exception as e:
                logger.debug(f"CoUninitialize notice: {e}")


class AudioBackend:
    """Manages audio master volume and mute state for the default output device."""

    def _get_endpoint_volume(self) -> tuple[Any, str]:
        """Retrieves a fresh endpoint volume interface and device friendly name."""
        try:
            from pycaw.pycaw import AudioUtilities
        except ImportError as e:
            raise BackendError("Audio library (pycaw/comtypes) is not installed or available.") from e

        try:
            speakers = AudioUtilities.GetSpeakers()
            if speakers is None:
                raise BackendError("No default audio output device found.")
            name = getattr(speakers, "FriendlyName", "Default Speaker")
            volume = getattr(speakers, "EndpointVolume", None)
            if volume is None:
                raise BackendError("Failed to obtain endpoint volume interface.")
            return volume, name
        except BackendError:
            raise
        except Exception as e:
            raise BackendError(f"Audio device communication failed: {e}") from e

    def get_volume(self) -> int:
        """Returns the master volume level as an integer from 0 to 100."""
        with com_scope():
            volume, _ = self._get_endpoint_volume()
            try:
                scalar = volume.GetMasterVolumeLevelScalar()
                return int(round(float(scalar) * 100))
            except Exception as e:
                raise BackendError(f"Could not read volume level: {e}") from e

    def set_volume(self, level: int) -> None:
        """Sets the master volume level (0 to 100)."""
        clamped = max(0, min(100, int(level)))
        scalar = float(clamped) / 100.0
        with com_scope():
            volume, _ = self._get_endpoint_volume()
            try:
                volume.SetMasterVolumeLevelScalar(scalar, None)
            except Exception as e:
                raise BackendError(f"Could not set volume level: {e}") from e

    def get_mute(self) -> bool:
        """Returns True if the default audio output is currently muted."""
        with com_scope():
            volume, _ = self._get_endpoint_volume()
            try:
                return bool(volume.GetMute())
            except Exception as e:
                raise BackendError(f"Could not read mute state: {e}") from e

    def set_mute(self, muted: bool) -> None:
        """Sets the mute state of the default audio output."""
        val = 1 if muted else 0
        with com_scope():
            volume, _ = self._get_endpoint_volume()
            try:
                volume.SetMute(val, None)
            except Exception as e:
                raise BackendError(f"Could not set mute state: {e}") from e

    def device_name(self) -> str:
        """Returns the friendly name of the default audio output device."""
        with com_scope():
            _, name = self._get_endpoint_volume()
            return str(name)

