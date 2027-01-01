"""Windows tools and Settings pages agent for LOCA.

Registers 12 controlled tools that safely launch fixed Windows administrative
utilities and Settings pages using the immutable launcher table.
Built in Prompt 5C.
"""

from typing import Any, Callable

from loca.agents.launcher import LaunchError, TARGETS, launch, launch_settings_uri, validate_settings_slug
from loca.core.models import Agent, Level, ParamSpec, Result, ToolSpec

# Phrase templates for each of the 12 launcher targets
TARGET_PHRASES: dict[str, tuple[str, ...]] = {
    "task_manager": (
        "open task manager",
        "open the task manager",
        "show task manager",
        "launch task manager",
    ),
    "device_manager": (
        "open device manager",
        "open the device manager",
        "show device manager",
    ),
    "control_panel": (
        "open control panel",
        "open the control panel",
        "show control panel",
    ),
    "services": (
        "open services",
        "open the services window",
        "show services",
    ),
    "system_properties": (
        "open system properties",
        "show system properties",
    ),
    "environment_variables": (
        "open environment variables",
        "edit environment variables",
        "show environment variables",
    ),
    "wifi_settings": (
        "open wifi settings",
        "open wi fi settings",
        "open network settings",
    ),
    "bluetooth_settings": (
        "open bluetooth settings",
        "show bluetooth settings",
    ),
    "display_settings": (
        "open display settings",
        "show display settings",
    ),
    "sound_settings": (
        "open sound settings",
        "show sound settings",
    ),
    "apps_settings": (
        "open apps settings",
        "open installed apps",
    ),
    "windows_update": (
        "open windows update",
        "open update settings",
    ),
}


class SystemWindowsAgent(Agent):
    """Agent providing controlled access to fixed Windows utility and settings windows."""

    def __init__(
        self,
        launcher_fn: Callable[..., Any] | None = None,
        settings_uri_launcher_fn: Callable[..., Any] | None = None,
    ) -> None:
        super().__init__(
            name="system_windows",
            description="Windows utility windows and Settings pages launcher agent.",
        )
        self._launcher = launcher_fn or launch
        self._settings_uri_launcher = settings_uri_launcher_fn or launch_settings_uri

    def tools(self) -> list[ToolSpec]:
        """Generates the 12 fixed launcher tools in a loop from TARGETS."""
        specs: list[ToolSpec] = []

        for target in TARGETS:
            target_id = target.id
            display_name = target.display_name
            tool_name = f"open_{target_id}"
            phrases = TARGET_PHRASES.get(target_id, ())

            def make_handler(tid: str, dname: str):
                def handler(**kwargs: Any) -> Result:
                    try:
                        self._launcher(tid)
                        if tid in ("device_manager", "services"):
                            msg = f"Opening {dname}. Windows may ask for your permission. (needs verification on your device)."
                        else:
                            msg = f"Opening {dname} (needs verification on your device)."
                        return Result(
                            ok=True,
                            message=msg,
                            needs_device_check=True,
                            tool=f"open_{tid}",
                        )
                    except LaunchError as e:
                        return Result(ok=False, message=str(e), tool=f"open_{tid}")
                    except Exception as e:
                        return Result(ok=False, message=f"Launch failed: {e}", tool=f"open_{tid}")

                return handler

            specs.append(
                ToolSpec(
                    name=tool_name,
                    description=f"Opens the Windows {display_name} window or settings page.",
                    level=Level.CONTROLLED,
                    handler=make_handler(target_id, display_name),
                    agent=self.name,
                    params=(),
                    needs_admin=False,
                    phrases=phrases,
                )
            )

        def _open_settings_page(page: str) -> Result:
            try:
                clean_slug = validate_settings_slug(page)
                uri = self._settings_uri_launcher(clean_slug)
                slug = uri.split(":", 1)[1] if isinstance(uri, str) and ":" in uri else clean_slug
                return Result(
                    ok=True,
                    message=f"Requested the {slug} settings page (needs verification on your device).",
                    needs_device_check=True,
                    tool="open_settings_page",
                )
            except LaunchError as e:
                return Result(ok=False, message=str(e), tool="open_settings_page")
            except Exception as e:
                return Result(ok=False, message=f"Launch failed: {e}", tool="open_settings_page")

        specs.append(
            ToolSpec(
                name="open_settings_page",
                description=(
                    "Opens a Windows Settings page by slug: display, nightlight, bluetooth, sound, personalization, windowsupdate."
                ),
                level=Level.SAFE,
                handler=_open_settings_page,
                agent=self.name,
                params=(
                    ParamSpec(
                        name="page",
                        type="str",
                        description="Lowercase ms-settings slug (letters, digits, hyphens, max 40 chars; no scheme or query).",
                        required=True,
                        maximum=40,
                    ),
                ),
                needs_admin=False,
                phrases=(),
            )
        )

        return specs
