"""Power management agent for LOCA.

Provides tools to lock the workstation, put the system to sleep, schedule restart
and shutdown with a 30-second abort window, sign out, and cancel pending shutdowns.
Enforces CRITICAL level for destructive or session-terminating actions.
Built in Prompt 5F.
"""

from typing import Any, Callable

from loca.agents.launcher import LaunchError, launch_wait
from loca.agents.power_backend import PowerError, lock_workstation, suspend
from loca.core.models import Agent, Level, Result, ToolSpec

POWER_DELAY_SECONDS: int = 30


class PowerAgent(Agent):
    """Agent providing safe power state management and session control."""

    def __init__(
        self,
        lock_fn: Callable[[], bool] | None = None,
        suspend_fn: Callable[[], bool] | None = None,
        launch_wait_fn: Callable[..., int] | None = None,
    ) -> None:
        super().__init__(
            name="power",
            description="Power management, workstation lock, sleep, restart, and shutdown agent.",
        )
        self._lock_fn = lock_fn or lock_workstation
        self._suspend_fn = suspend_fn or suspend
        self._launch_wait = launch_wait_fn or launch_wait

    def tools(self) -> list[ToolSpec]:
        """Returns the six power management tools."""
        return [
            ToolSpec(
                name="lock_screen",
                description="Locks the current Windows workstation session immediately.",
                level=Level.CONTROLLED,
                handler=self._handle_lock_screen,
                agent=self.name,
                params=(),
                needs_admin=False,
                phrases=(
                    "lock",
                    "lock screen",
                    "lock the screen",
                    "lock my laptop",
                    "lock the laptop",
                    "lock computer",
                    "lock my computer",
                ),
            ),
            ToolSpec(
                name="sleep",
                description="Suspends the system into sleep state after confirmation.",
                level=Level.CRITICAL,
                handler=self._handle_sleep,
                agent=self.name,
                params=(),
                needs_admin=False,
                phrases=(
                    "sleep",
                    "go to sleep",
                    "put the laptop to sleep",
                    "put my laptop to sleep",
                ),
            ),
            ToolSpec(
                name="restart",
                description="Restarts the computer with a 30-second delay after confirmation.",
                level=Level.CRITICAL,
                handler=self._handle_restart,
                agent=self.name,
                params=(),
                needs_admin=False,
                phrases=(
                    "restart",
                    "restart the laptop",
                    "restart my laptop",
                    "restart computer",
                    "restart my computer",
                    "reboot",
                    "reboot the laptop",
                ),
            ),
            ToolSpec(
                name="shutdown",
                description="Shuts down the computer with a 30-second delay after confirmation.",
                level=Level.CRITICAL,
                handler=self._handle_shutdown,
                agent=self.name,
                params=(),
                needs_admin=False,
                phrases=(
                    "shut down",
                    "shutdown",
                    "shut down the laptop",
                    "shut down my laptop",
                    "shut down computer",
                    "turn off the laptop",
                    "turn off the computer",
                    "power off the laptop",
                ),
            ),
            ToolSpec(
                name="sign_out",
                description="Signs out of the current Windows session after confirmation.",
                level=Level.CRITICAL,
                handler=self._handle_sign_out,
                agent=self.name,
                params=(),
                needs_admin=False,
                phrases=(
                    "sign out",
                    "log out",
                    "logout",
                    "sign me out",
                ),
            ),
            ToolSpec(
                name="cancel_shutdown",
                description="Aborts a pending scheduled shutdown or restart immediately.",
                level=Level.CONTROLLED,
                handler=self._handle_cancel_shutdown,
                agent=self.name,
                params=(),
                needs_admin=False,
                phrases=(
                    "cancel shutdown",
                    "cancel the shutdown",
                    "cancel restart",
                    "cancel the restart",
                    "abort shutdown",
                ),
            ),
        ]

    def _handle_lock_screen(self) -> Result:
        try:
            self._lock_fn()
            return Result(
                ok=True,
                message="Locking the screen. (needs verification on your device)",
                needs_device_check=True,
                tool="lock_screen",
            )
        except (PowerError, LaunchError) as e:
            return Result(ok=False, message=str(e), tool="lock_screen")
        except Exception as e:
            return Result(ok=False, message=f"Failed to lock screen: {e}", tool="lock_screen")

    def _handle_sleep(self) -> Result:
        try:
            self._suspend_fn()
            return Result(
                ok=True,
                message="Going to sleep. (needs verification on your device)",
                needs_device_check=True,
                tool="sleep",
            )
        except (PowerError, LaunchError) as e:
            return Result(ok=False, message=str(e), tool="sleep")
        except Exception as e:
            return Result(ok=False, message=f"Failed to put computer to sleep: {e}", tool="sleep")

    def _handle_restart(self) -> Result:
        try:
            code = self._launch_wait("power_restart")
            if code == 0:
                return Result(
                    ok=True,
                    message="Restarting in 30 seconds. Save your work. Say 'cancel shutdown' to stop it. (needs verification on your device)",
                    needs_device_check=True,
                    tool="restart",
                )
            elif code == 1190:
                return Result(
                    ok=False,
                    message="Failed to schedule restart (exit code 1190): A system shutdown or restart is already in progress.",
                    tool="restart",
                )
            else:
                return Result(
                    ok=False,
                    message=f"Failed to schedule restart (exit code {code}).",
                    tool="restart",
                )
        except (PowerError, LaunchError) as e:
            return Result(ok=False, message=str(e), tool="restart")
        except Exception as e:
            return Result(ok=False, message=f"Failed to restart: {e}", tool="restart")

    def _handle_shutdown(self) -> Result:
        try:
            code = self._launch_wait("power_shutdown")
            if code == 0:
                return Result(
                    ok=True,
                    message="Shutting down in 30 seconds. Save your work. Say 'cancel shutdown' to stop it. (needs verification on your device)",
                    needs_device_check=True,
                    tool="shutdown",
                )
            elif code == 1190:
                return Result(
                    ok=False,
                    message="Failed to schedule shutdown (exit code 1190): A system shutdown or restart is already in progress.",
                    tool="shutdown",
                )
            else:
                return Result(
                    ok=False,
                    message=f"Failed to schedule shutdown (exit code {code}).",
                    tool="shutdown",
                )
        except (PowerError, LaunchError) as e:
            return Result(ok=False, message=str(e), tool="shutdown")
        except Exception as e:
            return Result(ok=False, message=f"Failed to shut down: {e}", tool="shutdown")

    def _handle_sign_out(self) -> Result:
        try:
            code = self._launch_wait("power_logoff")
            if code == 0:
                return Result(
                    ok=True,
                    message="Signing out. (needs verification on your device)",
                    needs_device_check=True,
                    tool="sign_out",
                )
            else:
                return Result(
                    ok=False,
                    message=f"Failed to sign out (exit code {code}).",
                    tool="sign_out",
                )
        except (PowerError, LaunchError) as e:
            return Result(ok=False, message=str(e), tool="sign_out")
        except Exception as e:
            return Result(ok=False, message=f"Failed to sign out: {e}", tool="sign_out")

    def _handle_cancel_shutdown(self) -> Result:
        try:
            code = self._launch_wait("power_abort")
            if code == 0:
                return Result(
                    ok=True,
                    message="Shutdown cancelled. (needs verification on your device)",
                    needs_device_check=True,
                    tool="cancel_shutdown",
                )
            elif code == 1116:
                return Result(
                    ok=True,
                    message="No shutdown is pending. (needs verification on your device)",
                    needs_device_check=True,
                    tool="cancel_shutdown",
                )
            else:
                return Result(
                    ok=False,
                    message=f"Failed to cancel shutdown (exit code {code}).",
                    tool="cancel_shutdown",
                )
        except (PowerError, LaunchError) as e:
            return Result(ok=False, message=str(e), tool="cancel_shutdown")
        except Exception as e:
            return Result(ok=False, message=f"Failed to cancel shutdown: {e}", tool="cancel_shutdown")
