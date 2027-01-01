"""Built-in core agent for LOCA.

Provides fundamental system diagnostic, discovery, and debug tools
(help, ping, about, wait, critical_demo).
Built in Prompt 2, expanded in Prompt 3.
"""

import time
from typing import Sequence

from loca.core.models import Agent, Level, ParamSpec, Result, ToolSpec
from loca.core.registry import Registry
from loca.safety.stop import StopFlag
from loca.utils.config import Settings


class CoreAgent(Agent):
    def __init__(
        self,
        settings: Settings,
        registry: Registry,
        stop: StopFlag | None = None,
        stop_flag: StopFlag | None = None,
    ):
        super().__init__(name="core", description="Built-in core discovery and maintenance tools")
        self.settings = settings
        self.registry = registry
        self.stop = stop_flag or stop
        self.stop_flag = self.stop

    def _handle_help(self) -> Result:
        tools = self.registry.tools()
        if not tools:
            return Result(ok=True, message="No tools registered.", verified=True, needs_device_check=False)

        lines = ["Available tools:"]
        for t in tools:
            lines.append(f"  {t.name}: {t.description}")
        return Result(
            ok=True,
            message="\n".join(lines),
            data={"tools": [t.name for t in tools]},
            verified=True,
            needs_device_check=False,
        )

    def _handle_ping(self) -> Result:
        return Result(
            ok=True,
            message="pong",
            data={"response": "pong"},
            verified=True,
            needs_device_check=False,
        )

    def _handle_about(self) -> Result:
        tool_count = len(self.registry.tools())
        lines = [
            f"App Name: {self.settings.app_name}",
            f"Brain Enabled: {self.settings.brain.enabled}",
            f"Registered Tools: {tool_count}",
        ]
        for line in self.settings.provider_status_lines():
            lines.append(line)
        return Result(
            ok=True,
            message="\n".join(lines),
            data={
                "app_name": self.settings.app_name,
                "brain_enabled": self.settings.brain.enabled,
                "registered_tools": tool_count,
                "providers": {
                    name: {
                        "key_status": self.settings.provider_key_status(name),
                        "model": self.settings.provider_model_status(name),
                    }
                    for name in self.settings.brain.order
                },
            },
            verified=True,
            needs_device_check=False,
        )

    def _handle_wait(self, seconds: int = 5) -> Result:
        """Debug tool: sleeps in 0.1s increments checking the stop flag."""
        if seconds < 1 or seconds > 30:
            return Result(
                ok=False,
                message="seconds must be between 1 and 30",
                verified=False,
                needs_device_check=False,
            )
        steps = int(seconds * 10)
        for _ in range(steps):
            if self.stop:
                self.stop.check()
            time.sleep(0.1)
        return Result(
            ok=True,
            message=f"Waited {seconds} seconds.",
            data={"seconds": seconds},
            verified=True,
            needs_device_check=False,
        )

    def _handle_critical_demo(self) -> Result:
        """Debug tool: critical level action that performs no real change."""
        return Result(
            ok=True,
            message="critical_demo ran (test tool, no system change).",
            verified=True,
            needs_device_check=False,
        )

    def tools(self) -> Sequence[ToolSpec]:
        p_seconds = ParamSpec(
            name="seconds",
            type="int",
            description="Number of seconds to wait (1 to 30).",
            required=False,
            default=5,
            minimum=1,
            maximum=30,
        )

        return [
            ToolSpec(
                name="about",
                description="Display application and configuration metadata.",
                params=(),
                level=Level.SAFE,
                handler=self._handle_about,
                agent=self.name,
                needs_admin=False,
                phrases=("about", "about loca", "who are you", "what are you"),
            ),
            ToolSpec(
                name="critical_demo",
                description="Debug tool: triggers confirmation flow without system changes.",
                params=(),
                level=Level.CRITICAL,
                handler=self._handle_critical_demo,
                agent=self.name,
                needs_admin=False,
                phrases=("critical demo", "do the critical demo"),
            ),
            ToolSpec(
                name="help",
                description="List available tools and descriptions.",
                params=(),
                level=Level.SAFE,
                handler=self._handle_help,
                agent=self.name,
                needs_admin=False,
                phrases=("what can you do", "list commands"),
            ),
            ToolSpec(
                name="ping",
                description="Probe responsiveness; returns 'pong'.",
                params=(),
                level=Level.SAFE,
                handler=self._handle_ping,
                agent=self.name,
                needs_admin=False,
                phrases=("ping", "are you there", "are you alive"),
            ),
            ToolSpec(
                name="wait",
                description="Debug tool: sleeps for N seconds checking for stop requests.",
                params=(p_seconds,),
                level=Level.SAFE,
                handler=self._handle_wait,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "wait {seconds} seconds",
                    "wait {seconds} second",
                    "wait for {seconds} seconds",
                    "wait for {seconds} second",
                    "wait {seconds}",
                ),
            ),
        ]
