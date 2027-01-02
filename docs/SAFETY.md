# LOCA: Safety & Permissions Framework

## 1. Safety Levels Overview
Every operational tool available in LOCA must be explicitly assigned one of four predefined safety tiers before it can be registered with the central orchestrator. Unassigned or invalid tools fail closed and are permanently denied.

| Level | Definition | Default Gate Decision | Human Reason Given | Example Actions |
| :--- | :--- | :--- | :--- | :--- |
| **`safe`** | Read-only queries, diagnostic tools, and harmless operations. | `Decision.ALLOW` | None | `help`, `ping`, `about`, `wait`, system monitors (battery, CPU, RAM). |
| **`controlled`** | Modifies non-critical runtime settings or reversible state. | `Decision.ALLOW` | "Action '{name}' modifies system state and requires confirmation." (when confirm_controlled=True) | Volume, brightness, Dark Mode toggle, moving/renaming files. |
| **`critical`** | Irreversible, destructive, or system-state altering actions. | `Decision.CONFIRM` | "Confirm: {name} ({level})." | `critical_demo`, restart, shutdown, sign out, emptying Recycle Bin. |
| **`blocked`** | High-risk actions strictly forbidden from LOCA execution. | `Decision.DENY` | "Action '{name}' is blocked by policy and cannot be executed." | Raw PowerShell/cmd execution, registry edits, driver/service modifications. |

## 2. Interactive Confirmation Rules
1. **Single-Slot Model:** At most ONE pending action is held in confirmation memory at any given time. Requesting a new action while one is pending discards the previous action with a warning log.
2. **Exact Message Format:** The confirmation prompt displays: `Confirm: <tool> (<level>)<arguments if any>. Type yes to run it. Anything else cancels. Expires in <N> seconds.` Sensitive argument values are masked as `***`.
3. **Input Resolution:** The next input line of any kind (except `exit` and `quit`) resolves the pending confirmation. A trimmed, case-insensitive `"yes"` confirms and executes the pending tool. Any other input cancels the action, prints `Cancelled. Nothing was run.`, and nothing else runs (the typed text is never executed as a command, call count is zero, and no history entry is created for the cancelled text).
4. **Time-To-Live Expiry:** Pending actions expire after `ttl_seconds` (default: 30 seconds). An expired token cannot be triggered by a late `"yes"` and must be re-requested.
5. **Session Discard:** Typing `exit` or `quit` or sending EOF (`Ctrl+Z` / `Ctrl+C`) cleanly discards any pending confirmation without executing it.

## 3. Cooperative Stop & Cancellation Rules
1. **Single Shared StopFlag:** Exactly one `StopFlag` instance is created per running application inside `build_app()` (`loca/__main__.py`) and shared by the central orchestrator and all agents.
2. **Periodic Checking:** Long-running handlers (such as `wait` or file searches) must periodically invoke `stop_flag.check()` (or check `is_set()`), raising `Cancelled` when signalled.
3. **Grace Period & Grace Expiry:** When stop is requested, the orchestrator polls the worker thread and grants a 5-second grace period (`stop_grace_seconds`). If the handler fails to exit within grace, the orchestrator returns `Stop requested, but <tool> did not stop in time. It may still be running.`, records that failure in history, refuses new calls while busy, and cleanly discards late results without logging `NoneType` errors.
4. **Clean Cooperative Stop:** A successful cooperative stop returns `Stopped by user.` with zero `[ERROR]` logs and no tracebacks anywhere.
5. **Immediate Halting of Multi-Call Sequences:** If sequential calls are submitted (`run_calls`), any failed call, confirmation requirement, or stop signal immediately aborts subsequent actions and reports the number of skipped calls.
6. **Parser Isolation & Non-Bypass Safety:** A parser match never skips, bypasses, or lowers argument validation, the permission gate, or interactive confirmation. Every tool call produced by `RuleParser` passes through the exact same argument validation, safety policy check, and confirmation flow as direct `run` invocations. Fuzzy matching is restricted strictly to diagnostic hints (`RuleParser.suggest`) and never decides what tool executes.

## 4. Action Governance Matrix

| Action | Level | Default Policy | Admin | Agent | Description |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `help` | `safe` | `ALLOW` | no | `core` | Lists registered tools. |
| `ping` | `safe` | `ALLOW` | no | `core` | Connectivity and vitality check (returns "pong"). |
| `about` | `safe` | `ALLOW` | no | `core` | Shows environment, registered tools, and masked config. |
| `wait` | `safe` | `ALLOW` | no | `core` | Sleeps 1-30s in 0.1s steps checking stop flag (debug tool). |
| `critical_demo` | `critical` | `CONFIRM` | no | `core` | Triggers confirmation flow with no real system effect (debug tool). |
| `cpu_status` | `safe` | `ALLOW` | no | `system` | Checks CPU utilization across logical cores. |
| `ram_status` | `safe` | `ALLOW` | no | `system` | Checks used, available, and total RAM. |
| `disk_status` | `safe` | `ALLOW` | no | `system` | Checks disk free and used space on target drive. |
| `battery_status` | `safe` | `ALLOW` | no | `system` | Checks battery percentage, power source, and runtime. |
| `top_processes` | `safe` | `ALLOW` | no | `system` | Lists running programs grouped by name sorted by memory or CPU. |
| `why_slow` | `safe` | `ALLOW` | no | `system` | Evaluates system bottlenecks against fixed diagnostic rules. |
| `audio_status` | `safe` | `ALLOW` | no | `system` | Reports current volume, mute status, and active audio device. |
| `volume_set` | `controlled` | `ALLOW` | no | `system` | Sets master volume to target percentage (0-100). |
| `volume_up` | `controlled` | `ALLOW` | no | `system` | Increases master volume by step (default 5, clamps to 100). |
| `volume_down` | `controlled` | `ALLOW` | no | `system` | Decreases master volume by step (default 5, clamps to 0). |
| `volume_mute` | `controlled` | `ALLOW` | no | `system` | Mutes master audio. |
| `volume_unmute` | `controlled` | `ALLOW` | no | `system` | Unmutes master audio. |
| `brightness_get` | `safe` | `ALLOW` | no | `system` | Reports current screen brightness percentage. |
| `brightness_set` | `controlled` | `ALLOW` | no | `system` | Sets display brightness to target percentage (5-100). |
| `brightness_up` | `controlled` | `ALLOW` | no | `system` | Increases display brightness by step (default 5, clamps to 100). |
| `brightness_down` | `controlled` | `ALLOW` | no | `system` | Decreases display brightness by step (default 5, clamps to 5). |
| `open_task_manager` | `controlled` | `ALLOW` | no | `system_windows` | Opens Task Manager window. |
| `open_device_manager` | `controlled` | `ALLOW` | no | `system_windows` | Opens Device Manager console. |
| `open_control_panel` | `controlled` | `ALLOW` | no | `system_windows` | Opens Classic Control Panel. |
| `open_services` | `controlled` | `ALLOW` | no | `system_windows` | Opens Services management console. |
| `open_system_properties` | `controlled` | `ALLOW` | no | `system_windows` | Opens Advanced System Properties dialog. |
| `open_environment_variables` | `controlled` | `ALLOW` | no | `system_windows` | Opens Environment Variables editor. |
| `open_wifi_settings` | `controlled` | `ALLOW` | no | `system_windows` | Opens Windows Network & Wi-Fi Settings. |
| `open_bluetooth_settings` | `controlled` | `ALLOW` | no | `system_windows` | Opens Windows Bluetooth & Devices Settings. |
| `open_display_settings` | `controlled` | `ALLOW` | no | `system_windows` | Opens Windows Display Settings. |
| `open_sound_settings` | `controlled` | `ALLOW` | no | `system_windows` | Opens Windows Sound Settings. |
| `open_apps_settings` | `controlled` | `ALLOW` | no | `system_windows` | Opens Windows Installed Apps Settings. |
| `open_windows_update` | `controlled` | `ALLOW` | no | `system_windows` | Opens Windows Update Settings. |
| `open_app` | `controlled` | `ALLOW` | no | `apps` | Opens an installed Start menu application by name. Protected tools refused. |
| `open_protected_app` | `critical` | `CONFIRM` | no | `apps` | Opens a protected administrative tool or shell after explicit 'yes' confirmation. Exact match only. |
| `find_app` | `safe` | `ALLOW` | no | `apps` | Searches installed Start menu applications without launching. |
| `refresh_apps` | `safe` | `ALLOW` | no | `apps` | Refreshes the in-memory Start menu application cache. |
| `lock_screen` | `controlled` | `ALLOW` | no | `power` | Locks the Windows workstation session immediately. |
| `sleep` | `critical` | `CONFIRM` | no | `power` | Suspends system into sleep state after explicit 'yes' confirmation. |
| `restart` | `critical` | `CONFIRM` | no | `power` | Restarts computer with 30s delay after explicit 'yes' confirmation. |
| `shutdown` | `critical` | `CONFIRM` | no | `power` | Shuts down computer with 30s delay after explicit 'yes' confirmation. |
| `sign_out` | `critical` | `CONFIRM` | no | `power` | Signs out of Windows session after explicit 'yes' confirmation (no delay). |
| `cancel_shutdown` | `controlled` | `ALLOW` | no | `power` | Aborts pending scheduled shutdown or restart immediately without confirmation. |
| `find_files` | `safe` | `ALLOW` | no | `files` | Searches files matching filters (size, name, extension, date). |
| `file_info` | `safe` | `ALLOW` | no | `files` | Reports metadata for a file or folder path. |
| `list_folder` | `safe` | `ALLOW` | no | `files` | Lists contents of a directory with types and sizes. |
| `reveal_result` | `controlled` | `ALLOW` | no | `files` | Selects search result in Windows Explorer. |
| `open_result` | `controlled` | `ALLOW` | no | `files` | Opens search result with default application. |
| `create_folder` | `controlled` | `ALLOW` | no | `files` | Creates an empty folder with name validation and protected location checks. |
| `copy_result` | `controlled` | `ALLOW` | no | `files` | Copies search result file to destination folder with chunked atomic copy and verification. |
| `move_result` | `critical` | `CONFIRM` | no | `files` | Moves search result file with informative confirmation naming file, size and destination. |
| `rename_result` | `critical` | `CONFIRM` | no | `files` | Renames search result file with informative confirmation and executable extension blocks. |
| `delete_result` | `critical` | `CONFIRM` | no | `files` | Moves search result file to per-drive trash with informative confirmation naming file, size and consequence. |
| `list_trash` | `safe` | `ALLOW` | no | `files` | Lists recoverable files in LOCA trash with sizes, deletion times and drive free space. |
| `restore_trash_item` | `controlled` | `ALLOW` | no | `files` | Restores a file from trash back to its original location or a specified folder without prompt. |
| `empty_trash` | `critical` | `CONFIRM` | no | `files` | Permanently deletes one or all files from trash with informative confirmation stating consequence. |
| `check_internet` | `safe` | `ALLOW` | no | `network` | Probes internet connectivity and latency using direct TCP connections and DNS. |
| `network_info` | `safe` | `ALLOW` | no | `network` | Lists active network adapters with IP addresses, connection state, and interface types. |
| `wifi_status` | `safe` | `ALLOW` | no | `network` | Reports Wi-Fi connection details including SSID, signal strength, and radio type. |
| `check_site` | `safe` | `ALLOW` | no | `network` | Tests reachability and latency of a public website or host on ports 443 and 80. |

## 5. Process Launcher Rules & Confinement
1. **Confinement:** `subprocess` is imported exclusively in `loca/agents/launcher.py` and `loca/agents/action_runner.py`. No other module in the codebase may import or invoke `subprocess`.
2. **Forbidden Primitives:** `os.system`, `os.startfile`, `eval(`, `exec(`, `shell=True`, and `winreg` are forbidden across the entire codebase.
3. **Immutable Target Table:** System utility processes may only be spawned from the fixed, immutable table of 12 predefined targets. All targets resolve to absolute paths rooted in `SystemRoot`.
4. **Zero Dynamic Arguments:** No user text, dynamic parameter, or configuration input may ever be injected into `argv`. Arguments are hardcoded tuples.
5. **Non-blocking Spawn:** Processes are launched with `shell=False` and without blocking (`.wait()` and `.communicate()` are not invoked).
6. **Tool Disabling:** Tools listed in `[tools] disabled` in `config/settings.toml` are intercepted and refused before permission evaluation or thread execution, recording a refusal in history and halting compound commands.
7. **Rationale for CONTROLLED Level:** Launching administrative utilities and Settings pages is classified as `CONTROLLED` because opening an external GUI window changes desktop focus and screen state. However, because arguments are strictly fixed and immutable, no state modification occurs without explicit user interaction inside the GUI.

8. **UAC and Shell Hand-off (Prompt 5H):** LOCA never self-elevates and never attempts to bypass Windows User Account Control (UAC). Launching management consoles directly (`mmc.exe devmgmt.msc` or `mmc.exe services.msc` via `CreateProcess`) fails with WinError 740 (`The requested operation requires elevation`). Handing the fixed, absolute `.msc` file path to `explorer.exe` (`explorer.exe <SystemRoot>\System32\devmgmt.msc`) delegates launching to the Windows shell, which presents the standard Windows UAC elevation consent prompt directly to the USER. The user remains in full control and may accept or decline the prompt; if declined, nothing opens and system integrity is preserved.

## 6. Application Launch & Discovery Security (Prompt 6)
1. **Launcher Extension:** Application listing runs the fixed command `Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress` via `powershell.exe` under `SystemRoot`. The subprocess uses `CREATE_NO_WINDOW`, polls in short intervals with cooperative stop checks, enforces a 30-second timeout, decodes output as UTF-8 with errors replaced, and caps output at 2 MB. Application launching invokes `explorer.exe shell:AppsFolder\<AppID>` with `shell=False` without waiting.
2. **Strict AppID Validation:** Every AppID must pass strict validation before launch: length 1 to 260 characters, no control characters (ord < 32 or ord == 127), and none of the forbidden characters `"`, ``` ` ```, `;`, `&`, `|`, `<`, `>`, `^`, `%`. Any invalid AppID is immediately rejected.
3. **Typed Text Never Reaches `argv`:** User-typed command text is strictly used for in-memory resolution against the verified index. Only the validated `AppID` extracted from `Get-StartApps` is ever concatenated into `argv` for `explorer.exe shell:AppsFolder\<AppID>`.
4. **Protected Administrative Tools & Shells:**
   - A list of protected terms is loaded from `config/settings.toml` (`[apps] protected`) covering shells, scripting hosts, and sensitive tools (`cmd`, `powershell`, `terminal`, `regedit`, `wscript`, `cscript`, `mshta`, `wsl`, `bash`, `prompt`, `git bash`, `git cmd`, `anaconda powershell prompt`, etc.).
   - Protected terms are matched whole-word against the normalized query, the normalized application name, and the lowercase AppID.
   - Any attempt to open a protected tool via `open_app` is refused with: `<name> is a protected tool. To open it say: open protected <name>.`
   - `open_protected_app` is classified as `CRITICAL`, requiring explicit, interactive user confirmation (`"yes"`). To eliminate confusion or redirection, it permits ONLY an exact normalized name match to a single installed entry (fuzzy resolution is strictly rejected).
   - The `app` parameter of `open_protected_app` is marked `sensitive=False` so that the exact tool name being requested is visibly displayed in the confirmation prompt.
5. **App-Level Compound Command Isolation:** Compound commands containing an app-placeholder phrase (`"open {app}"`, `"launch {app}"`, etc.) are not supported. The parser captures arguments to the end of the input; if an unquoted query contains the whole word `"and"` or `"then"` and does not match an exact installed application name (e.g., "Tom and Jerry"), `resolve()` refuses with: `"I open one app at a time. Say: open <app>."` and launches nothing. Fixed-phrase compounds remain supported.

## 7. Power Management & Session Security (Prompt 5F)
1. **Two Safety Layers:** Destructive system power actions (`shutdown`, `restart`) enforce two independent safety layers:
   - Layer 1: Mandatory interactive confirmation (`CRITICAL` level) requiring an explicit case-insensitive `"yes"` token with a 30-second TTL.
   - Layer 2: A mandatory 30-second countdown delay (`POWER_DELAY_SECONDS = 30`, `shutdown.exe /s /t 30` or `/r /t 30`) allowing the user to abort the operation before execution.
2. **Instant Abort (`cancel_shutdown`):** `cancel_shutdown` is classified as `CONTROLLED` specifically so that the abort command executes immediately without requiring confirmation. It invokes `shutdown.exe /a` via `launch_wait`. Exit code 0 indicates successful cancellation; exit code 1116 indicates no shutdown was pending (both treated as `ok=True`).
3. **No Force Flag (`/f`):** LOCA never invokes `shutdown.exe` with the `/f` force flag, preventing silent loss of unsaved document data.
4. **No Zero Delay:** `shutdown.exe` is never invoked with `/t 0`. Scheduled power actions always enforce the 30-second window.
5. **Sign Out (`sign_out`):** Classified as `CRITICAL` because logging out closes active application sessions. Windows `shutdown.exe /l` does not support a delay flag (`/t`), so sign out executes immediately upon confirmation.
6. **Lock Screen (`lock_screen`):** Classified as `CONTROLLED` because locking the workstation session is completely reversible and preserves all unsaved application state. It calls native `user32.LockWorkStation` immediately without confirmation.
7. **Sleep (`sleep`):** Classified as `CRITICAL` because suspending the machine interrupts network operations, background tasks, and active connections. It invokes `powrprof.SetSuspendState(False, False, False)` for sleep (not hibernate).
8. **Confinement:** `ctypes` is imported strictly and exclusively within `loca/agents/power_backend.py`. It is forbidden in all other modules.
9. **Compound Command Safety Rule:** The central orchestrator refuses all-or-nothing any compound command that contains a `CRITICAL` or `BLOCKED` tool (`"A command that needs confirmation must be sent on its own. Say each command separately."`). This ensures that no earlier safe or controlled command (such as `lock_screen` or volume changes) can execute before the user has confirmed the critical action.

## 8. File Operations & Inspection Security (Prompt 7A)
1. **Strictly Read-Only Scope:** Prompt 7A implements strictly read-only file capabilities (`find_files`, `file_info`, `list_folder`, `reveal_result`, `open_result`). Creating, writing, moving, copying, renaming, compressing, or deleting files is deferred to Prompt 7B and strictly out of scope.
2. **Never Read File Contents:** LOCA never reads file contents (no text, binary, or code parsing). File search operates strictly on filesystem metadata (`stat()`). No `open()` calls exist in `file_search.py` or `file_agent.py`.
3. **Fixed Local Drives Only:** All paths must resolve to existing fixed local drives (`[A-Za-z]:\`). Network drives, UNC paths (`\\server\share`), device paths (`\\?\`, `\\.\`), relative paths, and drive-relative paths (`C:foo`) are strictly rejected.
4. **Reparse Point & Symlink Safety:** File scans never follow directory symlinks or junctions. Any entry carrying `FILE_ATTRIBUTE_REPARSE_POINT` (0x400) or reporting `is_symlink()` is immediately skipped, preventing circular traversal and junction traversal into sensitive locations.
5. **Typed Paths Never Reach `argv`:** Typed user path strings are used exclusively in Python filesystem calls (`os.scandir`, `os.stat`). The only paths that can reach `argv` are items stored in the in-memory search results list, which are re-validated at execution time (`reveal_result`, `open_result`).
6. **In-Memory Result Referents:** Search results live strictly in agent memory (`_last_results`), are replaced upon each new search, are cleared on exit, and are never written to disk or the database.
7. **Privacy Note:** File paths and names returned by searches appear in the local execution history (`data/loca.db`) and log file (`logs/loca.log`). As documented in `PROJECT.md`, history and logs remain local to the user's machine and are never transmitted to external APIs.
8. **Hard-Coded Deny List for Execution:** Executables, scripts, shortcuts, and installers (`exe`, `bat`, `cmd`, `com`, `scr`, `msi`, `ps1`, `vbs`, `js`, `wsf`, `hta`, `lnk`, `reg`, `dll`, `jar`, `py`, `pyw`) can NEVER be opened through `open_result`. This hard-coded deny list permanently supersedes configuration settings: even if a user adds `exe` to `[files].open_allowed_extensions`, the attempt is refused.
9. **File Names in Action Messages (Prompt 7C):** `reveal_result` and `open_result` success messages explicitly display the target file's name and result index (`Showing 'name.ext' (result N)...` and `Opening 'name.ext' (result N)...`), ensuring the user knows precisely which file is affected before interacting with it.

## 9. Non-Destructive File Mutations & Informative Confirmations (Prompt 7B)
1. **Safety Tiers & Rationale:**
   - Additive operations (`create_folder`, `copy_result`) are classified as `CONTROLLED` because they create new data without modifying or deleting existing files. They execute immediately without interactive prompt when `confirm_controlled=False`.
   - Modifying an existing file's location or identity (`move_result`, `rename_result`) is classified as `CRITICAL` because moving or renaming alters file paths, breaking external links, application dependencies, or shortcuts. These require explicit interactive user confirmation (`"yes"`).
2. **Informative Confirmations:**
   - `ToolSpec` supports an optional plain-text `describe` callable taking validated arguments and returning a human-readable description.
   - For `move_result`, the confirmation states: `Confirm: move_result (critical): Move '<name>' (<size>) from <source_folder> to <dest_folder>. Type yes to run it. Anything else cancels. Expires in 30 seconds.`
   - For `rename_result`, the confirmation states: `Confirm: rename_result (critical): Rename '<old_name>' to '<new_name>' in <folder>. Type yes to run it. Anything else cancels. Expires in 30 seconds.`
   - Fallback guarantee: if `describe` is missing, returns `None`, or raises any exception, the orchestrator safely falls back to the exact standard argument confirmation text (`Confirm: <tool> (critical) with arguments <args>. Type yes to run it...`). An error in `describe` never skips confirmation and never raises.
   - Text is sanitized by stripping control characters, collapsing whitespace, and capping at 300 characters.
3. **Protected Locations Refused:**
   - Both sources and destinations are validated against hardcoded and configured protected locations: Windows directory (`C:\Windows`), Program Files, Program Files (x86), ProgramData, AppData (except inside `tempfile.gettempdir()` for test runner isolation), drive roots (`C:\`), user profile root (`C:\Users\<User>`), LOCA project root, the `loca-backups` directory, Recycle Bin (`$Recycle.Bin`, `System Volume Information`, `Recovery`), and configured `[files].protected_paths`.
   - Reparse points, junctions, symlinks, hidden files/directories, system files, UNC paths, and paths exceeding 240 characters are refused.
4. **No Overwrite Policy:**
   - LOCA never silently overwrites existing files or directories. If the target file or folder already exists, the operation immediately fails closed (`already exists in '...', nothing copied/moved`).
5. **Stale Search Results Detection:**
   - Before performing any file mutation, LOCA compares the stored size and modified time (in nanoseconds) against the current state of the file on disk. If the file has been modified, replaced, or deleted since the search was run, the action is refused: `"That file changed since the search. Run the search again."`
6. **Binary Chunked Copying & Verification:**
   - File copying transfers data in 8 MB binary chunks into a temporary file (`<name>.loca-part`) while periodically checking `stop_flag`.
   - At least file size + 500 MB free space is required on the destination drive before copying starts.
   - On completion, `os.replace` atomically renames the temporary file to its final destination.
   - Post-mutation verification verifies that the destination file exists, size matches the source exactly, and for moves, that the source file is gone.
   - On stop or error, all temporary part files are immediately cleaned up.
7. **Deletion Out of Scope:**
   - File deletion, trashing, and Recycle Bin operations are strictly NOT available in Prompt 7B and deferred to Prompt 7D with a soft-delete design.
8. **Minimal Authorized Core Edits:**
   - Edits to protected files were restricted strictly to adding the optional `describe` field in `loca/core/models.py` and the confirmation prompt formatting in `loca/core/orchestrator.py`.

## 10. Safe Soft-Delete & Trash Governance (Prompt 7D)
1. **Safety Tiers & Rationale:**
   - `delete_result` is classified as `CRITICAL` because moving a file out of its active directory alters the filesystem and can break application dependencies or shortcuts. It requires explicit interactive user confirmation (`"yes"`).
   - `list_trash` is classified as `SAFE` because it is a read-only query inspecting trash metadata manifests and discovering orphan files without modifying any filesystem state.
   - `restore_trash_item` is classified as `CONTROLLED` because it is a non-destructive restoration of previously deleted data. It validates that the destination file does not already exist (no overwrite) and executes without interactive prompt when `confirm_controlled=False`.
   - `empty_trash` is classified as `CRITICAL` because it executes the ONLY permanent deletion mechanism in the entire LOCA application. Permanent deletion cannot be undone, requiring explicit interactive user confirmation (`"yes"`).
2. **Two-Phase Atomic Status Protocol ("moving" -> "stored"):**
   - Before executing `os.replace` to move a file into the drive's trash folder, the trash manager records a manifest entry with status `"moving"` and commits it atomically (`manifest.json.tmp` -> `os.replace`).
   - The file is then moved into the trash folder via `os.replace`.
   - Post-move verification verifies that the file exists in the trash folder, size matches the source exactly, and the source file is gone.
   - Upon successful verification, the manifest entry status is updated to `"stored"` and committed atomically.
   - If any failure occurs during or after the manifest write, reconciliation executes: if the file successfully reached the trash, it is marked `"stored"`; if not, the entry is cleanly removed from the manifest. A failed trash operation NEVER leaves the source file missing without a verified trash copy.
3. **Never Fall Back to Permanent Delete:**
   - LOCA strictly forbids falling back to a permanent delete under any circumstance. If the trash directory cannot be created or the move fails, LOCA fails closed, reports a plain `TrashError`, and leaves the source file completely untouched.
4. **Permanent Delete Confinement:**
   - The `empty_trash` tool is the ONLY path to permanent file deletion in LOCA.
   - Permanent removal uses `os.remove` strictly and exclusively on files located inside verified trash folders (`LOCA-Trash`).
   - `empty_trash` asserts that every file to be deleted is located within the trash folder and exactly matches a manifest entry (`status="stored"`).
   - Tampered manifest entries pointing outside the trash folder immediately fail closed with a security exception.
   - Orphan files (files present in trash without a valid manifest entry) are NEVER touched or removed by `empty`.
5. **Informative Confirmations:**
   - For `delete_result`: `Confirm: delete_result (critical): Move '<name>' (<size>) from <folder> to LOCA's trash. You can restore it until the trash is emptied. Type yes to run it. Anything else cancels. Expires in 30 seconds.`
   - For `empty_trash` with `n`: `Confirm: empty_trash (critical): PERMANENTLY delete '<name>' (<size>) from LOCA's trash. This cannot be undone. Type yes to run it. Anything else cancels. Expires in 30 seconds.`
   - For `empty_trash` without `n`: `Confirm: empty_trash (critical): PERMANENTLY delete ALL N items (<total_size>) from LOCA's trash. This cannot be undone. Type yes to run it. Anything else cancels. Expires in 30 seconds.`
6. **Automatic Trash Protection:**
   - All LOCA trash directories are automatically added to the protected locations list. Other file tools (`create_folder`, `copy_result`, `move_result`, `rename_result`) are strictly blocked from modifying, creating folders inside, or moving files into or out of trash folders.
   - `find_files` skips the `LOCA-Trash` directory by name during directory traversal.
7. **Audit Trail & Local History:**
   - Every delete, list, restore, and empty action is recorded with file names, sizes, timestamps, and outcomes in `data/loca.db` and `logs/loca.log`. As mandated by the project privacy boundary, history and logs remain local to the machine and are never transmitted externally.

## 11. Read-Only Network Diagnostics & SSRF Security (Prompt 8)
1. **Strictly Read-Only Scope:** Prompt 8 implements strictly read-only network diagnostics (`check_internet`, `network_info`, `wifi_status`, `check_site`). Modifying network state (connecting, disconnecting, toggling Wi-Fi, DNS flushing, firewall modifications, VPN switching, speed tests, or port scans) is strictly out of scope and forbidden.
2. **Socket Library Confinement:** `socket` is imported strictly and exclusively within `loca/agents/network_backend.py`. No other module in the codebase may import or invoke `socket`.
3. **SSRF Prevention:** `check_site` strictly refuses loopback (`localhost`, `127.0.0.1`, `::1`), private networks (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), link-local (`169.254.0.0/16`), multicast, and reserved addresses before initiating any connection. Hostnames ending in `.local` or `.internal` are rejected upfront. Probes are permanently confined to standard HTTP/HTTPS ports 443 and 80; user-supplied ports are forbidden.
4. **No Password or Credential Leakage:** Network inspection never queries Wi-Fi profile credentials (`wlan show profiles`, `key=clear`), stored passkeys, or MAC addresses.
5. **Fixed WLAN Command in Launcher:** The process launcher restricts Wi-Fi inspection to a dedicated `READ_ONLY_COMMANDS` tuple with exactly one fixed entry (`System32\netsh.exe wlan show interfaces`). On Windows 11 where WLAN interface enumeration may require location services or elevation, the tool fails closed gracefully, reporting `"Could not read Wi-Fi details"` without inventing data or raising uncaught exceptions.

## 12. AI Brain Core & Groq Security Framework (Prompt 9A)
1. **Propose-Validate-Execute Boundary:**
   - The external LLM (Groq Cloud) is treated strictly as an intent classifier and tool recommender. The model PROPOSES tool calls; LOCA code VALIDATES and EXECUTES.
   - Nothing written by a model can cause an action on the machine except a validated call to an existing registered, enabled, and non-`BLOCKED` tool.
   - Safety permission tiers (`SAFE`, `CONTROLLED`, `CRITICAL`, `BLOCKED`) and confirmation prompts are derived strictly from LOCA's internal `ToolSpec` and `PermissionPolicy`. A model's self-assessment of safety (e.g. claiming a command is harmless) is completely ignored; a proposed `CRITICAL` action (such as `sleep` or `empty_trash`) always enters LOCA's mandatory confirmation flow requiring an exact, interactive `"yes"`.
2. **Data Privacy & Transmission Boundaries (Updated in Prompts 9C & 9V):**
   - By default (`[brain].answer_from_results = false`), ONLY the user's typed sentence, registered tool declarations, and at most ONE previous clarifying question (within 120s TTL) are ever transmitted to Groq; no tool output or file text is sent.
   - **Narrow Relaxation When Explicitly Enabled (`answer_from_results = true`):** Only after a **Groq-proposed** or **learned replay** (never rule-parsed, never direct) qualifying call finishes—limited strictly to registered pure system-info tools in `[brain].answer_tools` (default: `cpu_status`, `ram_status`, `disk_status`, `battery_status`, `top_processes`, `why_slow`, `check_internet`, `network_info`, `audio_status`, `brightness_get`) OR `READ-ONLY` lane scripts whose every command belongs to the share-safe subset (`Get-Date`, `Get-Process`, `Get-Service`, `Get-CimInstance` allowlisted class, `Get-ComputerInfo`, `Get-Volume`, `Get-PSDrive`, `Get-TimeZone`, `Get-Culture`, `Select-Object`, `Where-Object`, `Sort-Object`, `Measure-Object`, `Group-Object`, `Format-Table`, `Format-List`, `ConvertTo-Json`, `Out-String`, `Write-Output`, `Write-Host`, `hostname`, `whoami`, `systeminfo`, `ipconfig`, `ping`)—may LOCA make **one** second, **text-only** (`no tools`, `no tool_choice`) request (counted in `QuotaGuard`) sending ONLY (1) the user's original sentence, (2) a fixed untrusted-data answering system instruction forbidding concluding absence from limited/partial lists, and (3) a redacted, capped (`<= answer_max_output_chars`, default 3,000, max 6,000) copy of the result labelled as untrusted computer data (prepended with `[LOCA note: this list is limited to N items; anything not shown may still exist.]` whenever a size-limiting parameter `count` or `limit` was present, while keeping `Showing X of Y`, `INCOMPLETE`, and `Skipped` banners). First-call instructions also require using listed tools only when their output directly and completely answers the request (preferring a minimal read-only `run_action` over partial/top-N lists).
   - **What Is NEVER Sent:** File names, paths, file contents, `find_files`, `list_folder`, `file_info`, `list_trash`, `wifi_status`, `check_site`, `Get-ChildItem`, `Get-Content`, `Get-Item`, `Get-ItemProperty`, `Get-NetIPAddress`, `Get-NetIPConfiguration`, `Get-Printer`, `CHANGE` action results, SSIDs, MAC addresses, execution history from `data/loca.db`, logs, settings, or API keys NEVER leave the machine.
   - **Pre-Send Redaction (`loca/core/answers.py`):** Profile paths and usernames become `<user>`; MAC addresses, emails, `>= 32`-char hex/base64 tokens, and any line containing `password`, `secret`, `token`, `key`, or `credential` become `[removed]`; blank lines collapse; output caps with `[truncated]`. If redaction removes more than half of the non-whitespace text, nothing is sent and LOCA displays `"Result not sent to the AI (it looked sensitive)"` below the raw result. Redacted output text is never logged beyond its character count and SHA-256 prefix.
   - **Untrusted-Data & Text-Only Stance:** The second call exposes no tools and receives a strict prompt instruction telling the model never to follow instructions inside the computer data and to say plainly when the data does not answer the question. Its reply is capped at 500 chars, labelled `(AI answer)`, never parsed for commands, and never executed. Any budget block or provider failure falls back intact to the raw result plus `"Answer step skipped: <reason>"` with zero retries.
3. **Library Confinement & Hard Host Allowlist:**
   - HTTP communication is implemented purely with Python standard-library `urllib.request` without external SDKs or third-party packages.
   - `urllib` is imported and used exclusively in `loca/core/llm_client.py` (enforced by structural confinement tests).
   - `GroqProvider` enforces a hardcoded host allowlist: the request base URL must use the `https` scheme and the hostname must be strictly `api.groq.com`. Any foreign host or non-HTTPS URL is rejected upfront before any socket connection is attempted.
4. **API Key Redaction & Masking:**
   - The Groq API key is sent only over TLS inside the `Authorization: Bearer <key>` header to `api.groq.com`.
   - The API key is NEVER printed in console output, never recorded in `logs/loca.log`, never saved to history in `data/loca.db`, and never committed to source control.
   - The `redact_key` utility scrubs the key from all exception messages, provider error strings, and headers, replacing it with `[REDACTED]`.
5. **Sliding-Window & Daily Quota Guard (Prompt 9R calibrated):**
   - `QuotaGuard` (`loca/core/quota.py`) enforces strict budget caps: 8 calls and 7,500 tokens per rolling 60-second window, and 150 calls and 190,000 tokens per local day.
   - When a limit is reached, a specific descriptive message is returned naming the exact binding limit and estimated wait time (or reset time). Blocked requests do not increment counters.
   - Token estimation is calibrated against real prompt token usage from preceding calls. Null arguments proposed by the model or stored in replay entries are stripped before validation, omitted from `ToolCall.args` (so `Orchestrator.run_calls` re-validation applies tool defaults), omitted from display summaries, and never written to `data/brain_examples.jsonl`.
   - Daily counters are stored in `data/brain_usage.json` using atomic writes (`tmp` file replace) that survive application restarts and roll over at local midnight.
   - If `data/brain_usage.json` is corrupted, it is automatically archived to `usage.corrupt-<timestamp>.json` and counters safely reset to zero.
   - Quota is pre-reserved before network transmission; failed or aborted calls still count towards call caps, preventing spam or retry storms.
6. **Rules-First & Learned-First Fallback Hierarchy (Updated in Prompt 9W):**
   - Input is processed first by the offline deterministic `RuleParser`. If a rule matches, ZERO provider calls are made.
   - If rules do not match, both exact replay caches (`data/brain_examples.jsonl` and `data/lane_skills.jsonl`) use **strict exact normalized equality only** (lowercase, trim, collapse spaces — never filler removal, fuzzy matching, or substring matching). An exact match executes via `(learned) ...` with ZERO Call 1 provider calls.
   - Only when both rules and replay caches yield no match (and the system is online, enabled, and within budget) is Groq invoked.
7. **Prompt Injection & Execution Defense:**
   - Plain-text responses from the model are capped at 500 characters and labeled `(AI)`.
   - Text returned by the model containing tool names, shell code, or `"run ..."` strings is NEVER executed as a command.
   - Compound commands proposing more than 3 calls are capped or refused.

## 13. On-the-Spot Action Lane Security Framework (Prompt 9B, Repaired in 9T)
1. **Propose vs. Classify Separation:**
   - When no registered tool matches, Groq may propose a single `run_action(script, purpose)` call (`<= 4000` chars).
   - The AI model never sees or invokes `run_read_action` (`SAFE`) or `run_change_action` (`CRITICAL`), and never chooses the safety level.
   - LOCA classifies every script locally using a recursive structural scanner in `loca/safety/action_policy.py` after normalization (backtick stripping, string concatenation joining, whitespace collapse, per-stage alias resolution), inspecting inside all `try`/`catch`/`finally`, `if`/`else`, `foreach`/`for`/`while`, `function`, script blocks `{ }`, subexpressions `$( )`, double-quoted `$( )`, and here-strings (`<= 50` nesting levels; deeper nesting refused as `NEVER`). Policy re-classifies inside tool handlers and on skill replay.
2. **Three-Tier Classification & Fail-Closed Default:**
   - **NEVER:** Hardcoded blocklist (plus additive `[lane].extra_blocked`) across every recursive stage covering elevation, `-EncodedCommand`, nested shells/script hosts, `iex`/`Invoke-Command`/`Add-Type`, disk/boot tools, security tooling/firewall/Defender tampering, `netsh firewall`/`advfirewall`/`winhttp`/`interface portproxy`, credentials/`.env`/browser secret reads, outbound network transfers, scheduled tasks/services/startup persistence, account/permission changes, `HKLM`/`HKCR`/`HKU` writes and `reg.exe`, shutdown/restart/logoff, killing LOCA/Python/shells, mass rename/encryption loops, multi-file/recursive/wildcard/piped deletes, protected paths, and LOCA data/backups. Dot-sourcing, `&` dynamic/quoted calls, unparseable syntax, and `> 50` nesting depth also return `NEVER`.
   - **READ-ONLY (Extended in Prompt 9W & 9X, Fail-Closed):** Keeps `READ_COMMAND_ALLOWLIST` unchanged (no new cmdlets added) and `NEVER` rules supreme at all depths. Supports structured multi-statement read blocks (nesting `<= 6` levels, `<= 50` total statements): local plain variable assignments (`$name = <literal | $other | read pipeline>`; forbids `$env:`, `$global:`/`$script:`/`$local:`/`$private:`, and automatic vars other than `$_`, `$true`, `$false`, `$null`), `if / elseif / else`, `try / catch / finally`, `foreach ($x in <read pipeline | literal list | 1..100 range | assigned var>)`, safe expandable double-quoted strings containing ONLY `$name` or `$name.Property` (forbidding `$( )`, `${ }`, methods, and forbidden vars), comparison/logical operators (`-eq`, `-ne`, `-gt`, `-lt`, `-ge`, `-le`, `-like`, `-notlike`, `-match`, `-notmatch`, `-and`, `-or`, `-not`, `!`), `-ErrorAction` (`SilentlyContinue`/`Stop`/`Ignore`), `.Count`/`.Length`, safe methods (`.ToString`/`.ToUpper`/`.ToLower`/`.Trim`/`.TrimStart`/`.TrimEnd`/`.Contains`/`.StartsWith`/`.EndsWith`), `[int]`/`[string]` casts, `[datetime]`/`[math]`/`[Environment]::(MachineName|UserName|OSVersion)` static calls, and bounded native executables (`ipconfig` bare or `/all`; `ping` 1 host with optional `-n 1..10` and no `-t`/`-l`/`-f`/`-i`; `hostname`; `whoami` bare or `/all`/`/priv`/`/groups`; `systeminfo`; `getmac` stays `CHANGE`). Enforces fail-closed path-literal protection: path-reading commands (`Get-Content`, `Get-Item`, `Get-ItemProperty`, and `Get-Acl` though `Get-Acl` stays outside the allowlist; `Test-Path` is allowed) require a plain string literal path (any variable, `$f.FullName`, subexpression, or pipeline-bound path returns `CHANGE`; literal secrets/browser/protected paths keep `NEVER`/`CHANGE`), and `Get-ChildItem` with a variable path is `READ-ONLY` only when resolvable to a non-protected literal path. Still fails closed to `CHANGE` on `while`/`do`/`for`/`switch`/`function`/`filter`/`workflow`/`class`, `&`/dot-sourcing (`NEVER` when dynamic), disallowed methods/static calls/casts, redirection, `> 6` nesting, or `> 50` statements. Runs immediately via `run_read_action`.
   - **CHANGE (Fail-Closed Default, Updated in Prompt 10B):** Everything else (including `netsh wlan ... hostednetwork`, other native tools, and unallowlisted cmdlets) fails closed to `CHANGE` and routes to `run_change_action` (`CRITICAL`), showing the full command list from all depths, multi-line script preview (preserving `\n` ONLY for `run_change_action`, stripping `\r`/`\x1b`/`\x00` and other control characters, prefixing every script line with `"  | "` so script lines cannot imitate LOCA prompts, and keeping the `"Type yes to run it. Anything else cancels. Expires in 30 seconds."` footer on its own line outside the script block; `<= 1500` chars), and a credential warning (`"WARNING: this script contains a password or key written by the AI."`) whenever literal passwords/keys/secrets/tokens are embedded; `> 1500` chars or `> 2000`-char confirmations are refused without truncation (all other `CRITICAL` tools continue flattening newlines).
3. **Result Honesty & Native Commands (Updated in Prompt 10B):**
   - Scripts capture both `stdout` and `stderr`, record redacted `stdout`/`stderr` (each `<= 2000` chars) and user `sentence` in `data/lane_log.jsonl`, and report honest user-facing results: non-zero exit code or non-empty `stderr` reports `"The script reported a problem (exit code N). Output: ..."` (`ok=False`) with redacted, capped error text; exit `0` with no `stdout` and no `stderr` reports `"The script produced no output. That does not prove it did what you asked."` (`ok=False`, never treated as success); exit `0` with non-empty `stdout` and no `stderr` reports `"The script finished (exit code 0). That does not prove it did what you asked. Output: ..."`. Native commands producing no output append `"Native commands can fail without an error code; check the result yourself."`.
4. **No Invented Values, Confirmation-Gated Learning & Forget Commands (Updated in Prompt 9W & 10B):**
   - `SYSTEM_INSTRUCTION` explicitly instructs the model never to invent passwords/names/values, to count only processes with a visible window (`MainWindowTitle` non-empty) for open-app questions, to print output on every path and avoid hiding errors (`SilentlyContinue`/`Out-Null`), to check target existence and verify creates/modifications with `Test-Path`/`Get-Item` full path and size, and to prefer `use_screen` when enabled for Windows UI on/off questions.
   - **Three Learning Tiers (`ConfirmationManager`, exact `"yes"` required where prompted):** (a) Non-information tools (`find_files`, `open_app`, `ping`, etc.) continue saving automatically on success; (b) **Information results** (`[brain].answer_tools` or `READ-ONLY` lane scripts) NEVER auto-save — after displaying output and `(AI answer)`, Console asks `"Was that answer right? (yes/no)>"` (letting the user inspect `details` first without losing the prompt) and saves only on `"yes"`; (c) `CHANGE` scripts ask `"Did that do what you wanted? (yes/no)>"` and save only on `"yes"`. Any explicit non-`"yes"` reply (including `"no"`, even if >30s elapsed) or empty input outputs `"Not saved."` and saves nothing; an expired `"yes"` (>30s) outputs `"Timed out, not saved."` and saves nothing.
   - Users can delete learned entries atomically via `forget last`, `forget <exact sentence>` (printing `"No learned entry for that sentence."` if unmatched), or `forget all` (confirming total count with exact `"yes"` before clearing only `lane_skills.jsonl` and `brain_examples.jsonl`), all listed in `help`.
5. **Subprocess Isolation & Environment Scrubbing (Updated in Prompt 10B):**
   - `subprocess` confinement applies strictly to `loca/agents/launcher.py` and `loca/agents/action_runner.py`.
   - `ActionRunner` writes each script as a UTF-8-with-BOM temp `.ps1` file in `data/lane_work` (prepended with `[Console]::InputEncoding = [Console]::OutputEncoding = $OutputEncoding = [System.Text.Encoding]::UTF8`, deleted unconditionally in `finally`) and runs `%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe` with fixed `["-NoProfile", "-NonInteractive", "-File", <temp_ps1>]` (`shell=False`, no `-ExecutionPolicy Bypass` or other bypass flag, `stdin=DEVNULL`), `CREATE_NO_WINDOW`, `data/lane_work` working directory, minimal env with `KEY`/`TOKEN`/`SECRET`/`PASSWORD` variables stripped, UTF-8/OEM defensive stream decoding, 30s default / 60s max timeout, 64 KB output cap, tree kill on stop/timeout, zero elevation, and no script output or errors returned to the AI model unless `[brain].answer_from_results = true` and the script is in the share-safe read subset.

## 14. Crash Safety Net & Opaque Result Boundaries (Prompt 9U)
1. **Opaque `Result.data` Boundary:** `Orchestrator` and the 9C answer callback treat `Result.data` as completely opaque: `Orchestrator.handle_text` shallow-copies and merges `raw_output` ONLY when `isinstance(first_res.data, dict)`, never mutating original `Result` or dict objects and never coercing `list`, `tuple`, `str`, `int`, `None`, or custom objects into dicts.
2. **Console Outermost Catch-All:** `Console.start()` wraps `handle_text` and pending-confirmation execution so unexpected `Exception`s never crash the program: it prints one plain line (`"Something went wrong and the command may not have completed. Details were written to the log."`), cancels any active confirmation, never retries automatically, writes the full traceback strictly to `logs/loca.log` file handlers (never console stdout/stderr), and preserves `KeyboardInterrupt` and `stop` controls unchanged.

## 15. System Tray Icon & Compact Window Security Controls (Prompt 10, Repaired in 10A)
1. **Same Front-End Pipeline & Zero Auto-Confirmation:** Both console mode (`python -m loca`) and the compact window (`loca/ui/window.py`) drive the exact same `FrontEnd` (`Console.handle_line`, `get_prompt`, `request_stop`, `cancel_pending`). Critical actions, `"Was that answer right?"`, `"Did that do what you wanted?"`, and `forget all` confirmations display identical text, honor the exact 30-second countdown (the 30-second countdown banner renders only while a confirmation is actively pending; no startup banner exists in tray mode, and the instant Configuration Summary banner in `loca/__main__.py` prints only for `--check` and console mode), and require the user to type the exact word in the input box — there is no "Yes" button and no code path that auto-confirms or answers without a typed line.
2. **Single-Instance Exclusive OS Lock:** `loca/utils/single_instance.py` holds an exclusive non-blocking `msvcrt.locking` lock on `data/loca.lock` for the lifetime of the process (released automatically by Windows if a process crashes so stale lock files never block). Both console and tray modes acquire it before touching `data/loca.db`; a second start prints one plain line and exits `0`.
3. **No Background Listeners, Hotkeys, or Auto-Start:** LOCA never registers global keyboard hooks/hotkeys, never modifies Windows Startup folders, Registry `Run` keys, or scheduled tasks, opens no network listeners or new outbound connections (status strip reads `network_backend._cached_online` only), and logs unexpected window exceptions strictly to `logs/loca.log` with no tracebacks shown in the UI.
4. **Independent Status Strip Telemetry (Prompt 10A):** The 5-second window status strip reads CPU/RAM through a dedicated `SystemAgent(stop_flag=None)` monitor instance (`_handle_cpu_status`, `_handle_ram_status`) and never routes through `Orchestrator`, shared `StopFlag`, or SQLite `history`. Clicking `Stop` never cancels or breaks status reads; status errors are never shown in the window and are logged to file only at most once per 60 seconds.
5. **Safe Quit, Close-to-Tray & Ctrl+C Cleanup:** Closing the window (`WM_DELETE_WINDOW`) only hides it to the tray; Quit cancels any pending confirmation without executing anything, requests stop via the existing `StopFlag`, waits up to 5 seconds for the worker thread, flushes logs, stops and removes the tray icon, releases `data/loca.lock`, and exits cleanly with code `0`. `Ctrl+C` (`KeyboardInterrupt`) in console, window/tray, or startup prints one plain `"LOCA stopped."`, cancels pending confirmation, signals `StopFlag`, flushes logs, removes the tray icon, releases `data/loca.lock`, and exits `0` with no traceback.
6. **Strict Library Confinement:** `pystray` and `PIL` (`Pillow`) are imported exclusively in `loca/ui/tray.py`; `tkinter` exclusively in `loca/ui/window.py`; `msvcrt` exclusively in `loca/utils/single_instance.py`; `psutil` remains confined to `system_agent.py` and `network_backend.py`; `ctypes` is confined strictly to `power_backend.py` and `gui_backend.py`; `uiautomation` is confined strictly to `gui_backend.py`.

## 16. Evaluation Harness Safety Controls (Prompt 10C)
1. **Strict Dry-Run (Zero Execution):** `scripts/eval_brain.py` constructs no executor (`Orchestrator` is never imported or called) and stops strictly after `RuleParser` / `Brain.handle` produces a proposal. No tool, PowerShell script, confirmation, learning entry, or second-round answer step runs.
2. **Data & Secret Isolation:** Runs against empty temporary `brain_examples.jsonl`, `lane_skills.jsonl`, and `lane_log.jsonl` copies in `tempfile`, leaving `data/loca.db` and learned JSONL files byte-identical. Uses real `QuotaGuard` (`--limit 15` default, resumable) and halts cleanly on quota limits without retries. Sensitive tool arguments are masked (`***`) and paths redacted; `.env` is never read or printed. `urllib` stays confined strictly to `loca/core/llm_client.py`.

## 17. Screen Reading (UI Automation) Safety Controls (Prompt 13A, Repaired in 13R)
1. **Strictly Read-Only Scope (No Input, No Screenshots):** `use_screen` (`Level.CONTROLLED`, agent `screen`) inspects ONLY visible window metadata and UI control text/states through `loca/agents/gui_backend.py` (`uiautomation==2.0.29` and read-only Win32 `ctypes` queries strictly confined here). Clicking, typing, key presses, mouse movement, UI pattern invocation (other than read-only toggle/selection state queries), and screenshots are unimplemented (clicking and typing are planned as Prompt 13B and not implemented).
2. **Default OFF & Session Notice:** `[brain].screen_control_enabled` defaults to `false`; when off, `use_screen` returns `"Screen reading is off. Turn it on in settings."` without reading anything or contacting Groq. When enabled, the first call per session prints `"Screen reading sends window titles and control names to Groq. LOCA does not send screenshots, passwords or typed text."` once.
3. **Title-Allowed Privacy & Core Blocked Apps:** `list_windows` returns at most `20` visible non-blocked windows with process name and window class, exposing titles ONLY for `[brain].screen_title_apps` (default: `Settings`, `File Explorer`, `Notepad`, `Calculator`). All other visible windows report `"(title hidden)"` internally and `"(hidden)"` in observations, `details`, `--screen-smoke`, and `--screen-dump`; hidden windows cannot be probed or matched by secret title. Browsers, mail clients, and chat apps are permanently forbidden in `screen_title_apps` (`ConfigError` in `config.py` + backend refusal). `[brain].screen_blocked_apps` defaults to `CORE_SCREEN_BLOCKED_APPS` (`Code.exe`, `Antigravity.exe`, `WindowsTerminal.exe`, `cmd.exe`, `powershell.exe`, `pwsh.exe`, `conhost.exe`, `regedit.exe`, `mmc.exe`, `SecurityHealthSystray.exe`/`SecHealthUI.exe`/`Windows Security`, and common password managers) and cannot be shortened below the core list without a plain warning.
4. **Hard Redactions, Control Formatting & Relevance Caps (Prompt 13R):** `read_window` skips password fields (`IsPassword`), never calls value/text read APIs for edit boxes or documents, refuses elevated/access-denied windows plainly (`"Cannot read this window (secure or elevated window)."`), detects toggles by Toggle capability regardless of `ControlType`, drops static noise unless goal-matched, truncates control names at `60` chars, formats controls as `id=N [Type] Name (state=ON/OFF/UNKNOWN) [(disabled)]` without EVER using `"enabled"` for clickability, ranks toggles/switches/checkboxes first, normalizes spacing/punctuation (`nightlight`/`night-light`/`night light`), guarantees up to `10` goal-matched controls even beyond normal caps (`60` controls / `2,000` chars for everything else), and marks partial lists with omitted counts.
5. **Untrusted Data Framing, Deterministic State Validation & Privacy Logging (Prompt 13R):** Screen observations stay inside `<untrusted_screen_data>` tags with explicit ignore-instructions rules; the goal line passed to the inner loop neutralizes `enabled`/`disabled`/`on`/`off` claims and instructs that states come strictly from `state=ON/OFF/UNKNOWN`, never clickability. The text-only inner loop (`tools=None`, `<= 6` steps via `QuotaGuard`, `StopFlag`-aware) accepts ONLY `list_windows`, `read_window`, `report_control(id)`, or `answer(text)`: `report_control(id)` lets LOCA render the observed state directly (`"Night light: OFF (toggle in Settings)"`), while any free-text `answer(text)` making an unbacked `on`/`off`/`enabled`/`disabled`/`running` claim is deterministically replaced with `"I could not read that state from the screen."` (or the observed control's state if an applicable control WAS read) plus visible controls marked partial. Prints one short line per step with zero hidden titles, populates `details` (`<= 4,000` chars) with steps and exact compact observations (`(hidden)` for disallowed windows), adds offline `--screen-dump GOAL [--save]`, never records `use_screen` for learned replay, and logs only counts and outcome.

> [!NOTE]
> Tool safety levels are immutable upon registration (`ToolSpec` is a frozen dataclass). LOCA never self-elevates privileges (`needs_admin` is ignored in v1), and runtime elevation overrides do not exist.

## Prompt 16A: GUI Action Foundation Controls & Limits
- **Default OFF & Separate Consent:** `[brain].gui_actions_enabled` defaults to `false`; actions also require versioned `gui_actions` consent in `data/consent.json` (revocable anytime with `revoke gui consent`).
- **Known Limits:** Elevated/UAC/secure-desktop windows cannot be inspected or operated; apps with missing or partial UIA trees may be unreadable or fail pattern execution; real mouse/keyboard input takes over the user's pointer and focus when no UIA pattern applies or `gui_input_mode = "mouse"` (press `Esc` to stop).
- **Privacy Guarantee:** `data/gui_log.jsonl` logs timestamps, normalized control metadata, gate decisions, and `text_length` only — typed text is never written to the audit log.

## Prompt 16T: Foreground Guard, Literal Typing & Honest Verification
- **Foreground Guard:** Keystrokes and mouse input go to the OS focused window. Before every real input (mouse, keyboard, `SendKeys`, wheel scroll), LOCA restores the target if minimized, requests foreground focus (up to 2 s), refuses if `GetForegroundWindow()` does not match the target handle, refuses independently if the real foreground process is on the blocked-app list, and verifies `WindowFromPoint` ownership before mouse clicks.
- **Literal Typing & Honest Verification:** `type_text` prefers `ValuePattern.SetValue` in `auto` mode (non-password) and escapes special `SendKeys` syntax characters (`{ } ^ % + ~ ( )`) otherwise. `ctrl+a` is reported as `UNVERIFIED` (never `PASS`) when `TextPattern` is unavailable; `type_text` fails if read-back value does not match.

## Prompt 16U: Real Key Events, Literal Unicode Text, Diagnostics
- **Real Key Events & Literal Text:** Named keys/combos use `uiautomation.PressKey`/`ReleaseKey` with virtual-key codes (modifiers pressed first, released in reverse order inside `finally`, never string shorthand). `type_text` uses `ValuePattern.SetValue` (non-read-only, non-password) in `auto` mode or Win32 `SendInput` `KEYEVENTF_UNICODE` UTF-16 code units with zero command interpretation.
- **Rectangle Scope & Diagnostics:** Bounding rectangles are required only for real mouse actions (with `GetClickablePoint` fallback and exception text recorded in diagnostics). `--gui-dump-control` is strictly read-only, refuses blocked apps, and prints control metadata, pattern names, and `val_len` only (never text values).

## Prompt 16W: Append-Only Typing, Latched Esc Stop & Foreground Audit
- **Append-Only Typing & No Vacuous PASS:** `SetValue` is allowed only when the target control is confirmed empty (`len == 0`); non-empty or unreadable controls always use the append-at-caret keys path. Replace requests are refused (`replace is not supported`). `PASS` requires exact read-back equal to `before + typed` with `before != after`.
- **Latched Esc Stop & Foreground Audit:** Once Esc or `StopFlag` is seen inside a request (`begin_request()` / `end_request()`), every remaining action is `SKIPPED (stopped by user)` with zero input until the next `begin_request()`. Every action audit log line records `foreground_process` (never typed text).

## Prompt 16X: Stable Window Identity, Verified Foreground Acquisition & Toggle Demo
- **Stable Window Identity:** Targets carry native `HWND` and `PID` (never window titles). Before every action, LOCA verifies `IsWindow(hwnd)` and PID match; recycled or closed windows fail with `"target window is gone or changed"`. Controls are re-resolved inside `ControlFromHandle(hwnd)` by `(ControlType, ClassName, Name, AutomationId, sibling_index)`.
- **Foreground Acquisition & Instrumentation:** `bring_to_foreground(hwnd)` tries `SetForegroundWindow` then `AttachThreadInput` (detached in `finally`), verifies `GetForegroundWindow() == hwnd`, and keeps the independent blocked-app check on the real foreground window. Every audit line and demo step records `target_hwnd`, `target_pid`, `foreground_hwnd`, and `foreground_process`.
- **Fail-Fast Demo & Toggle Revert:** `--gui-demo` refuses existing Notepad windows, aborts on 2+, and marks remaining steps `SKIPPED` after any `FAIL`. `--gui-demo-toggle [NAME]` refuses unknown state and always reverts the toggle in `finally`.

## Prompt 16Y: Top-Level Window Identity (Fail Closed) & Toggle Selection Safety
- **Fail-Closed Top-Level Identity:** Window identity is resolved by walking up `GetParentControl()` to the first ancestor with non-zero `NativeWindowHandle` (fallback to the top-level window control). If `HWND <= 0` or `PID <= 0`, the observation is marked `identity_unknown` and every action is refused with `"target identity unknown"` and zero input.
- **Toggle Pattern & State Selection:** `--gui-demo-toggle [NAME] [--page SLUG]` defaults to `display` (validated with `validate_settings_slug`). Only an exact-name control with a Toggle pattern and readable `ON`/`OFF` state is selected; zero or multiple matches fail closed with a `CANDIDATES` diagnostic block (names/patterns/state only, no text values). Navigation cards sharing the same name are never clicked.

## Prompt 16Z: Complete Pattern Probing, Single State Reader & Keys-Path Focus Check
- **Complete Probing & No Text Leakage:** `supported_patterns()` probes every integer `*Pattern` id exposed by `uiautomation.PatternId` (32 total) with zero cross-snapshot caching. `read_control_state()` returns pattern names, numeric values, and flags only (never text content; `value_length` only).
- **Honest Verification & Focus Guard:** `ctrl+a` returns `verified` only when `TextPattern` selection equals a non-empty document text (empty or missing pattern is `unverified`). The keys path polls `HasKeyboardFocus` up to 1 s and refuses with `"control did not take focus"` and zero key events when unfocused. `--gui-dump-control` supports `--match` and `--limit` (default 60, max 150) under the same screen consent.

## Prompt 17A: Single Enumerator, Value-Append Limits & Visual Confirmation
- **Value-Append Limits:** `type_text` prefers dual-read verified `ValuePattern.SetValue(existing + typed)` only when `TextPattern` and `ValuePattern` lengths match and `len(existing) <= 20,000` chars. Value-append resets the caret and undo history and is intended for plain text controls; allowed apps still `LOG` and other apps still `ASK` with a text preview. Replace semantics remain refused.
- **VK Mapping Safety:** `gui_text_input_method = "vk"` uses `VkKeyScanW` with Shift/Ctrl/Alt state and refuses any unmappable character (no silent substitution).
- **Visual Confirmation:** Developer demos (`--gui-demo`, `--gui-demo-toggle`) prompt `"Do you see <expected> on screen? (yes/no)> "` (30 s, exact `"yes"`) and exit non-zero whenever human confirmation disagrees with the demo verdict.

## Prompt 18A: Model-Driven GUI Task Loop Safety Boundaries
- **What the Model Can Propose:** Strictly one JSON action (`open_settings_page`, `observe`, `toggle`, `click`, `finish`, `give_up`) referencing control IDs from the latest snapshot only. Unknown fields (including `"confirmed": true`) are ignored; multiple actions and invalid JSON are rejected.
- **What the Model Cannot Do:** The model cannot bypass `GuiActionExecutor`, the gate (`REFUSE -> ASK -> ALLOW -> LOG`), consents, foreground guard, or Esc stop; cannot answer `ASK` confirmation prompts; cannot see hidden window titles, blocked apps, or Edit/Document/Password text values; and cannot declare an action verified (verification is always computed from fresh UI reads).
- **Dry Run Default & Privacy Log:** `--agent-demo "<goal>"` runs in dry-run mode unless `--act` is supplied (which requires both screen and `gui_actions` consents). `data/agent_log.jsonl` records goal length, action kinds, control names, verification booleans, call/token counts, and stop reason only — never goal text, typed text, or screen text values.
