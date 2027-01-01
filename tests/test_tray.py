"""Unit tests for loca.ui.tray (Prompt 10 tray menu, fake pystray/PIL, and confinement)."""

import ast
from pathlib import Path

from loca.ui.tray import LocaTray, create_tray_icon_image


class FakeImageObj:
    def __init__(self, mode, size, color):
        self.mode = mode
        self.size = size
        self.color = color
        self.ops: list[tuple] = []


class FakeImageMod:
    @staticmethod
    def new(mode, size, color):
        return FakeImageObj(mode, size, color)


class FakeDrawObj:
    def __init__(self, img: FakeImageObj):
        self.img = img

    def ellipse(self, *args, **kwargs):
        self.img.ops.append(("ellipse", args, kwargs))

    def rectangle(self, *args, **kwargs):
        self.img.ops.append(("rectangle", args, kwargs))


class FakeImageDrawMod:
    @staticmethod
    def Draw(img):
        return FakeDrawObj(img)


class FakeMenuItem:
    def __init__(self, text, action, default=False):
        self.text = text
        self.action = action
        self.default = default


class FakeMenu:
    def __init__(self, *items):
        self.items = items


class FakeIcon:
    def __init__(self, name, icon, title, menu):
        self.name = name
        self.icon = icon
        self.title = title
        self.menu = menu
        self.detached_started = False
        self.stopped = 0

    def run_detached(self):
        self.detached_started = True

    def stop(self):
        self.stopped += 1


class FakePystrayMod:
    Menu = FakeMenu
    MenuItem = FakeMenuItem
    Icon = FakeIcon


def test_pillow_icon_generated_in_memory_without_image_files():
    img = create_tray_icon_image(pil_image_mod=FakeImageMod, pil_draw_mod=FakeImageDrawMod, size=64)
    assert img.size == (64, 64)
    assert any(op[0] == "ellipse" for op in img.ops)
    assert sum(1 for op in img.ops if op[0] == "rectangle") == 2


def test_tray_menu_items_detached_start_callbacks_and_stop():
    events: list[str] = []
    tray = LocaTray(
        on_open=lambda: events.append("open"),
        on_status=lambda: events.append("status"),
        on_stop=lambda: events.append("stop"),
        on_quit=lambda: events.append("quit"),
        pystray_mod=FakePystrayMod,
        pil_image_mod=FakeImageMod,
        pil_draw_mod=FakeImageDrawMod,
    )
    icon = tray.start_detached()
    assert icon.detached_started is True

    labels = [item.text for item in icon.menu.items]
    assert labels == ["Open LOCA", "Status", "Stop current action", "Quit"]
    assert icon.menu.items[0].default is True

    for item in icon.menu.items:
        item.action(icon, item)
    assert events == ["open", "status", "stop", "quit"]

    tray.stop()
    tray.stop()
    assert icon.stopped == 1


def test_pystray_and_pillow_confined_strictly_to_tray():
    root = Path(__file__).resolve().parent.parent / "loca"
    for py_file in root.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        if py_file.name == "tray.py":
            assert "pystray" in imported
            assert "PIL" in imported
        else:
            assert "pystray" not in imported, f"pystray leaked into {py_file}"
            assert "PIL" not in imported, f"PIL leaked into {py_file}"
