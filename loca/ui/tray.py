"""System tray icon integration keeping LOCA running in the background near the clock.

pystray and PIL are confined strictly to this module across the codebase.
Built in Prompt 10.
"""

from typing import Any, Callable

from PIL import Image, ImageDraw
import pystray


def create_tray_icon_image(
    pil_image_mod: Any = Image,
    pil_draw_mod: Any = ImageDraw,
    size: int = 64,
) -> Any:
    """Draws a crisp LOCA tray badge in memory using Pillow (no image files)."""
    img = pil_image_mod.new("RGBA", (size, size), (24, 98, 178, 255))
    draw = pil_draw_mod.Draw(img)
    pad = max(4, size // 12)
    draw.ellipse((pad, pad, size - pad, size - pad), fill=(24, 98, 178, 255), outline=(255, 255, 255, 255), width=max(2, size // 16))
    bar_w = max(4, size // 8)
    left = size // 3
    top = size // 4
    bottom = (size * 3) // 4
    right = (size * 2) // 3
    draw.rectangle((left, top, left + bar_w, bottom), fill=(255, 255, 255, 255))
    draw.rectangle((left, bottom - bar_w, right, bottom), fill=(255, 255, 255, 255))
    return img


class LocaTray:
    """System tray controller exposing Open LOCA, Status, Stop current action, and Quit."""

    def __init__(
        self,
        *,
        on_open: Callable[[], None],
        on_status: Callable[[], None],
        on_stop: Callable[[], None],
        on_quit: Callable[[], None],
        pystray_mod: Any = pystray,
        pil_image_mod: Any = Image,
        pil_draw_mod: Any = ImageDraw,
        title: str = "LOCA Assistant",
    ):
        self.on_open = on_open
        self.on_status = on_status
        self.on_stop = on_stop
        self.on_quit = on_quit
        self._pystray = pystray_mod
        self._pil_image = pil_image_mod
        self._pil_draw = pil_draw_mod
        self.title = title
        self.icon: Any | None = None
        self._stopped = False

    def build_menu(self) -> Any:
        """Builds the fixed 4-item tray context menu."""
        Menu = self._pystray.Menu
        MenuItem = self._pystray.MenuItem
        return Menu(
            MenuItem("Open LOCA", lambda _icon=None, _item=None: self.on_open(), default=True),
            MenuItem("Status", lambda _icon=None, _item=None: self.on_status()),
            MenuItem("Stop current action", lambda _icon=None, _item=None: self.on_stop()),
            MenuItem("Quit", lambda _icon=None, _item=None: self.on_quit()),
        )

    def start_detached(self) -> Any:
        """Creates the Pillow icon and runs pystray detached alongside tkinter mainloop."""
        if self.icon is not None:
            return self.icon
        image = create_tray_icon_image(
            pil_image_mod=self._pil_image,
            pil_draw_mod=self._pil_draw,
        )
        self.icon = self._pystray.Icon("loca", image, self.title, self.build_menu())
        self.icon.run_detached()
        return self.icon

    def stop(self) -> None:
        """Stops and removes the system tray icon cleanly."""
        if self._stopped:
            return
        self._stopped = True
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass
