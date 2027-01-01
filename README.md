# LOCA (Local Operating & Computer Assistant)

LOCA is a lightweight, offline-first personal assistant designed for Windows 11 laptops. It performs real system actions—such as system resource monitoring, volume and brightness control, Dark Mode toggling, opening settings pages, power state management, app window handling, file operations, and Wi-Fi diagnostics—without functioning as a free-form chatbot. LOCA operates via an offline rule-based parser and a strict safety layer with a fixed tool registry, optionally falling back to an AI brain (Groq first, provider fallback chain) only when online.

## Status
See the canonical `## Status` block in `docs/PROGRESS.md` for current tool count, declared count, snapshot ID, and phase.
- **Privacy & Release Docs:** See `docs/PRIVACY.md` for what is sent to Groq and stored locally, and `docs/RELEASE.md` for building and testing a clean release archive.

## Known limits
- Groq only (no offline local LLM yet; deterministic offline rule parser handles known phrases).
- PowerShell action lane is policy-classified (`action_policy.py`), not OS-sandboxed.
- Learning caches (`brain_examples.jsonl` / `lane_skills.jsonl`) use exact normalized-sentence matching only.
- Screen lane (`use_screen`) is strictly read-only (no clicks, typing, or screenshots).
- Evaluation harness (`scripts/eval_brain.py`) is incomplete (single-run nondeterministic counts only).
- Windows 11 only.

## Overview
- **AI Brain Core (`brain`):** Optional online intent-understanding fallback using Groq function calling:
  - Rules-first & learned-first: Deterministic rules run first. Replay cache (`data/brain_examples.jsonl`) runs second. Only unmatched requests query the Groq model.
  - Propose-Validate-Execute: The model only proposes tool calls. LOCA validates arguments, enforces permission levels, and routes through `ConfirmationManager`.
  - Quota Guard: Sliding-window minute limits (8 calls, 7,500 tokens) and daily budget (150 calls, 190,000 tokens) with atomic persistence in `data/brain_usage.json`.
  - Privacy: Standard-library `urllib.request` strictly confined to `loca/core/llm_client.py` with hardcoded host allowlist `api.groq.com`. See `docs/PRIVACY.md`.
  - Replay Cache: Exact matches execute without calling Groq (`(learned) I understood: ...`).
- **Network Agent (`network`):** Read-only network diagnostics, connectivity probing, adapter enumeration, Wi-Fi status, and SSRF-safe public site checks (see `docs/PROGRESS.md` for tool count):
  - `check_internet` (`SAFE`): Probes internet reachability and latency via direct TCP connections and DNS diagnostics. Phrases: `am i online`, `check internet`, `is the internet working`, `check my internet connection`.
  - `network_info` (`SAFE`): Lists active network adapters with IPv4 addresses and connection state, hiding loopback interfaces, marking virtual adapters, and withholding MAC addresses. Phrases: `show network adapters`, `network info`, `show my ip address`.
  - `wifi_status` (`SAFE`): Reports connected SSID, signal strength, and radio type via a single read-only launcher command. Phrases: `wifi status`, `which wifi am i connected to`, `show wifi details`.
  - `check_site` (`SAFE`): Tests public website reachability and latency on ports 443 and 80 with strict SSRF protections refusing loopback, private, link-local, multicast, and reserved addresses. Phrases: `is {host} reachable`, `check site {host}`.
- **File Agent (`files`):** Safe, bounded file search, inspection, non-destructive operations, and safe soft-delete trash:
  - `find_files` (`SAFE`): Searches files matching filters (size, name substring, extensions, modification date, sort orders). Reports honest match count (`Showing N of M matches.`). Results kept in memory for follow-up actions.
  - `file_info` (`SAFE`): Inspects metadata for a file or folder path (type, size, timestamps, parent folder).
  - `list_folder` (`SAFE`): Lists immediate directory contents non-recursively with types and sizes, folders first. Shown entries populate in-memory search results.
  - `reveal_result` (`CONTROLLED`): Selects a numbered search result in Windows File Explorer via `explorer.exe /select,<path>`.
  - `open_result` (`CONTROLLED`): Opens a numbered search result with its default application via `explorer.exe <path>`. Hard-coded deny list permanently blocks executables and scripts.
  - `create_folder` (`CONTROLLED`): Creates a new empty folder at the specified parent directory alias or absolute path. No natural phrase (invoked via `run create_folder where=... name=...` or AI).
  - `copy_result` (`CONTROLLED`): Copies search result file to destination folder with chunked binary transfer (8 MB chunks), disk space checks, and verification. Phrase: `copy result {n} to {to}`.
  - `move_result` (`CRITICAL`): Moves search result file to destination folder with informative confirmation prompt naming file, size, and destination. Phrase: `move result {n} to {to}`.
  - `rename_result` (`CRITICAL`): Renames search result file in its current folder with informative confirmation prompt naming old and new names. Blocks changing extensions to executable or script types. Phrase: `rename result {n} to {new_name}`.
  - `delete_result` (`CRITICAL`): Safely soft-deletes search result file into LOCA's own trash folder on the same volume with informative confirmation prompt. Phrases: `delete result {n}`, `remove result {n}`.
  - `list_trash` (`SAFE`): Lists items currently stored in LOCA's trash across fixed drive volumes. Phrases: `show trash`, `list trash`, `show the trash`.
  - `restore_trash_item` (`CONTROLLED`): Restores a trashed item back to its original location (or optional destination folder). Fails closed if a file already exists at the destination. Phrases: `restore item {n}`, `restore trash item {n}`.
  - `empty_trash` (`CRITICAL`): Permanently deletes a single trashed item (`item=N`) or all items in trash across all drives after explicit confirmation. Phrases: `empty trash`, `empty the trash`, `empty trash item {n}`, `permanently delete item {n}`.
- **Power Agent (`power`):** Safe power management and session controls with two-layer safety:
  - `lock_screen` (`CONTROLLED`): Immediately locks the workstation session via native Windows `user32.LockWorkStation`.
  - `sleep` (`CRITICAL`): Puts the laptop to sleep via `powrprof.SetSuspendState` after explicit `"yes"` confirmation.
  - `restart` (`CRITICAL`): Schedules a system restart in 30 seconds (`shutdown.exe /r /t 30`) after confirmation, abortable via `cancel shutdown`.
  - `shutdown` (`CRITICAL`): Schedules a system shutdown in 30 seconds (`shutdown.exe /s /t 30`) after confirmation, abortable via `cancel shutdown`.
  - `sign_out` (`CRITICAL`): Signs out of the current Windows session (`shutdown.exe /l`) after confirmation.
  - `cancel_shutdown` (`CONTROLLED`): Immediately aborts any pending scheduled shutdown or restart (`shutdown.exe /a`) without asking for confirmation.
- **App Agent (`apps`):** Discovers and launches any installed Windows Start menu application by name:
  - `open_app`: Opens an installed application via `explorer.exe shell:AppsFolder\<AppID>`. Protected administrative shells and tools are refused.
  - `open_protected_app`: Opens protected tools (`cmd`, `powershell`, `regedit`, `terminal`, etc.) after interactive `"yes"` confirmation (`CRITICAL`). Requires exact normalized name match.
  - `find_app`: Searches installed applications by name without launching anything.
  - `refresh_apps`: Refreshes the in-memory application cache from `Get-StartApps`.
- **Protected Tools Configuration (`config/settings.toml`):** Configurable `[apps] protected = [...]` list of sensitive tools and shells requiring explicit confirmation and refusal in `open_app`.
- **Safe Process Launcher (`loca/agents/launcher.py`):** Fixed, immutable lookup table mapping 12 targets to absolute paths rooted in `SystemRoot`. Subprocess is strictly confined to this single module across the entire codebase. Zero dynamic user or config input is permitted into `argv` (only validated AppIDs enter `explorer.exe shell:AppsFolder\<AppID>`). Processes are spawned with `shell=False` without blocking.
- **System Windows Agent (`system_windows`):** Exposes 12 `CONTROLLED` tools with `needs_admin=False` and zero parameters for fixed administrative utilities and Settings pages.
- **Tools Disabling Switch (`config/settings.toml`):**
  - Configurable `[tools] disabled = []` list.
  - Fails closed at startup and `--check` via `validate_tools_config()`; invalid types or unknown tool names abort startup immediately with exit code 1.
  - Enforced in `Orchestrator.execute()` prior to the permission gate and worker thread execution.
  - Refused calls are audited in SQLite history (`decision="refuse"`, `status="refused"`).
  - Compound commands enforce an all-or-nothing policy: if any constituent tool is disabled, the entire sequence halts immediately without executing any tool.
- **Controlled Hardware Actuation (Prompt 5B):** Hardware actuation tools for volume, mute, and display brightness with read-back verification and COM threading isolation.
- **Hardware Monitoring Agent (`SystemAgent`):** Includes 6 safe, read-only system monitoring tools using `psutil==7.2.2` with header `Top N by memory:` / `Top N by CPU:` and exclusion of LOCA's own process.
- **Natural Phrasing:** Offline regex-based parser maps ordinary phrases directly to registered tools without calling an AI brain.
- **Pre-Cleaning & Fillers:** Automatically removes polite and conversational filler (`loca`, `please`, `can you`, `could you`, etc.) and trailing punctuation (`.`, `?`, `!`) while preserving argument case and paths.
- **Compound Commands:** Supports chaining 2 to 3 commands via `,`, `;`, `and then`, `then`, or `and` (all-or-nothing execution).
- **Safety Guarantees:** Parser matches never bypass argument validation, permission tiers, or confirmation prompts.
- **Fuzzy Suggestions:** Uses `rapidfuzz` exclusively for non-executing "did you mean" hints on near-misses.
- **Safety Tiers:** `safe`, `controlled`, `critical`, `blocked` enforced fail-closed by `PermissionPolicy`.
- **Confirmation Flow:** `ConfirmationManager` enforces single-slot actions, 30s TTL, exact `"yes"` confirmation, and cancellation.
- **Stop Control:** Cooperative cancellation via `StopFlag` (`threading.Event`) and `Cancelled` exception; tools run inside daemon worker threads with 5s grace period.
- **SQLite History:** Thread-safe execution auditing logged to `data/loca.db` with source tracking (`source='parser'` or `source='direct'`) and raw typed text.
- **On-the-Spot Action Lane (Prompt 9B):** When no registered tool matches, Groq may propose a PowerShell script via `run_action(script, purpose)`. LOCA locally classifies it as `NEVER` (blocked), `READ-ONLY` (runs via `run_read_action`), or `CHANGE` (requires exact `"yes"` after displaying the verbatim script via `run_change_action`), caching verified skills locally in `data/lane_skills.jsonl`.

## Setup & Execution (PowerShell)

### 1. Create Virtual Environment
```powershell
$env:Path += ";$env:LOCALAPPDATA\Programs\Python\Launcher"
py -3.11 -m venv .venv
```

### 2. Install Requirements
```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 3. Run LOCA

#### Interactive Console
Start the interactive console loop:
```powershell
.venv\Scripts\python.exe -m loca
```

#### System Tray & Compact Window Mode (Prompt 10)
Run LOCA in the background with a Windows system-tray icon and compact input/output window (sharing the exact same safety rules, confirmations, and console commands):
```powershell
.venv\Scripts\python.exe -m loca --tray
```
Closing the window hides it to the tray (`Open LOCA`, `Status`, `Stop current action`, `Quit`). Only one LOCA instance (`console` or `--tray`) can run at a time (`data\loca.lock`).

*(Optional manual Windows startup — LOCA never modifies Windows Startup or Registry automatically)*: If you personally want `--tray` to start at sign-in, press `Win+R`, run `shell:startup`, and create a shortcut pointing to `C:\Users\SSN\Desktop\Project\.venv\Scripts\pythonw.exe -m loca --tray` with **Start in** set to `C:\Users\SSN\Desktop\Project`.

To verify the real tray icon and window build and shut down cleanly after 3 seconds without running any command or AI call:
```powershell
.venv\Scripts\python.exe -m loca --tray-smoke
```

Available console commands:
- **Natural Language Phrases:** Type ordinary phrases directly:
  - Network Diagnostics: `am i online`, `check internet`, `is the internet working`, `check my internet connection`, `show network adapters`, `network info`, `show my ip address`, `wifi status`, `which wifi am i connected to`, `show wifi details`, `is <host> reachable`, `check site <host>`.
  - File Search & Operations: `find files larger than <N> mb`, `find files bigger than <N> mb`, `find files over <N> mb`, `find files named <text>`, `find file <text>`, `search files for <text>`, `show result <N> in folder`, `show result <N> in its folder`, `where is result <N>`, `open result <N>`, `copy result <N> to <destination>`, `move result <N> to <destination>`, `rename result <N> to <new_name>`, `delete result <N>`, `remove result <N>`, `show trash`, `list trash`, `show the trash`, `restore item <N>`, `restore trash item <N>`, `empty trash`, `empty the trash`, `empty trash item <N>`, `permanently delete item <N>`.
  - System Monitoring: `cpu usage`, `ram usage`, `disk space`, `disk space on c`, `battery`, `top processes`, `top 3 processes`, `what is using my cpu`, `what is using my ram`, `why is my laptop slow`.
  - Installed Applications: `open <app>`, `launch <app>`, `start <app>`, `open app <app>` (e.g. `open chrome`, `open notepad`, `open calculator`), `open protected <app>`, `launch protected <app>` (e.g. `open protected command prompt`), `find app <text>`, `search for app <text>`, `do i have <text>`, `refresh apps`, `refresh app list`.
  - Power Management: `lock`, `lock screen`, `lock the screen`, `lock my laptop`, `lock the laptop`, `lock computer`, `lock my computer`, `sleep`, `go to sleep`, `put the laptop to sleep`, `put my laptop to sleep`, `restart`, `restart the laptop`, `restart my laptop`, `restart computer`, `restart my computer`, `reboot`, `reboot the laptop`, `shut down`, `shutdown`, `shut down the laptop`, `shut down my laptop`, `shut down computer`, `turn off the laptop`, `turn off the computer`, `power off the laptop`, `sign out`, `log out`, `logout`, `sign me out`, `cancel shutdown`, `cancel the shutdown`, `cancel restart`, `cancel the restart`, `abort shutdown`. (Note: `stop shutdown` is not a registered phrase and runs nothing).
  - Windows Utilities & Settings: `open task manager`, `open device manager`, `open control panel`, `open services`, `open system properties`, `open environment variables`, `open wifi settings`, `open bluetooth settings`, `open display settings`, `open sound settings`, `open apps settings`, `open windows update`.
  - Audio & Brightness: `audio status`, `set volume to 50%`, `volume up`, `volume down by 10`, `mute`, `unmute`, `screen brightness`, `set brightness to 75%`, `brightness up`, `brightness down by 15`, `it is too loud`, `i cannot hear anything`, `my screen is too bright`, `my screen is too dark`.
  - Core & Diagnostics: `ping`, `are you there`, `who are you`, `what can you do`, `wait 2 seconds`, `critical demo`.
  - Filler words and punctuation are automatically ignored (e.g. `Can you ping?`, `please ping`, `ping, please`).
  - Compound commands can be chained with commas, semicolons, or `and` for fixed-phrase tools (e.g. `ping and about`, `cpu usage and ram usage`). All parts must be valid for anything to run. Note: Compound commands containing app-placeholder phrases (`open {app}`) are not supported; LOCA opens one application at a time.
  - Near-misses provide hints without executing (e.g. typing `pingg` suggests `Did you mean: "ping"?`).
- `help` or `tools`: Lists registered tools, levels, agents, and descriptions.
- `run <tool> [param=value ...]`: Directly invokes a registered tool with arguments (e.g., `run ping`, `run about`, `run check_internet`, `run network_info`, `run wifi_status`, `run check_site host=example.com`, `run wait seconds=3`, `run critical_demo`, `run find_files where=downloads min_size_mb=100 sort=newest limit=5`, `run find_files min_size_mb=100 time_limit_seconds=60`, `run find_files min_size_mb=100 include_dev_folders=yes`, `run file_info path="C:\Users\SSN\Downloads\sample.pdf"`, `run list_folder path="C:\Users\SSN\Downloads" show=files limit=30`, `run create_folder where=documents name=Reports`, `run copy_result n=1 to=downloads`, `run move_result n=2 to=documents`, `run rename_result n=3 new_name="Summary_Final.pdf"`, `run delete_result n=1`, `run list_trash`, `run restore_trash_item n=1`, `run empty_trash item=1`, `run empty_trash`). Note: `find_files` skips developer and cache folders by default to prevent timeouts and non-deterministic results in heavy dependencies; pass `include_dev_folders=yes` to scan them.
- `confirm (yes/no)> `: Interactive prompt shown when a controlled (if configured) or critical action is requested. Enter `yes` to execute. Any other input cancels, prints `Cancelled. Nothing was run.`, and nothing else runs.
- `history [N]`: Shows formatted table of recent tool executions (default: 10, max: 50). Displays Time (local time), Tool, Level, Asked (-, yes, no), Result (ok, failed), and Message.
- `brain`: Displays current AI brain status (enabled/disabled, online/offline, provider, model, key presence, daily/minute quota usage, learned examples count, and next call availability).
- `details`: Prints the last raw tool or action output (capped), useful when `(AI answer)` summarizes a long (> 10 lines) result.
- `forget last` / `forget all` / `forget <exact sentence>`: Removes saved learned actions/phrases atomically.
- `privacy`: Prints a short summary of what LOCA sends to Groq and stores locally.
- `revoke screen consent`: Removes saved consent for read-only screen reading (`data/consent.json`).
- `stop`: Signals cooperative cancellation to any currently running tool handler.
- `exit` or `quit`: Gracefully exits the console (cancelling any pending confirmation).

### 4. Optional: Enable Groq AI Brain
To enable the optional online AI brain intent fallback:
1. Copy `.env.example` to `.env`:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Open `.env` and set your Groq API key:
   ```
   GROQ_API_KEY=your_key_here
   ```
3. In `config/settings.toml`, enable the brain and set the model:
   ```toml
   [brain]
   enabled = true

   [brain.providers.groq]
   model = "openai/gpt-oss-120b"
   ```
4. **Optional — Answer Directly From Qualifying System Results (Default OFF):** By default `answer_from_results = false` so NO tool output ever leaves your machine. To let LOCA answer questions directly from qualifying system-info tool outputs (`cpu_status`, `ram_status`, `disk_status`, `battery_status`, `top_processes`, `why_slow`, `check_internet`, `network_info`, `audio_status`, `brightness_get`) or share-safe `READ-ONLY` lane scripts, set `answer_from_results = true` under `[brain]` in `config/settings.toml`. Before sending, LOCA redacts profile paths/usernames (`<user>`), MACs, emails, long tokens, and sensitive lines (`[removed]`), strips all tool declarations (text-only second call within your same quota), and NEVER sends file listings, file contents, paths, Wi-Fi SSIDs, or `CHANGE` script outputs. Use `details` anytime to view the raw result.
5. **Optional — Read-Only Screen Inspection (`use_screen`, Default OFF):** By default `screen_control_enabled = false` so LOCA never reads windows or sends UI control text to Groq. To enable read-only screen inspection (no clicks, typing, key presses, mouse movement, or screenshots — clicking and typing are planned for Prompt 13B and not implemented), set under `[brain]` in `config/settings.toml`:
   ```toml
   [brain]
   screen_control_enabled = true
   # Optional customizations:
   # screen_title_apps = ["Settings", "File Explorer", "Notepad", "Calculator"]  # browsers/mail/chat always forbidden
   # screen_blocked_apps = [...]  # adds to non-shortenable core blocked terminals, editors, security & password managers
   ```
   To run a local offline screen-reading smoke probe on your desktop (prints visible window count, allowed titles vs `(hidden)`, and Settings controls without any network call or interaction):
   ```powershell
   .venv\Scripts\python.exe -m loca --screen-smoke
   ```
*(Note: `.env` is never committed. When the brain is disabled, LOCA operates 100% offline via deterministic rule parsing.)*

#### Startup Verification Check
Run pre-flight environment and configuration verification without opening the console (never touches `data/loca.db`):
```powershell
.venv\Scripts\python.exe -m loca --check
```

### 4. Run Tests
```powershell
.venv\Scripts\python.exe -m pytest
```

### 5. Run Snapshot Change-Tracking Tool
```powershell
# Before starting prompt N
.venv\Scripts\python.exe scripts\snapshot.py before <N>

# After finishing prompt N
.venv\Scripts\python.exe scripts\snapshot.py after <N>

# Verify CHANGELOG.md matches manifest comparison
.venv\Scripts\python.exe scripts\snapshot.py verify <N>
```
