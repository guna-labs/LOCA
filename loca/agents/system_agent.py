"""System agent handling hardware monitoring, resource diagnostics, audio, and display.

Built in Prompt 5A, expanded in Prompt 5B with volume, mute, and brightness controls.
"""

from dataclasses import dataclass
import logging
import os
import re
import time
from typing import Any, Callable, Sequence

import psutil

from loca.agents.audio_backend import AudioBackend, BackendError
from loca.agents.display_backend import DisplayBackend
from loca.core.models import Agent, Level, ParamSpec, Result, ToolSpec
from loca.safety.stop import StopFlag

logger = logging.getLogger("loca")

# Threshold constants for why_slow diagnostic rules
CPU_BUSY_THRESHOLD_PCT = 85.0
RAM_USED_THRESHOLD_PCT = 85.0
DISK_LOW_FREE_PCT = 10.0
DISK_LOW_FREE_GB = 10.0
BATTERY_LOW_PCT = 20.0


class SystemAgent(Agent):
    """Agent providing system monitoring, resource diagnostics, audio, and display tools."""

    def __init__(
        self,
        stop_flag: StopFlag | None = None,
        psutil_api: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        system_drive: str | None = None,
        audio_backend: Any = None,
        display_backend: Any = None,
    ):
        super().__init__(name="system", description="System state monitoring, resource diagnostics, audio, and display")
        self.stop_flag = stop_flag
        self.psutil = psutil_api or psutil
        self.sleep = sleep
        if system_drive:
            self.system_drive = system_drive
        else:
            self.system_drive = os.environ.get("SystemDrive", "C:")
        self.audio = audio_backend or AudioBackend()
        self.display = display_backend or DisplayBackend()

    def _sample_window(self, window_seconds: float = 1.0) -> None:
        """Waits for window_seconds in increments of 0.1s while checking the stop flag."""
        steps = max(1, int(window_seconds / 0.1))
        step_duration = window_seconds / steps
        for _ in range(steps):
            if self.stop_flag:
                self.stop_flag.check()
            self.sleep(step_duration)
        if self.stop_flag:
            self.stop_flag.check()

    def _get_process_groups(self, window_seconds: float = 1.0) -> tuple[list[dict[str, Any]], int, float]:
        """Samples processes over window_seconds and groups by lowercase name.

        Excludes pid 0, LOCA's own process, and its parent process (Task 13).
        Returns (sorted_groups, unreadable_count, system_cpu_percent).
        """
        logical_cores = int(self.psutil.cpu_count(logical=True) or 1)

        # Prime system CPU counter
        self.psutil.cpu_percent(interval=None)

        unreadable_count = 0
        proc_list = []

        err_types = (
            getattr(self.psutil, "AccessDenied", Exception),
            getattr(self.psutil, "NoSuchProcess", Exception),
            getattr(self.psutil, "ZombieProcess", Exception),
            OSError,
        )

        excluded_pids = {0}
        try:
            excluded_pids.add(os.getpid())
        except Exception:
            pass
        try:
            excluded_pids.add(os.getppid())
        except Exception:
            pass

        try:
            procs = list(self.psutil.process_iter())
        except Exception as e:
            logger.error(f"Error enumerating processes: {e}")
            procs = []

        for p in procs:
            try:
                if p.pid in excluded_pids:
                    continue
                p.cpu_percent(interval=None)
                proc_list.append(p)
            except err_types:
                unreadable_count += 1
            except Exception:
                unreadable_count += 1

        # Wait sampling window while checking stop flag
        self._sample_window(window_seconds)

        # Read system CPU
        sys_cpu = float(self.psutil.cpu_percent(interval=None))

        # Second pass: read process CPU and memory
        groups: dict[str, dict[str, Any]] = {}

        for p in proc_list:
            try:
                cpu_val = float(p.cpu_percent(interval=None)) / logical_cores
                mem_info = p.memory_info()
                rss = int(mem_info.rss)
                p_name = str(p.name())
                name_lower = p_name.lower()

                if name_lower not in groups:
                    groups[name_lower] = {
                        "name": p_name,
                        "count": 1,
                        "memory_bytes": rss,
                        "cpu_percent": cpu_val,
                    }
                else:
                    groups[name_lower]["count"] += 1
                    groups[name_lower]["memory_bytes"] += rss
                    groups[name_lower]["cpu_percent"] += cpu_val
            except err_types:
                unreadable_count += 1
            except Exception:
                unreadable_count += 1

        group_list = list(groups.values())
        for g in group_list:
            g["memory_gb"] = round(g["memory_bytes"] / (1024**3), 1)
            g["cpu_percent"] = round(g["cpu_percent"], 1)

        return group_list, unreadable_count, sys_cpu

    # =========================================================================
    # 5A Monitoring Tools
    # =========================================================================

    def _handle_cpu_status(self) -> Result:
        try:
            self.psutil.cpu_percent(interval=None)
            self._sample_window(0.5)
            pct = float(self.psutil.cpu_percent(interval=None))
            cores = int(self.psutil.cpu_count(logical=True) or 1)
            msg = f"CPU: {pct:.1f}% busy across {cores} logical cores."
            return Result(
                ok=True,
                message=msg,
                data={"percent": pct, "logical_cores": cores},
                verified=True,
                needs_device_check=False,
            )
        except Exception as e:
            logger.error(f"Error reading CPU status: {e}", exc_info=True)
            return Result(ok=False, message="Could not read CPU status. Details are in the log.")

    def _handle_ram_status(self) -> Result:
        try:
            mem = self.psutil.virtual_memory()
            total_gb = mem.total / (1024**3)
            used_gb = mem.used / (1024**3)
            avail_gb = mem.available / (1024**3)
            pct = float(mem.percent)
            msg = f"RAM: {used_gb:.1f} GB used of {total_gb:.1f} GB ({pct:.1f}%), {avail_gb:.1f} GB available."
            return Result(
                ok=True,
                message=msg,
                data={
                    "total": mem.total,
                    "used": mem.used,
                    "available": mem.available,
                    "percent": pct,
                },
                verified=True,
                needs_device_check=False,
            )
        except Exception as e:
            logger.error(f"Error reading RAM status: {e}", exc_info=True)
            return Result(ok=False, message="Could not read RAM status. Details are in the log.")

    def _handle_disk_status(self, drive: str | None = None) -> Result:
        try:
            if drive is None or not str(drive).strip():
                target_drive = self.system_drive
            else:
                raw = str(drive).strip()
                m = re.match(r"^([a-zA-Z])(?::\\?|:)?$", raw)
                if not m:
                    return Result(ok=False, message="Drive must be a single letter such as C or C:.")
                letter = m.group(1).upper()
                target_drive = f"{letter}:"

            drive_letter = target_drive[0].upper()
            drive_path = f"{drive_letter}:\\"

            try:
                usage = self.psutil.disk_usage(drive_path)
            except (FileNotFoundError, PermissionError, OSError):
                return Result(ok=False, message=f"Drive {drive_letter}: was not found.")

            total_gb = usage.total / (1024**3)
            used_gb = usage.used / (1024**3)
            free_gb = usage.free / (1024**3)
            pct_used = float(usage.percent)
            free_pct = (usage.free / usage.total) * 100 if usage.total > 0 else 0.0

            is_low = (free_pct < DISK_LOW_FREE_PCT) or (free_gb < DISK_LOW_FREE_GB)

            msg = f"Disk {drive_letter}: {free_gb:.1f} GB free of {total_gb:.1f} GB ({pct_used:.1f}% used)."
            if is_low:
                msg += " Low disk space."

            return Result(
                ok=True,
                message=msg,
                data={
                    "drive": f"{drive_letter}:",
                    "total": usage.total,
                    "used": usage.used,
                    "free": usage.free,
                    "percent_used": pct_used,
                    "low": is_low,
                },
                verified=True,
                needs_device_check=False,
            )
        except Exception as e:
            logger.error(f"Error reading disk status: {e}", exc_info=True)
            return Result(ok=False, message="Could not read disk status. Details are in the log.")

    def _handle_battery_status(self) -> Result:
        try:
            batt = self.psutil.sensors_battery()
        except Exception as e:
            logger.error(f"Error reading battery status: {e}", exc_info=True)
            return Result(ok=False, message="Could not read battery status. Details are in the log.")

        if batt is None:
            return Result(
                ok=True,
                message="No battery detected.",
                data={"percent": None, "plugged": None, "seconds_left": None},
                verified=True,
                needs_device_check=False,
            )

        pct = round(float(batt.percent), 1)
        plugged = bool(batt.power_plugged)
        secs_left = getattr(batt, "secsleft", None)

        is_special_time = (
            secs_left is None
            or secs_left < 0
            or secs_left == getattr(self.psutil, "POWER_TIME_UNLIMITED", -2)
            or secs_left == getattr(self.psutil, "POWER_TIME_UNKNOWN", -1)
        )

        if plugged:
            msg = f"Battery: {int(pct)}%, plugged in"
        else:
            if not is_special_time and secs_left > 0:
                h = int(secs_left // 3600)
                m = int((secs_left % 3600) // 60)
                if h > 0:
                    time_str = f"about {h} h {m} min left"
                else:
                    time_str = f"about {m} min left"
                msg = f"Battery: {int(pct)}%, on battery, {time_str}"
            else:
                msg = f"Battery: {int(pct)}%, on battery"

        return Result(
            ok=True,
            message=msg,
            data={
                "percent": pct,
                "plugged": plugged,
                "seconds_left": secs_left if not is_special_time else None,
            },
            verified=True,
            needs_device_check=False,
        )

    def _handle_top_processes(self, count: int = 5, sort: str = "memory", by: str | None = None) -> Result:
        try:
            effective_sort = by if by is not None else sort
            sort_metric = "cpu" if str(effective_sort).lower() == "cpu" else "memory"
            groups, unreadable, _ = self._get_process_groups(1.0)

            if sort_metric == "cpu":
                sorted_groups = sorted(groups, key=lambda g: (g["cpu_percent"], g["memory_bytes"]), reverse=True)
            else:
                sorted_groups = sorted(groups, key=lambda g: (g["memory_bytes"], g["cpu_percent"]), reverse=True)

            top_n = sorted_groups[:count]
            sort_label = "CPU" if sort_metric == "cpu" else "memory"
            lines = [f"Top {len(top_n)} by {sort_label}:"]
            for g in top_n:
                p_word = "process" if g["count"] == 1 else "processes"
                lines.append(f"{g['name']} ({g['count']} {p_word}): {g['memory_gb']:.1f} GB, CPU {g['cpu_percent']:.1f}%")

            if unreadable > 0:
                lines.append(f"({unreadable} processes could not be read)")

            lines.append("(LOCA's own process is not counted.)")
            message = "\n".join(lines) if top_n else "No running processes found."
            return Result(
                ok=True,
                message=message,
                data=top_n,
                verified=True,
                needs_device_check=False,
            )
        except Exception as e:
            logger.error(f"Error reading top processes: {e}", exc_info=True)
            return Result(ok=False, message="Could not read top processes. Details are in the log.")

    def _handle_why_slow(self) -> Result:
        try:
            groups, _, sys_cpu = self._get_process_groups(1.0)

            mem = self.psutil.virtual_memory()
            ram_pct = float(mem.percent)
            ram_used_gb = mem.used / (1024**3)
            ram_total_gb = mem.total / (1024**3)

            letter = self.system_drive[0].upper()
            usage = self.psutil.disk_usage(f"{letter}:\\")
            disk_free_gb = usage.free / (1024**3)
            disk_free_pct = (usage.free / usage.total) * 100 if usage.total > 0 else 0.0

            batt = None
            try:
                batt = self.psutil.sensors_battery()
            except Exception:
                pass

            batt_pct = round(float(batt.percent), 1) if batt else None
            batt_plugged = bool(batt.power_plugged) if batt else None

            fired_rules = []
            if sys_cpu >= CPU_BUSY_THRESHOLD_PCT:
                fired_rules.append(f"CPU is heavily loaded ({sys_cpu:.1f}% busy).")
            if ram_pct >= RAM_USED_THRESHOLD_PCT:
                fired_rules.append(
                    f"RAM usage is critical ({ram_pct:.1f}% used, {ram_used_gb:.1f} of {ram_total_gb:.1f} GB)."
                )
            if disk_free_pct < DISK_LOW_FREE_PCT or disk_free_gb < DISK_LOW_FREE_GB:
                fired_rules.append(f"System drive ({letter}:) is low on free disk space ({disk_free_gb:.1f} GB free).")
            if batt and batt_pct is not None and batt_pct <= BATTERY_LOW_PCT and not batt_plugged:
                fired_rules.append(
                    f"Battery is low ({int(batt_pct)}%) and not plugged in (system may throttle performance)."
                )

            lines = []
            if fired_rules:
                lines.append("Likely causes:")
                for r in fired_rules:
                    lines.append(f"- {r}")
            else:
                lines.append("No single obvious cause.")

            now_parts = f"Right now: CPU {sys_cpu:.1f}%, RAM {ram_pct:.1f}% ({ram_used_gb:.1f} of {ram_total_gb:.1f} GB), disk {letter}: {disk_free_gb:.1f} GB free"
            if batt and batt_pct is not None:
                plug_str = "plugged in" if batt_plugged else "on battery"
                now_parts += f", battery {int(batt_pct)}% ({plug_str})."
            else:
                now_parts += "."
            lines.append(now_parts)

            lines.append("Biggest memory users:")
            mem_sorted = sorted(groups, key=lambda g: g["memory_bytes"], reverse=True)[:3]
            for g in mem_sorted:
                p_word = "process" if g["count"] == 1 else "processes"
                lines.append(f"  {g['name']} ({g['count']} {p_word}): {g['memory_gb']:.1f} GB, CPU {g['cpu_percent']:.1f}%")

            lines.append("Biggest CPU users:")
            cpu_sorted = sorted(groups, key=lambda g: g["cpu_percent"], reverse=True)[:3]
            for g in cpu_sorted:
                p_word = "process" if g["count"] == 1 else "processes"
                lines.append(f"  {g['name']} ({g['count']} {p_word}): {g['memory_gb']:.1f} GB, CPU {g['cpu_percent']:.1f}%")

            lines.append("This is a quick check from fixed rules, not a diagnosis.")
            lines.append("(LOCA's own process is not counted.)")
            message = "\n".join(lines)

            return Result(
                ok=True,
                message=message,
                data={
                    "cpu_percent": sys_cpu,
                    "ram_percent": ram_pct,
                    "disk_free_gb": disk_free_gb,
                    "battery_percent": batt_pct,
                    "battery_plugged": batt_plugged,
                    "fired_rules": fired_rules,
                    "top_memory": mem_sorted,
                    "top_cpu": cpu_sorted,
                },
                verified=True,
                needs_device_check=False,
            )
        except Exception as e:
            logger.error(f"Error in why_slow diagnostic: {e}", exc_info=True)
            return Result(ok=False, message="Could not read system health. Details are in the log.")

    # =========================================================================
    # 5B Audio & Display Tools
    # =========================================================================

    def _handle_audio_status(self) -> Result:
        try:
            dev = self.audio.device_name()
            vol = self.audio.get_volume()
            muted = self.audio.get_mute()
            mute_str = "yes" if muted else "no"

            line1 = f"Output device: {dev}. Volume {vol}%. Muted: {mute_str}."
            if muted:
                hint = "Sound is muted. Say 'unmute'."
            elif vol == 0:
                hint = "Volume is 0%. Say 'set volume to 30'."
            else:
                hint = "Volume and mute look normal. If you still hear nothing, check the output device in Windows sound settings."

            msg = f"{line1}\n{hint}"
            return Result(
                ok=True,
                message=msg,
                data={"device": dev, "volume": vol, "muted": muted},
                verified=True,
                needs_device_check=False,
            )
        except BackendError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            logger.error(f"Error in audio_status: {e}", exc_info=True)
            return Result(ok=False, message=f"Could not read audio status: {e}")

    def _handle_volume_set(self, level: int) -> Result:
        try:
            before = self.audio.get_volume()
            target = max(0, min(100, int(level)))
            self.audio.set_volume(target)
            after = self.audio.get_volume()
            if abs(after - target) > 1:
                return Result(
                    ok=False,
                    message=f"Volume did not change as expected (now {after}%).",
                    data={"before": before, "after": after, "target": target},
                )
            return Result(
                ok=True,
                message=f"Volume set to {after}% (needs verification on your device).",
                data={"before": before, "after": after, "target": target},
                verified=True,
                needs_device_check=True,
            )
        except BackendError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            logger.error(f"Error in volume_set: {e}", exc_info=True)
            return Result(ok=False, message=f"Could not set volume: {e}")

    def _handle_volume_up(self, amount: int = 10) -> Result:
        try:
            before = self.audio.get_volume()
            if before >= 100:
                return Result(
                    ok=True,
                    message="Volume is already at 100% (needs verification on your device).",
                    data={"before": before, "after": before, "target": 100},
                    verified=True,
                    needs_device_check=True,
                )
            target = min(100, before + int(amount))
            self.audio.set_volume(target)
            after = self.audio.get_volume()
            if abs(after - target) > 1:
                return Result(
                    ok=False,
                    message=f"Volume did not change as expected (now {after}%).",
                    data={"before": before, "after": after, "target": target},
                )
            return Result(
                ok=True,
                message=f"Volume increased to {after}% (needs verification on your device).",
                data={"before": before, "after": after, "target": target},
                verified=True,
                needs_device_check=True,
            )
        except BackendError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            logger.error(f"Error in volume_up: {e}", exc_info=True)
            return Result(ok=False, message=f"Could not increase volume: {e}")

    def _handle_volume_down(self, amount: int = 10) -> Result:
        try:
            before = self.audio.get_volume()
            if before <= 0:
                return Result(
                    ok=True,
                    message="Volume is already at 0% (needs verification on your device).",
                    data={"before": before, "after": before, "target": 0},
                    verified=True,
                    needs_device_check=True,
                )
            target = max(0, before - int(amount))
            self.audio.set_volume(target)
            after = self.audio.get_volume()
            if abs(after - target) > 1:
                return Result(
                    ok=False,
                    message=f"Volume did not change as expected (now {after}%).",
                    data={"before": before, "after": after, "target": target},
                )
            return Result(
                ok=True,
                message=f"Volume decreased to {after}% (needs verification on your device).",
                data={"before": before, "after": after, "target": target},
                verified=True,
                needs_device_check=True,
            )
        except BackendError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            logger.error(f"Error in volume_down: {e}", exc_info=True)
            return Result(ok=False, message=f"Could not decrease volume: {e}")

    def _handle_volume_mute(self) -> Result:
        try:
            before = self.audio.get_mute()
            if before:
                return Result(
                    ok=True,
                    message="Sound is already muted (needs verification on your device).",
                    data={"before": True, "after": True, "target": True},
                    verified=True,
                    needs_device_check=True,
                )
            self.audio.set_mute(True)
            after = self.audio.get_mute()
            if not after:
                return Result(
                    ok=False,
                    message="Sound did not mute as expected.",
                    data={"before": before, "after": after, "target": True},
                )
            return Result(
                ok=True,
                message="Sound is muted (needs verification on your device).",
                data={"before": before, "after": after, "target": True},
                verified=True,
                needs_device_check=True,
            )
        except BackendError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            logger.error(f"Error in volume_mute: {e}", exc_info=True)
            return Result(ok=False, message=f"Could not mute sound: {e}")

    def _handle_volume_unmute(self) -> Result:
        try:
            before = self.audio.get_mute()
            if not before:
                return Result(
                    ok=True,
                    message="Sound is already unmuted (needs verification on your device).",
                    data={"before": False, "after": False, "target": False},
                    verified=True,
                    needs_device_check=True,
                )
            self.audio.set_mute(False)
            after = self.audio.get_mute()
            if after:
                return Result(
                    ok=False,
                    message="Sound did not unmute as expected.",
                    data={"before": before, "after": after, "target": False},
                )
            return Result(
                ok=True,
                message="Sound is unmuted (needs verification on your device).",
                data={"before": before, "after": after, "target": False},
                verified=True,
                needs_device_check=True,
            )
        except BackendError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            logger.error(f"Error in volume_unmute: {e}", exc_info=True)
            return Result(ok=False, message=f"Could not unmute sound: {e}")

    def _handle_brightness_get(self) -> Result:
        try:
            val = self.display.get_brightness()
            return Result(
                ok=True,
                message=f"Brightness: {val}%.",
                data={"brightness": val},
                verified=True,
                needs_device_check=False,
            )
        except BackendError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            logger.error(f"Error in brightness_get: {e}", exc_info=True)
            return Result(ok=False, message=f"Could not read brightness: {e}")

    def _handle_brightness_set(self, level: int) -> Result:
        try:
            before = self.display.get_brightness()
            target = max(5, min(100, int(level)))
            self.display.set_brightness(target)
            after = self.display.get_brightness()
            if abs(after - target) > 1:
                return Result(
                    ok=False,
                    message=f"Brightness did not change as expected (now {after}%).",
                    data={"before": before, "after": after, "target": target},
                )
            return Result(
                ok=True,
                message=f"Brightness set to {after}% (needs verification on your device).",
                data={"before": before, "after": after, "target": target},
                verified=True,
                needs_device_check=True,
            )
        except BackendError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            logger.error(f"Error in brightness_set: {e}", exc_info=True)
            return Result(ok=False, message=f"Could not set brightness: {e}")

    def _handle_brightness_up(self, amount: int = 10) -> Result:
        try:
            before = self.display.get_brightness()
            if before >= 100:
                return Result(
                    ok=True,
                    message="Brightness is already at 100% (needs verification on your device).",
                    data={"before": before, "after": before, "target": 100},
                    verified=True,
                    needs_device_check=True,
                )
            target = min(100, before + int(amount))
            self.display.set_brightness(target)
            after = self.display.get_brightness()
            if abs(after - target) > 1:
                return Result(
                    ok=False,
                    message=f"Brightness did not change as expected (now {after}%).",
                    data={"before": before, "after": after, "target": target},
                )
            return Result(
                ok=True,
                message=f"Brightness increased to {after}% (needs verification on your device).",
                data={"before": before, "after": after, "target": target},
                verified=True,
                needs_device_check=True,
            )
        except BackendError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            logger.error(f"Error in brightness_up: {e}", exc_info=True)
            return Result(ok=False, message=f"Could not increase brightness: {e}")

    def _handle_brightness_down(self, amount: int = 10) -> Result:
        try:
            before = self.display.get_brightness()
            if before <= 5:
                return Result(
                    ok=True,
                    message="Brightness is already at 5% (needs verification on your device).",
                    data={"before": before, "after": before, "target": 5},
                    verified=True,
                    needs_device_check=True,
                )
            target = max(5, before - int(amount))
            self.display.set_brightness(target)
            after = self.display.get_brightness()
            if abs(after - target) > 1:
                return Result(
                    ok=False,
                    message=f"Brightness did not change as expected (now {after}%).",
                    data={"before": before, "after": after, "target": target},
                )
            return Result(
                ok=True,
                message=f"Brightness decreased to {after}% (needs verification on your device).",
                data={"before": before, "after": after, "target": target},
                verified=True,
                needs_device_check=True,
            )
        except BackendError as e:
            return Result(ok=False, message=str(e))
        except Exception as e:
            logger.error(f"Error in brightness_down: {e}", exc_info=True)
            return Result(ok=False, message=f"Could not decrease brightness: {e}")

    def tools(self) -> Sequence[ToolSpec]:
        p_drive = ParamSpec(
            name="drive",
            type="str",
            description="Drive letter to check (e.g. C or C:)",
            required=False,
            default=None,
        )

        p_count = ParamSpec(
            name="count",
            type="int",
            description="Number of process groups to show (1-10)",
            required=False,
            default=5,
            minimum=1,
            maximum=10,
        )

        p_sort = ParamSpec(
            name="sort",
            type="choice",
            description="Metric to sort by (cpu, memory, ram)",
            required=False,
            default="memory",
            choices=("cpu", "memory", "ram"),
        )

        p_vol_level = ParamSpec(
            name="level",
            type="int",
            description="Volume level from 0 to 100",
            required=True,
            minimum=0,
            maximum=100,
        )

        p_vol_amount = ParamSpec(
            name="amount",
            type="int",
            description="Amount to adjust volume (1-50)",
            required=False,
            default=10,
            minimum=1,
            maximum=50,
        )

        p_bright_level = ParamSpec(
            name="level",
            type="int",
            description="Brightness level from 5 to 100 (minimum 5 prevents a black screen)",
            required=True,
            minimum=5,
            maximum=100,
        )

        p_bright_amount = ParamSpec(
            name="amount",
            type="int",
            description="Amount to adjust brightness (1-50)",
            required=False,
            default=10,
            minimum=1,
            maximum=50,
        )

        return [
            # 5A Monitoring Tools
            ToolSpec(
                name="battery_status",
                description="Check battery charge level, power status, and estimated runtime.",
                params=(),
                level=Level.SAFE,
                handler=self._handle_battery_status,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "battery",
                    "battery status",
                    "battery level",
                    "how much battery is left",
                ),
            ),
            ToolSpec(
                name="cpu_status",
                description="Check current CPU utilization across logical cores.",
                params=(),
                level=Level.SAFE,
                handler=self._handle_cpu_status,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "cpu usage",
                    "cpu status",
                    "check cpu",
                    "how busy is my cpu",
                ),
            ),
            ToolSpec(
                name="disk_status",
                description="Check available and used disk space on a drive.",
                params=(p_drive,),
                level=Level.SAFE,
                handler=self._handle_disk_status,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "disk space",
                    "check disk",
                    "how much disk space do i have",
                    "disk space on {drive}",
                ),
            ),
            ToolSpec(
                name="ram_status",
                description="Check system RAM usage, free memory, and total memory.",
                params=(),
                level=Level.SAFE,
                handler=self._handle_ram_status,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "ram usage",
                    "memory usage",
                    "check ram",
                    "how much ram is free",
                ),
            ),
            ToolSpec(
                name="top_processes",
                description="Lists the top N processes by CPU or memory only; it cannot check whether one named program is running.",
                params=(p_count, p_sort),
                level=Level.SAFE,
                handler=self._handle_top_processes,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "top processes",
                    "show top processes",
                    "top {count} processes",
                    "what is using my {sort}",
                    "which programs use the most {sort}",
                ),
            ),
            ToolSpec(
                name="why_slow",
                description="Check system resource bottlenecks against fixed performance rules.",
                params=(),
                level=Level.SAFE,
                handler=self._handle_why_slow,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "why is my laptop slow",
                    "why is my computer slow",
                    "why is my pc slow",
                    "why is my laptop running slowly",
                    "why is my computer running slowly",
                    "my laptop is slow",
                    "my computer is slow",
                    "my pc is slow",
                    "system status",
                    "check system health",
                ),
            ),
            # 5B Audio Tools
            ToolSpec(
                name="audio_status",
                description="Check audio output device name, master volume level, and mute state.",
                params=(),
                level=Level.SAFE,
                handler=self._handle_audio_status,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "audio status",
                    "volume status",
                    "what is the volume",
                    "what is the volume level",
                    "is the volume muted",
                    "i cannot hear anything",
                    "i can not hear anything",
                    "no sound",
                ),
            ),
            ToolSpec(
                name="volume_set",
                description="Set the master audio volume level (0 to 100).",
                params=(p_vol_level,),
                level=Level.CONTROLLED,
                handler=self._handle_volume_set,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "set volume to {level}",
                    "set volume to {level} percent",
                    "set the volume to {level}",
                    "set the volume to {level} percent",
                    "volume {level}",
                    "volume to {level}",
                    "volume {level} percent",
                ),
            ),
            ToolSpec(
                name="volume_up",
                description="Increase master audio volume by an amount (1 to 50, default 10).",
                params=(p_vol_amount,),
                level=Level.CONTROLLED,
                handler=self._handle_volume_up,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "volume up",
                    "turn volume up",
                    "turn the volume up",
                    "increase volume",
                    "increase the volume",
                    "raise volume",
                    "louder",
                    "it is too quiet",
                    "volume up by {amount}",
                    "increase volume by {amount}",
                    "increase the volume by {amount}",
                ),
            ),
            ToolSpec(
                name="volume_down",
                description="Decrease master audio volume by an amount (1 to 50, default 10).",
                params=(p_vol_amount,),
                level=Level.CONTROLLED,
                handler=self._handle_volume_down,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "volume down",
                    "turn volume down",
                    "turn the volume down",
                    "decrease volume",
                    "decrease the volume",
                    "lower volume",
                    "lower the volume",
                    "quieter",
                    "it is too loud",
                    "volume down by {amount}",
                    "decrease volume by {amount}",
                    "decrease the volume by {amount}",
                ),
            ),
            ToolSpec(
                name="volume_mute",
                description="Mute the master audio output.",
                params=(),
                level=Level.CONTROLLED,
                handler=self._handle_volume_mute,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "mute",
                    "mute volume",
                    "mute sound",
                    "mute the sound",
                    "mute audio",
                ),
            ),
            ToolSpec(
                name="volume_unmute",
                description="Unmute the master audio output.",
                params=(),
                level=Level.CONTROLLED,
                handler=self._handle_volume_unmute,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "unmute",
                    "unmute volume",
                    "unmute sound",
                    "unmute the sound",
                    "unmute audio",
                ),
            ),
            # 5B Display Tools
            ToolSpec(
                name="brightness_get",
                description="Read current internal laptop display panel brightness level (0 to 100).",
                params=(),
                level=Level.SAFE,
                handler=self._handle_brightness_get,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "brightness",
                    "brightness level",
                    "what is the brightness",
                    "check brightness",
                ),
            ),
            ToolSpec(
                name="brightness_set",
                description="Set internal laptop display panel brightness (5 to 100).",
                params=(p_bright_level,),
                level=Level.CONTROLLED,
                handler=self._handle_brightness_set,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "set brightness to {level}",
                    "set brightness to {level} percent",
                    "set the brightness to {level}",
                    "set the brightness to {level} percent",
                    "brightness {level}",
                    "brightness to {level}",
                    "brightness {level} percent",
                ),
            ),
            ToolSpec(
                name="brightness_up",
                description="Increase internal display brightness by an amount (1 to 50, default 10).",
                params=(p_bright_amount,),
                level=Level.CONTROLLED,
                handler=self._handle_brightness_up,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "brightness up",
                    "turn brightness up",
                    "increase brightness",
                    "increase the brightness",
                    "raise brightness",
                    "brighter",
                    "my screen is too dim",
                    "screen is too dim",
                    "my screen is too dark",
                    "screen is too dark",
                    "brightness up by {amount}",
                    "increase brightness by {amount}",
                    "increase the brightness by {amount}",
                ),
            ),
            ToolSpec(
                name="brightness_down",
                description="Decrease internal display brightness by an amount (1 to 50, default 10).",
                params=(p_bright_amount,),
                level=Level.CONTROLLED,
                handler=self._handle_brightness_down,
                agent=self.name,
                needs_admin=False,
                phrases=(
                    "brightness down",
                    "turn brightness down",
                    "decrease brightness",
                    "decrease the brightness",
                    "lower brightness",
                    "lower the brightness",
                    "dim the screen",
                    "dimmer",
                    "my screen is too bright",
                    "screen is too bright",
                    "brightness down by {amount}",
                    "decrease brightness by {amount}",
                    "decrease the brightness by {amount}",
                ),
            ),
        ]
