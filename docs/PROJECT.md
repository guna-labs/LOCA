# LOCA: Local Operating & Computer Assistant

## 1. What LOCA Is
LOCA is a personal assistant designed for a Windows 11 laptop. It performs real, verified actions on Windows (system monitoring, audio volume, display brightness, Dark Mode, opening Settings pages, power management, app window control, file operations, and Wi-Fi diagnostics). LOCA is not a chatbot that only talks. It takes typed or spoken commands, identifies the required action, and safely executes it against local system APIs.

## 2. Machine Profile & Constraints
- **Operating System:** Windows 11 (personal local account, no domain)
- **Hardware:** Intel Core i3 CPU, 12 GB RAM, integrated graphics (no discrete GPU)
- **Budget:** Zero budget (strictly free, open-source, or free-tier tools)
- **Connectivity:** Internet is not always active; offline-first reliability is mandatory
- **Path and User Privacy:** Never record real username or machine hostnames; use `<user>` and `<computer>`

## 3. Scope of System Control

### Must-Have Capabilities
- **System Monitoring:** CPU, RAM, disk, and battery telemetry.
- **Diagnostics:** Heuristic analysis for "why is my laptop slow" without AI dependence.
- **Audio & Display:** Volume adjustment, muting, and screen brightness control.
- **Personalization:** Dark Mode toggling (Apps and System themes).
- **Settings:** Direct navigation to specific Windows Settings via `ms-settings:` URIs.
- **Power Management:** System lock, sleep, and restart/shutdown (with mandatory confirmation).
- **App Control:** Launching installed apps (via Start Menu/Store apps), window switching, minimizing, maximizing, and graceful closing.
- **File Management:** Safe file search, opening, folder creation, renaming, moving, copying, duplicate detection, and sending items to Recycle Bin.
- **Network Status:** Wi-Fi connection state, active SSID, and local/adapter IP reporting.
- **Natural Phrasing:** Understanding contextual intents (e.g., "my screen is too bright") via fallback.

### Best-Effort Capabilities
- Switching default sound output device (uses undocumented COM interfaces; fragile across OS updates).
- Night Light toggling (undocumented binary registry structure).
- Wi-Fi and Bluetooth radio on/off switching (driver-dependent via Windows Runtime radio APIs).
- Wallpaper adjustment, display resolution, scaling, and camera control.
- *Policy:* If Windows blocks or breaks these features, LOCA provides clear feedback and guides the user to perform the manual step rather than applying unstable hacks.

### Blocked by Windows
- Changing the default browser programmatically is restricted by Windows security policies; LOCA only opens the relevant Default Apps Settings page.

### Excluded from Version 1 (Out of Scope)
- General internet web search, browsing, or research workflows.
- Heavy frameworks or external processes: n8n, LangGraph, FastAPI, Docker, and local Ollama models.
- System modifications: Arbitrary registry writing, driver management, Windows service control, software install/uninstall.
- Running arbitrary user code (Python, Java, C++). (Note: the AI action lane in `action_policy.py` classifies model-proposed PowerShell scripts locally as `NEVER`/`READ-ONLY`/`CHANGE` and requires typed `"yes"` confirmation for `CHANGE`; it is policy-classified, not sandboxed.)
- Multilingual voice support (Tamil/Tanglish) and voice biometrics/authentication.
- Autonomous multi-step goal planning beyond fixed chains of two or three actions.

## 4. Brain Architecture & Offline-First Strategy
- **Rule Parser First:** High-speed regex and fuzzy matching runs entirely offline and incurs no network cost.
- **AI Brain Fallback:** Optional online fallback using an AI brain (Groq first, provider fallback chain) with structured function calling. Only invoked when offline parser matches nothing, network connectivity is confirmed, and an API key is configured.
- **Privacy Boundary:** Only raw user command text and function declarations are sent to the online brain. No personal files, paths, file contents, or database history leave the machine.
- **Non-blocking Key:** Provider API keys are configured via `.env` (e.g. `GROQ_API_KEY`). A missing key never blocks local execution or development.
- **Offline Indication:** When offline, LOCA clearly reports that the online brain is unreachable and accepts direct rule-based commands.

## 5. Security & Safety Principles
- **Design Principle (User Core Guideline):** Capabilities are learned and introduced on the spot by the AI in later prompts; only the safety rules are fixed. So build a SMALL set of GENERAL tools with parameters and clear plain-language descriptions of the tool and of every parameter (the future AI brain will read these descriptions to choose tools and fill arguments). Do not build one tool per sentence.
- **Four Safety Levels:** `safe` (runs immediately), `controlled` (runs and logs; confirmation configurable), `critical` (requires explicit typed/spoken "yes"), and `blocked` (permanently rejected).
- **No Direct AI Execution:** The AI cannot run raw code without LOCA validation. Proposed tool calls go through the fixed registry, and proposed PowerShell scripts (`run_action`) are classified locally by `action_policy.py` (`NEVER` refused, `READ-ONLY` runs after policy, `CHANGE` needs typed `"yes"` confirmation).
- **Destructive Action Safety:** Deleting files requires user confirmation and only routes to the Windows Recycle Bin; permanent deletion is blocked.
- **Task Cancellation:** Long-running loops (e.g., file searches) check a shared cancellation token, allowing the user to cancel anytime via `stop`.
- **Admin Privilege:** LOCA never self-elevates; any operation requiring administrative elevation returns instructions for manual execution.
- **Audit Logging:** Every command, chosen tool, arguments, and outcome are logged into a local SQLite database.

## 6. User Interface
- **Phase 1-9:** Clean interactive console UI for text input, confirmations, and log feedback.
- **Phase 10:** Lightweight system tray icon with a compact status window showing current state, active agent, listening indicator, recent history, and a stop button. No large dashboards.
- **Voice (Deferred):** Voice input was prototyped in Prompt 11, removed in Prompt 11R, and its placeholder files were removed in Prompt 14. See `docs/DESIGN.md` (`Deferred: voice`).

## 7. AI-Behaviour Acceptance Criteria
The following six criteria govern all AI and command interpretation in LOCA:
1. **An unclear command never runs:** LOCA shows "Did you mean ..." suggestions, or asks a short clarifying question, instead of guessing.
   - Status today: Partly met.
   - Evidence: `RuleParser.suggest()` uses RapidFuzz to surface "Did you mean: ..." hints on near misses (`tests/test_parser.py::test_parser_suggest_near_miss`), returning unparsed commands without running them; in Prompt 6, ambiguous app names return candidate lists without running (`"I found several matches: A, B, C. Say the exact name, for example: open A."`, `tests/test_app_agent.py::test_open_app_resolution_paths`), unknown apps report closest matches (`"I could not find an app named '<query>'. Closest: ..."`), and compound app commands return `"I open one app at a time. Say: open <app>."`; interactive clarifying questions are planned for Prompt 9.
2. **LOCA only executes what it understood:** a rule match or validated model output, never a guess.
   - Status today: Met by rules.
   - Evidence: `Orchestrator.handle_text()` only executes `ToolCall` objects returned by strict regex matching in `RuleParser.parse()`, returning `ok=False` and running nothing when unmatched (`tests/test_parser.py`, `tests/test_orchestrator.py`); validated model output is planned for Prompt 9.
3. **After every action LOCA says what it did and the result, and says when a change needs verification on the device.**
   - Status today: Met by rules.
   - Evidence: All registered tools (see the `Status` block in `docs/PROGRESS.md` for current count) return a typed `Result` with an explicit human-readable message, and all hardware actuation, window-opening, power tools, and file reveal/open tools set `needs_device_check=True` stating "(needs verification on your device)" (`tests/test_audio_display.py`, `tests/test_system_windows.py`, `tests/test_app_agent.py`, `tests/test_power.py`, `tests/test_file_agent.py`).
4. **Dangerous actions need an exact "yes"; refusals and cancellations are never executed.**
   - Status today: Met by rules.
   - Evidence: `ConfirmationManager` enforces an exact case-insensitive "yes" token with single-slot 30s TTL, discarding on any other input (`tests/test_confirmation.py`); real CRITICAL tools exist for `sleep`, `restart`, `shutdown`, `sign_out`, and `open_protected_app`, all requiring explicit confirmation (`tests/test_power.py`, `tests/test_app_agent.py`); compound commands containing any CRITICAL tool are refused upfront (`"A command that needs confirmation must be sent on its own. Say each command separately."`) so no earlier command runs before confirmation (`tests/test_power.py`).
5. **The rule-based core works without internet; LOCA says plainly when online help (AI brain) is not available.**
   - Status today: Partly met.
   - Evidence: The rule-based parser and tool registry operate completely offline with no network dependencies (`tests/test_parser.py`); the AI brain (Groq first, provider fallback chain) fallback and its plain offline reporting message are planned for Prompt 9 in `loca/core/brain.py` and `loca/core/connectivity.py`.
6. **LOCA is honest about its limits:** it says it cannot do something instead of pretending, and every action is recorded in history.
   - Status today: Partly met.
   - Evidence: Every tool execution, refusal, and cancellation is recorded in `data/loca.db` with status and decision (`tests/test_history.py`, `tests/test_system_windows.py`); in Prompt 6, protected administrative tools and shells cannot be opened via `open_app` and return an explicit refusal instruction (`"<name> is a protected tool. To open it say: open protected <name>."`, `tests/test_app_agent.py`), and compound app commands plainly state limit `"I open one app at a time. Say: open <app>."`; in Prompt 7A, executable and script files are refused by `open_result` with an explicit security block message (`Cannot open '<name>': executable and script files (.ext) are permanently blocked for safety`), out-of-range indices report exact bounds, and invalid paths fail closed (`tests/test_file_agent.py`); out-of-scope requests are planned for Prompt 9.

A test set of about 50 phrasings, scored for rules only versus rules plus AI brain (Groq first, provider fallback chain), is planned for Prompt 9.

## 8. Launcher guarantees (Prompt 5C)
1. **Deterministic Phrase Routing:** Deterministic phrase routing always wins over heuristic interpretation or LLM fallback.
2. **Fixed Target Table:** No tool may ever launch a binary not defined in the fixed, immutable target table.
3. **No Dynamic Injection into `argv`:** No process launcher may ever pass dynamic user text or config text into `argv`.
4. **Enforced Disabling:** Any tool disabled in settings (`config/settings.toml`) must be refused before permission evaluation, recorded in history, and immediately halt compound command execution (all-or-nothing).
5. **Direct Settings Addressing:** Windows settings pages must be addressed via fixed `ms-settings:` URIs, never by simulated clicks or shell execution.
6. **Fail-Closed Principle:** LOCA must fail closed if an unrecognised tool or target is encountered.


