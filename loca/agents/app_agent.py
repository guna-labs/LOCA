"""Application agent for LOCA.

Provides tools to search, refresh, and launch installed Windows Start menu applications
by name. Enforces confirmation for protected shells and administrative tools.
Built in Prompt 6.
"""

from typing import Any, Callable

from loca.agents.app_index import (
    Ambiguous,
    Match,
    NotFound,
    OneAppRefusal,
    is_protected,
    normalize,
    parse_start_apps,
    resolve,
    search_apps,
)
from loca.agents.launcher import LaunchError, launch_app, list_start_apps
from loca.core.models import Agent, Level, ParamSpec, Result, ToolSpec
from loca.utils.config import DEFAULT_PROTECTED_APPS, Settings


class AppAgent(Agent):
    """Agent providing safe, verified access to Windows Start menu applications."""

    def __init__(
        self,
        launcher_fn: Callable[..., Any] | None = None,
        list_apps_fn: Callable[..., Any] | None = None,
        stop_flag: Any = None,
        settings: Settings | None = None,
    ) -> None:
        super().__init__(
            name="apps",
            description="Application discovery and launch agent for Windows Start menu apps.",
        )
        self._launcher = launcher_fn or launch_app
        self._lister = list_apps_fn or list_start_apps
        self._stop = stop_flag
        self._settings = settings
        self._index: list[tuple[str, str]] | None = None

    def _get_protected_terms(self) -> tuple[str, ...]:
        if self._settings and hasattr(self._settings, "apps") and self._settings.apps:
            return getattr(self._settings.apps, "protected", DEFAULT_PROTECTED_APPS)
        return DEFAULT_PROTECTED_APPS

    def get_index(self, force: bool = False) -> list[tuple[str, str]]:
        """Lazily retrieves or rebuilds the in-memory application index.

        A failed build is never cached.
        """
        if self._index is not None and not force:
            return self._index

        raw_json = self._lister(stop_flag=self._stop)
        parsed = parse_start_apps(raw_json)
        self._index = parsed
        return parsed

    def tools(self) -> list[ToolSpec]:
        """Returns the 4 application tools."""
        p_app = ParamSpec(
            name="app",
            type="str",
            description="Name of the application to open",
            sensitive=False,
        )
        p_prot_app = ParamSpec(
            name="app",
            type="str",
            description="Exact name of the protected application to open",
            sensitive=False,
        )
        p_find_app = ParamSpec(
            name="app",
            type="str",
            description="Application search query",
            sensitive=False,
        )

        return [
            ToolSpec(
                name="open_app",
                description="Opens an installed application by name from the Windows Start menu.",
                level=Level.CONTROLLED,
                handler=self._handle_open_app,
                agent=self.name,
                params=(p_app,),
                phrases=("open {app}", "launch {app}", "start {app}", "open app {app}"),
            ),
            ToolSpec(
                name="open_protected_app",
                description="Opens a protected system shell or administrative application after confirmation.",
                level=Level.CRITICAL,
                handler=self._handle_open_protected_app,
                agent=self.name,
                params=(p_prot_app,),
                phrases=("open protected {app}", "launch protected {app}"),
            ),
            ToolSpec(
                name="find_app",
                description="Searches installed Start menu apps (top 8 matches only); it does not check if an app is running.",
                level=Level.SAFE,
                handler=self._handle_find_app,
                agent=self.name,
                params=(p_find_app,),
                phrases=("find app {app}", "search for app {app}", "do i have {app}"),
            ),
            ToolSpec(
                name="refresh_apps",
                description="Refreshes the in-memory Start menu application list.",
                level=Level.SAFE,
                handler=self._handle_refresh_apps,
                agent=self.name,
                params=(),
                phrases=("refresh apps", "refresh app list", "update app list"),
            ),
        ]

    def _handle_open_app(self, app: str) -> Result:
        protected_terms = self._get_protected_terms()

        # Refuse upfront if the query itself matches a protected term
        if is_protected(app, protected_terms=protected_terms):
            return Result(
                ok=False,
                message=f"{app} is a protected tool. To open it say: open protected {app}.",
                tool="open_app",
            )

        try:
            index = self.get_index()
        except LaunchError as e:
            return Result(ok=False, message=str(e), tool="open_app")
        except Exception as e:
            return Result(ok=False, message=f"Failed to load application index: {e}", tool="open_app")

        try:
            res = resolve(app, index, protected_terms=protected_terms)
        except ValueError as e:
            return Result(ok=False, message=str(e), tool="open_app")

        if isinstance(res, OneAppRefusal):
            return Result(ok=False, message=res.message, tool="open_app")

        elif isinstance(res, Match):
            entry = res.entry
            # Double check if the resolved entry is protected
            if is_protected(app, entry=entry, protected_terms=protected_terms):
                return Result(
                    ok=False,
                    message=f"{entry[0]} is a protected tool. To open it say: open protected {entry[0]}.",
                    tool="open_app",
                )
            try:
                self._launcher(entry[1])
                msg = f"Opening {entry[0]} (needs verification on your device)."
                if getattr(res, "note", None):
                    msg = f"{msg} {res.note}"
                return Result(
                    ok=True,
                    message=msg,
                    needs_device_check=True,
                    tool="open_app",
                )
            except LaunchError as e:
                return Result(ok=False, message=str(e), tool="open_app")
            except Exception as e:
                return Result(ok=False, message=f"Failed to launch {entry[0]}: {e}", tool="open_app")

        elif isinstance(res, Ambiguous):
            cands = ", ".join(res.candidates)
            example = res.candidates[0] if res.candidates else app
            return Result(
                ok=False,
                message=f"I found several matches: {cands}. Say the exact name, for example: open {example}.",
                tool="open_app",
            )

        elif isinstance(res, NotFound):
            if res.nearest:
                near = ", ".join(res.nearest)
                return Result(
                    ok=False,
                    message=f"I could not find an app named '{app}'. Closest: {near}.",
                    tool="open_app",
                )
            return Result(
                ok=False,
                message=f"I could not find an app named '{app}'.",
                tool="open_app",
            )

        return Result(ok=False, message=f"Unrecognized resolution result for '{app}'.", tool="open_app")

    def _handle_open_protected_app(self, app: str) -> Result:
        try:
            index = self.get_index()
        except LaunchError as e:
            return Result(ok=False, message=str(e), tool="open_protected_app")
        except Exception as e:
            return Result(ok=False, message=f"Failed to load application index: {e}", tool="open_protected_app")

        norm_q = normalize(app)
        exact_matches = [e for e in index if normalize(e[0]) == norm_q]

        if len(exact_matches) == 1:
            entry = exact_matches[0]
            try:
                self._launcher(entry[1])
                return Result(
                    ok=True,
                    message=f"Opening {entry[0]} (needs verification on your device).",
                    needs_device_check=True,
                    tool="open_protected_app",
                )
            except LaunchError as e:
                return Result(ok=False, message=str(e), tool="open_protected_app")
            except Exception as e:
                return Result(ok=False, message=f"Failed to launch {entry[0]}: {e}", tool="open_protected_app")

        elif len(exact_matches) > 1:
            sorted_exact = sorted(exact_matches, key=lambda e: (0 if "!" in e[1] else 1, e[1]))
            if all(e[0] == sorted_exact[0][0] for e in sorted_exact):
                entry = sorted_exact[0]
                note = f" ({len(sorted_exact)} entries are named {entry[0]}; opened the first)"
                try:
                    self._launcher(entry[1])
                    return Result(
                        ok=True,
                        message=f"Opening {entry[0]} (needs verification on your device).{note}",
                        needs_device_check=True,
                        tool="open_protected_app",
                    )
                except LaunchError as e:
                    return Result(ok=False, message=str(e), tool="open_protected_app")
                except Exception as e:
                    return Result(ok=False, message=f"Failed to launch {entry[0]}: {e}", tool="open_protected_app")
            else:
                cands = ", ".join(e[0] for e in sorted_exact[:3])
                return Result(
                    ok=False,
                    message=f"I found several exact matches: {cands}. Say the exact name.",
                    tool="open_protected_app",
                )

        else:
            # Check for candidate suggestions
            close = [e[0] for e in index if norm_q in normalize(e[0]) or normalize(e[0]) in norm_q]
            if close:
                cands = ", ".join(close[:3])
                return Result(
                    ok=False,
                    message=f"I could not find an exact match for '{app}'. Candidates: {cands}. Protected apps require an exact name match.",
                    tool="open_protected_app",
                )
            return Result(
                ok=False,
                message=f"I could not find an app named '{app}'. Protected apps require an exact name match.",
                tool="open_protected_app",
            )

    def _handle_find_app(self, app: str) -> Result:
        try:
            index = self.get_index()
        except LaunchError as e:
            return Result(ok=False, message=str(e), tool="find_app")
        except Exception as e:
            return Result(ok=False, message=f"Failed to load application index: {e}", tool="find_app")

        protected_terms = self._get_protected_terms()
        matches = search_apps(app, index, protected_terms=protected_terms, limit=8)

        if not matches:
            return Result(ok=True, message=f"No apps found matching '{app}'.", tool="find_app")

        formatted = "\n".join(f"- {m}" for m in matches)
        return Result(ok=True, message=f"Found applications:\n{formatted}", tool="find_app")

    def _handle_refresh_apps(self) -> Result:
        try:
            index = self.get_index(force=True)
            return Result(ok=True, message=f"Found {len(index)} apps.", tool="refresh_apps")
        except LaunchError as e:
            return Result(ok=False, message=str(e), tool="refresh_apps")
        except Exception as e:
            return Result(ok=False, message=f"Failed to refresh applications: {e}", tool="refresh_apps")
