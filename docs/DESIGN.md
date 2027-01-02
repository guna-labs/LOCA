# LOCA System Design

## 1. Architectural Philosophy
LOCA operates on a strict hub-and-spoke model where every capability is mediated by an orchestrator, audited against an immutable registry of specifications, gated by a fail-closed safety layer, executed inside cooperative worker threads, and recorded in persistent SQLite history. Real operations are executed exclusively through native Windows APIs, pywin32, WMI/CIM, PowerShell CLI invocations, or standard library system bindings.

## 2. Core Data Models (`loca/core/models.py`)
All internal communication across the orchestrator, UI, agents, safety, and persistence relies on immutable frozen dataclasses and enums.

### Level
Enumeration defining the four strict safety classification tiers:
- `SAFE`: Read-only queries and completely harmless actions. Runs immediately.
- `CONTROLLED`: Reversible, low-impact state changes. By default allowed without confirmation; asks only when confirm_controlled=True.
- `CRITICAL`: Irreversible, destructive, or system-impacting actions. Always requires confirmation.
- `BLOCKED`: Forbidden from execution by policy. Denied immediately.

### Decision & GateDecision
- `Decision` enum: `ALLOW = "allow"`, `CONFIRM = "confirm"`, `DENY = "deny"`.
- `GateDecision` dataclass: holds `decision: Decision` and `reason: str`. Provides helper properties `is_allowed`, `needs_confirm`, and `is_denied`.

### ParamSpec
Describes a single validated parameter expected by a tool:
- `name` (str): Valid Python identifier.
- `type` (str): One of `"str"`, `"int"`, `"float"`, `"bool"`, `"choice"`, `"path"`.
- `description` (str): Parameter documentation.
- `required` (bool, default `True`): Whether parameter must be supplied.
- `default` (Any, default `None`): Fallback value when optional.
- `minimum` / `maximum` (int/float, optional): Range bounds.
- `choices` (tuple of str, optional): Allowed options when type is `"choice"`.
- `sensitive` (bool, default `False`): If true, value is masked (`***`) in logs, console summaries, and history.

### ToolSpec
Comprehensive specification contract for a callable capability:
- `name` (str): Valid lower-case alphanumeric identifier (starts with letter).
- `description` (str): One-line summary for discovery and LLM tool declarations.
- `params` (tuple of `ParamSpec`): Parameter specifications.
- `level` (`Level`): Safety classification tier.
- `handler` (Callable): Concrete function implementing the action.
- `agent` (str): Owning agent identifier.
- `needs_admin` (bool, default `False`): Whether execution requires administrative privileges.

### Result
Standardized operational output returned after execution:
- `ok` (bool): Success or failure status.
- `message` (str): Human-readable summary for console/speech output.
- `data` (dict, default empty): Raw data payload returned by the handler.
- `verified` (bool, default `False`): Confirmed new state programmatically.
- `needs_device_check` (bool, default `False`): Physical sensory verification required on device.
- `awaiting_confirmation` (bool, default `False`): Action suspended awaiting user confirmation.
- `tool` (str or None): Name of the executed tool, populated by orchestrator.
- `duration_ms` (int or None): Execution time in milliseconds, populated by orchestrator.

### ToolCall
Structured tool invocation instruction:
- `tool` (str): Target tool name.
- `args` (dict): Argument key-value mapping.
- `source` (str, default `"direct"`): Invocation origin (`"direct"`, `"parser"`, `"brain"`).

### Agent
Minimal interface ensuring decoupled domain logic:
- `name` (str): Agent identifier.
- `description` (str): One-line agent description.
- `tools()` -> Sequence[ToolSpec]: Returns the specifications owned by the agent.

## 3. Command Pipeline & Orchestration
1. **Input:** Console UI or tray window feeds raw text string.
2. **Pending Confirmation Check:** If an action confirmation is pending, user text is routed directly to `ConfirmationManager.resolve()`.
3. **Direct Run Syntax:** Console supports `run <tool> name=value ...` (parsed via `shlex` in non-POSIX mode), serving as a permanent debug and direct invocation path. Tool names are normalized to lowercase. Values may be unquoted or quoted (`"..."` or `'...'`), safely preserving Windows paths with backslashes and punctuation (`.`, `-`, `:`, `\`). Empty values (`name=`), duplicate argument keys, and tokens missing `=` are rejected with clear error messages. Unterminated quotes produce clean parse errors without tracebacks.
4. **Rule-Based Parse:** Offline `RuleParser` tests exact compiled regex templates against cleaned user text. Also supports compound commands (2-3 parts, all-or-nothing). Produces `ToolCall` objects with `source="parser"`.
5. **Fallback:** If rule parser finds no match (and connectivity is confirmed with an API key), AI brain (Groq; (later: other providers)) function calling is invoked in Prompt 9A. If offline or brain disabled, `handle_text` returns `"I did not understand that. Type 'help' to see commands."` accompanied by an optional suggestion hint if available.
6. **Validate:** Orchestrator validates tool name in registry and strictly coerces and range-checks arguments via `Registry.validate_args`. Unrecognized or invalid calls fail closed. (e.g. `wait 99 seconds` is parsed as `seconds="99"` but rejected during validation because maximum is 30).
7. **Permission Gate:**
   - Evaluated by `PermissionPolicy` (`loca/safety/permissions.py`).
   - `SAFE` -> `Decision.ALLOW`.
   - `CONTROLLED` -> `Decision.ALLOW` by default (or `Decision.CONFIRM` when policy is created with `confirm_controlled=True`).
   - `CRITICAL` -> `Decision.CONFIRM`.
   - `BLOCKED` -> `Decision.DENY` (explanation: blocked by policy).
   - Unknown level / invalid spec -> `Decision.DENY` (fail closed).
   - Tool levels are strictly immutable at registration (`ToolSpec` is frozen). Runtime elevation overrides do not exist, and LOCA never self-elevates (`needs_admin` is ignored).
8. **Interactive Confirmation Flow:**
   - Managed by `ConfirmationManager` (`loca/safety/confirmation.py`).
   - Holds at most one pending action (single-slot replacement with warning log).
   - Confirmation message format: `Confirm: <tool> (<level>)<arguments if any>. Type yes to run it. Anything else cancels. Expires in <N> seconds.` with sensitive arguments masked as `***`.
   - Input resolution: The next input line of any kind (except `exit` and `quit`) resolves the confirmation. A trimmed, case-insensitive `"yes"` confirms; anything else cancels, prints `Cancelled. Nothing was run.`, and nothing else runs (the typed text is never executed as a command, call count is zero, and no history entry is created for the cancelled text).
   - Enforces a 30-second TTL; expired actions cannot be confirmed.
9. **Worker Thread Execution & Cooperative Stop:**
   - Handlers execute inside isolated daemon worker threads (`Worker-<tool>`) via `_run_in_worker_thread`.
   - Cancellation is managed cooperatively via a single shared `StopFlag` (`loca/safety/stop.py`) instantiated in `build_app()` (`loca/__main__.py`) and shared by the orchestrator and all agents.
   - Worker execution outcome is tracked via an explicit state machine (`WorkerState`: `RUNNING`, `FINISHED`, `CANCELLED`, `RAISED`) and a completion event (`worker_done`). Polling waits on `worker_done` rather than relying solely on `Thread.is_alive()` (preventing race conditions where Python standard library `_wait_for_tstate_lock` prematurely marks a thread as stopped when `t.join()` is interrupted by `KeyboardInterrupt`).
   - The orchestrator polls worker execution every `poll_seconds` (0.1s) and grants a 5-second grace period (`stop_grace_seconds`) upon stop.
   - Any `KeyboardInterrupt` arriving during tool execution triggers cooperative cancellation (`self.stop.set()`), waits for thread exit within grace period, cleanly logs at `INFO`, returns `Result(ok=False, message="Stopped by user.")` with zero `[ERROR]` lines and no tracebacks, and never leaks to the caller.
   - If grace period expires, orchestrator returns `Stop requested, but <tool> did not stop in time. It may still be running.`, busies out subsequent calls until the worker thread exits, and discards any late results from the thread without logging errors.
   - After cooperative stop finishes, `StopFlag` is reset and the very next command executes normally.
   - Long-running tools invoke `stop_flag.check()`, raising `Cancelled` to abort immediately.
10. **Sequential Execution & Halting:** `run_calls` runs batches of tool calls sequentially, halting immediately after the first failure (`ok=False`), pending confirmation, or cancellation, reporting the count of skipped calls.
11. **History Storage (`loca/storage/db.py`):**
    - SQLite database `data/loca.db` with table `history` (`PRAGMA user_version = 1`, WAL mode, 5000ms busy timeout).
    - Columns: `id`, `timestamp` (ISO 8601 UTC), `tool`, `level`, `args` (JSON string, masked, truncated >2000 chars), `confirmed` (INTEGER null, 1, 0), `ok` (INTEGER 1 or 0), `status` ("success", "failed", "denied", "cancelled"), `duration_ms`, `decision` ("allow", "confirm", "deny"), `reason`, `error` (truncated >500 chars), `message` (truncated >500 chars), `source` ("direct", "parser"), `raw_text` (original typed command line).
    - Parameterized SQL (`?` placeholders only) prevents SQL injection. Database errors never crash the caller.
    - Interactive console `history` command converts stored UTC timestamp to local time (`YYYY-MM-DD HH:MM:SS` via `datetime.astimezone()`) and displays columns: `Time`, `Tool`, `Level`, `Asked` (`-`, `yes`, `no`), `Result` (`ok`, `failed`), and `Message` (truncated to 50 chars). No duration column is shown. Multi-line messages (such as `about` or `why_slow`) have their whitespace and newlines collapsed to spaces before slicing, ensuring every entry stays on a single terminal row without breaking table column alignment.
12. **Console Logging & Test Isolation:** The interactive console silences `INFO` logging on the terminal (raising the console stream handler to `WARNING` via `silence_console_info`) while `logs/loca.log` receives all `INFO` lines. Pytest test suites never write to production `logs/loca.log` and never create `data/loca.db`; autouse fixtures in `tests/conftest.py` isolate logging and redirect test databases to temporary paths or memory.

## 4. Offline Rule Parser (`loca/core/parser.py`)

### 4.1 Phrase Template Language & Validation Rules
Phrases are template strings registered per `ToolSpec` (`ToolSpec.phrases: tuple[str, ...] = ()`).
Enforced at `ToolSpec` instantiation:
- **Allowed Characters:** Lowercase letters (`a-z`), digits (`0-9`), single spaces, and `{placeholders}` only. No punctuation outside placeholders.
- **Single Spaces:** No multiple consecutive spaces (`"  "`), leading, or trailing whitespace.
- **Placeholders:** Must be `{name}` where `name` is a declared parameter in `params`.
- **Placeholder Uniqueness:** Each placeholder may appear at most once per phrase template.
- **Required Parameters:** Every required parameter without a default must appear in every phrase of the tool.
- **Type Restrictions:** Placeholders of type `bool` are rejected ("not supported in phrases yet"). At most ONE placeholder of type `str` is permitted per phrase.
- **Length:** Phrase length must be between 1 and 100 characters.
- **Tool Uniqueness:** The same phrase may not appear twice within the same tool.
- **Console Built-in Protection:** A phrase cannot begin with a word that is a console command (`exit`, `quit`, `help`, `tools`, `run`, `history`, `stop`).
- **Cross-Tool Uniqueness:** `Registry.register_agent` rejects registering any phrase that is identical (after lowercasing and space collapsing) to an existing phrase of another tool.

### 4.2 Cleaning & Pre-Processing
Before matching, input text undergoes deterministic cleaning:
1. **Length & Controls:** Reject (`None`) text that is empty, > 300 characters, or contains control characters (ASCII < 32, DEL 127, or Unicode category `Cc`).
2. **Whitespace:** Leading and trailing whitespace is stripped, and multiple spaces are collapsed into single spaces.
3. **Percent Normalization:** Trailing or inline percent symbols directly attached or following numbers (`\d+\s*%`) are converted to ` percent` (e.g., `50%` -> `50 percent`) so template placeholders match natural percent utterances.
4. **Trailing Punctuation:** Exactly ONE trailing run of `.`, `?`, or `!` is stripped (e.g., `ping?` -> `ping`, `wait 1 second...` -> `wait 1 second`).
5. **Fillers:**
   - Trailing filler `"please"` (with optional commas/spaces, e.g., `, please`) is removed.
   - Leading fillers (`"loca"`, `"please"`, `"can you"`, `"could you"`, `"would you"`, `"will you"`, `"kindly"`, with optional commas) are removed in a loop.
6. **Casing Preservation:** Matching is case-insensitive, but argument values retain their original case and internal punctuation (e.g., file paths, proper nouns).

### 4.3 Template Compilation & Matching
Each template compiles into a full-match case-insensitive regular expression:
- Literal words are escaped and separated by `\s+`.
- `int` placeholders match `(?P<name>\d+)`.
- `float` placeholders match `(?P<name>\d+(?:\.\d+)?)`.
- `choice` placeholders match choices joined by `|` sorted longest-first.
- `str` placeholders match quoted strings (`"[^"]+"` or `'[^']+'`) or unquoted text (`.+?`). Outer quotes on string values are stripped after matching.
- Placeholder values are passed as strings in `ToolCall.args`. Bounds checking and type conversions remain the strict responsibility of `Registry.validate_args`.

### 4.4 Specificity & Ambiguity Rules
- When multiple templates match an input, the parser selects the template with the highest specificity score (count of literal non-placeholder, non-space characters).
- If the highest score is shared by templates belonging to DIFFERENT tools, the command is ambiguous: the parser returns `None` and logs a `WARNING` naming the conflicting tools.
- Multiple templates of the same tool sharing the highest score are never ambiguous.

### 4.5 Compound Commands
- Single-command matching is attempted first.
- Only if single matching fails, text is split outside single or double quotes on separators: `;`, `,`, ` and then `, ` then `, and ` and `.
- Compound commands support 2 or 3 parts (more than 3 parts returns `None`).
- Each part is individually cleaned and must match exactly one tool call.
- All-or-nothing: if any part fails to parse, `None` is returned and nothing is executed.
- **CRITICAL / BLOCKED Compound Refusal (Prompt 5F):** If any call in a compound command resolves to a tool whose level is `CRITICAL` or `BLOCKED`, the orchestrator refuses the entire compound sequence before running any tool. No earlier part is executed, no pending confirmation is created, one refused entry is recorded in history, and the user is instructed: `"A command that needs confirmation must be sent on its own. Say each command separately."`. Compounds consisting exclusively of `SAFE` and `CONTROLLED` tools execute normally.

### 4.6 Suggestions ("Did You Mean")
- `RuleParser.suggest(text)` uses `rapidfuzz` (`process.extractOne` with `fuzz.WRatio` and a cutoff of 75) over displayable phrases (where `{param}` is displayed as `<param>`).
- Returns formatted hint `Did you mean: "<phrase>"? (replace <param> with a real value)` (or without the parenthetical note if no placeholders exist).
- Suggestions are purely diagnostic text; they never create `ToolCall` objects and never execute any handlers.

### 4.7 Diagnostic Self-Check
- `RuleParser.self_check()` programmatically fills all placeholders for every registered phrase with sample values (within valid bounds) and asserts that the parser returns the expected tool and arguments.
- Returns an empty list `[]` when all phrases pass. Used in test suites, never at startup.

## 5. Agents Architecture

### 5.1 CoreAgent (`loca/core/builtin_agent.py`)
Built-in diagnostic and health tools: `help`, `ping`, `about`, `wait` (0.1s cooperative stop loop), `critical_demo` (interactive confirmation demo).

### 5.2 SystemAgent (`loca/agents/system_agent.py`)
Implemented in Prompt 5A to provide safe, strictly read-only hardware monitoring and performance diagnostics using `psutil==7.2.2`:
- **Strict Scope & Safety:** Level `SAFE`, `needs_admin=False`. Strictly read-only; no process management actions (no killing, suspending, resuming, or nice/priority changes), no shell/subprocess commands, no registry manipulation, no reading private process details (command lines, environment variables, usernames, or paths).
- **Stop-Responsive Sampling:** The helper `_sample_window` waits for sampling intervals in 0.1-second increments, querying `StopFlag.check()` at each tick so stop commands and `Ctrl+C` interrupt operations within 100ms.
- **Process Sampling & Grouping:** `_get_process_groups` primes CPU counters, samples over a 1.0s window, groups processes by lowercase name (`chrome.exe (12 processes)`), aggregates working set memory (`rss`), and divides per-process CPU by logical core count so it aligns directly with Windows Task Manager percentages. The Windows System Idle Process (`pid 0`) and LOCA's own process (`os.getpid()`) and parent process (`os.getppid()`) are always excluded, appending footnote `(LOCA's own process is not counted.)`. System processes inaccessible due to standard user security (`AccessDenied`, `NoSuchProcess`, `ZombieProcess`) are skipped silently without aborting and reported as an unreadable count note.
  > [!NOTE]
  > **Task Manager Memory Footnote:** Task Manager's Memory column can differ slightly from the working set RSS reported by `psutil` because Windows Task Manager can display private working sets, commit charge, or shared pages depending on user-configured view settings.
- **Tools & Thresholds:**
  - `cpu_status`: 0.5s window reporting overall CPU utilization and core count.
  - `ram_status`: Reports used, available, and total memory in GB and percentage.
  - `disk_status`: Target drive sanitized via regex `^([a-zA-Z])(?::\\?|:)?$` (defaulting to `SystemDrive`). Only constructed drive roots `"<LETTER>:\\"` reach psutil; user text never passes through raw. Flags low disk space when free space $< 10.0$ GB or $< 10.0\%$.
  - `battery_status`: Reports battery percentage, plugged-in status, and formatted runtime (or desktop status if no battery hardware is detected). Unknown or unlimited times (-1, -2) are never shown as numbers.
  - `top_processes`: Returns top $N$ grouped processes (1-10, default 5) sorted by memory or CPU, prefixed with explicit header `Top N by memory:` or `Top N by CPU:`.
  - `why_slow`: Diagnostic rules comparing live metrics against clear threshold constants:
    - CPU busy: $\ge 85.0\%$
    - RAM used: $\ge 85.0\%$
    - Disk low: $< 10.0\%$ free OR $< 10.0$ GB free on system drive
    - Battery low: $\le 20\%$ AND discharging (power-throttling risk)
    - Displays `Likely causes:` with fired rules (or `No single obvious cause.`), current metrics, top 3 memory and CPU consumers, and an explicit disclaimer that this is a quick check from fixed rules, not a diagnosis.

### 5.3 Audio & Display Backends (`loca/agents/audio_backend.py`, `loca/agents/display_backend.py`)
Introduced in Prompt 5B to provide hardware-backed audio volume and display brightness control:
- **COM Confinement:** COM threading initialized via per-call context manager `com_scope()` calling `comtypes.CoInitialize()` and `comtypes.CoUninitialize()` in a `try...finally` block. Guarantees COM calls executing on orchestrator worker threads (`Worker-<tool>`) operate cleanly without COM apartment mismatch or threading crashes.
- **COM Lifecycle and Destruction Order (Repaired in Prompt 5D, 5E):** Windows COM requires that all interface pointers and COM wrapper objects created within an apartment are completely released before `CoUninitialize()` is called on that thread. If an interface pointer or COM proxy (such as WMI query wrappers or pywin32 `PyIUnknown` objects) is released after `CoUninitialize()`, `pythoncom` emits `Win32 exception occurred releasing IUnknown at 0x...` warnings to stderr.
  - In `DisplayBackend`, operations use `sbc.windows.WMI` directly (avoiding global descriptor caching and EDID parsing in worker threads). Worker threads initialize their COM apartment with `pythoncom.CoInitialize()`. In a `finally:` block, local COM references are explicitly dropped (`del`) and `gc.collect()` is run while the apartment is still valid before calling `pythoncom.CoUninitialize()`. Main-thread calls preserve the process-level COM apartment and clear `wmi.obj` during initialization to avoid dangling references at process shutdown.
  - **Deliberate Confinement Exception for pythoncom (Prompt 5E):** `pythoncom` is imported as a guarded, deliberate exception strictly within `loca/agents/display_backend.py` to manage worker-thread COM lifecycle around WMI queries. It is permitted nowhere else in LOCA. `pywintypes` and direct `wmi` imports remain completely banned across the codebase. The import is guarded (`try...except ImportError: pythoncom = None`) so a missing library never prevents LOCA from starting.
  - In `AudioBackend`, `comtypes` references are scoped per-call within `com_scope()`, dropping references on exit.
- **AudioBackend:** Wraps `pycaw` (`AudioUtilities.GetSpeakers()` and `IAudioEndpointVolume`).
  - Methods: `get_volume()`, `set_volume()`, `get_mute()`, `set_mute()`, `get_device_name()`.
  - Volume converted from floating endpoint scalar ($[0.0, 1.0]$) to integer percentage ($[0, 100]$) using `round()`.
  - Catches COM and pycaw exceptions and wraps them into `BackendError`.
- **DisplayBackend:** Uses `screen_brightness_control` exclusively with `method="wmi"` wrapped inside `com_scope()`.
  - Methods: `get_brightness()`, `set_brightness()`.
  - Clamps target brightness to range $[5, 100]$ (never allowing $< 5$ to prevent an unreadable black display).
  - Catches exceptions and wraps them into `BackendError`.
- **SystemAgent Controlled Actions (Prompt 5B):**
  - Added 10 new tools:
    - Safe queries: `audio_status`, `brightness_get`.
    - Controlled actions: `volume_set`, `volume_up`, `volume_down`, `volume_mute`, `volume_unmute`, `brightness_set`, `brightness_up`, `brightness_down`.
  - Every change reads back hardware state immediately to verify change succeeded. Mismatch reports failure.
  - Controlled changes execute without interactive confirmation prompt by default policy, are recorded in history, and return `Result(ok=True, message="...", needs_device_check=True)`.
  - Up/Down operations clamp cleanly to bounds ($[0, 100]$ for volume, $[5, 100]$ for brightness) with idempotent message when already at bound.
  - Relative commands without an explicit step default to step 5.
  - `audio_status` includes a diagnostic hint `(Audio is muted. To hear sound, unmute it.)` when muted.

- **Prompt 5C Additions (Safe Process Launcher & Windows Utility Agent) & Prompt 5H UAC Repair:**
  - **Launcher (`loca/agents/launcher.py`):**
    - One of only two modules (`launcher.py` and `action_runner.py`) where `subprocess` is permitted across the entire codebase.
    - Contains a fixed, immutable lookup table of 12 allowed Windows targets (`TARGETS`).
    - Resolves targets into absolute paths rooted in `SystemRoot`.
    - Spawns via `popen_fn` / `subprocess.Popen` with `shell=False`. Never waits (`.wait()` or `.communicate()` forbidden).
    - Disallows user text, config text, or dynamic variables from entering `argv`.
    - Handles `FileNotFoundError`, `PermissionError`, and `OSError` by raising `LaunchError`.
    - **Prompt 5H Elevation & Shell Hand-off Repair:** Windows refuses un-elevated `CreateProcess` of `mmc.exe` (`highestAvailable` manifest) with `[WinError 740] The requested operation requires elevation`. Direct `.msc` execution via `mmc.exe` was replaced with shell delegation: `explorer.exe <SystemRoot>\System32\devmgmt.msc` and `explorer.exe <SystemRoot>\System32\services.msc`. Delegating `.msc` launching to `explorer.exe` causes Windows to present the native UAC consent prompt to the user, who can accept or decline (if declined, nothing opens). LOCA never self-elevates.
    - **WinError 740 Handling:** Both `launch()` and `launch_wait()` intercept Windows elevation error code 740 (`getattr(e, "winerror", None) == 740`) and raise `LaunchError(f"{target.display_name} needs administrator permission and LOCA never elevates. Open it from the Start menu.")`.
  - **System Windows Agent (`loca/agents/system_windows.py`):**
    - Registered as `system_windows` to avoid collision with `SystemAgent` (`system`).
    - Dynamically generates the 12 tools in a loop from `TARGETS` with canonical names `open_<target_id>`.
    - All 12 tools are `Level.CONTROLLED` with `needs_admin=False` and zero parameters.
    - Handlers return `Result(ok=True, message=msg, needs_device_check=True)`. For `device_manager` and `services`, `msg` explicitly informs the user: `"Opening <display_name>. Windows may ask for your permission. (needs verification on your device)."`; for other targets, `"Opening <display_name> (needs verification on your device)."`.
  - **Tools Disabling Switch (`config/settings.toml` & `Orchestrator`):**
    - Configured via `[tools] disabled = []`.
    - Validated at startup and `--check` via `validate_tools_config()`; fails closed on non-list, non-string, or unknown tool names (exits with code 1).
    - Enforced in `Orchestrator.execute()` before the permission gate and before worker thread execution.
    - Recorded in execution history with `decision="refuse"`, `status="refused"`.
    - Compound commands follow an all-or-nothing policy: if any tool in a compound command is disabled, the entire batch is halted without executing any tool.

- **Prompt 6 Additions (Installed Application Discovery & Launch):**
  - **Launcher Extension (`loca/agents/launcher.py`):**
    - `list_start_apps()`: Executes fixed `powershell.exe -NoProfile -NonInteractive -Command Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress` under `SystemRoot`. Enforces `CREATE_NO_WINDOW`, short-interval stop polling, 30s timeout, 2 MB output limit, and UTF-8 decode with replacement.
    - `launch_app(app_id)`: Validates `app_id` and starts `explorer.exe shell:AppsFolder\<AppID>` via `Popen` with `shell=False` without waiting.
    - Strict AppID validation: Length 1 to 260 characters, no control characters, and no forbidden characters (`"`, ``` ` ```, `;`, `&`, `|`, `<`, `>`, `^`, `%`).
  - **Index, Resolution & Protection (`loca/agents/app_index.py`):**
    - Parses JSON array or single object from `Get-StartApps`, skips entries with empty names or invalid AppIDs, and removes duplicates preserving discovery order.
    - Matching rules and strict thresholds:
      - `EXACT_MATCH_SCORE = 100.0`: Exact normalized match with 1 entry -> `Match`.
      - **Normalization (`normalize`):** Lowercases, collapses whitespace, and preserves alphanumeric characters plus `+`, `#`, and `&` (`[^\w\s+#&]`). Distinguishes `Notepad` from `Notepad++`, `C++`, and `C#`.
      - **Duplicate Exact Name Resolution (Prompt 6B):** If multiple entries share the exact normalized name:
        - If any entry is protected, returns the protected entry, failing closed and refusing as a protected tool.
        - If none are protected and they differ only by AppID, entries are sorted stably (preferring package family containing `!` first, then AppID), returning `Match` for the first entry with note `"(N entries are named X; opened the first)"`.
        - `open_protected_app` similarly opens the first stable entry with note `"(N entries are named X; opened the first)"` after confirmation when all exact matches have identical names.
      - `MATCH_MIN_SCORE = 90.0` & `MATCH_LEAD_MARGIN = 8.0`: RapidFuzz `WRatio` score $\ge 90$ leading second-best by $\ge 8$ -> `Match`.
      - `AMBIGUOUS_MIN_SCORE = 80.0`: Two or more candidates scoring $\ge 80$ -> `Ambiguous` (up to 3). Suggested candidates in ambiguity messages are guaranteed to resolve cleanly to a `Match` when typed.
      - `NOT_FOUND_THRESHOLD = 70.0`: Scores between 70 and 90 without match/ambiguity lead -> `NotFound` with up to 3 nearest candidates; scores $< 70$ -> `NotFound` with empty list.
      - Query validation: 1 to 60 characters, restricted to letters, digits, spaces, and `. + - _ # & '`.
      - **Tiered Search Ranking (`search_apps`, Prompt 6B):**
        - Tier 3: Exact normalized match.
        - Tier 2: Word-start or prefix match (`\b<query>`).
        - Tier 1: Substring match (`<query>` in `<name>`).
        - Tier 0: Pure fuzzy match above threshold.
        - Sorted descending by Tier, descending by Score, ascending by Name.
        - Threshold constants: `SEARCH_SHORT_QUERY_LEN = 4`, `SEARCH_SHORT_MIN_SCORE = 80.0`, `SEARCH_STANDARD_MIN_SCORE = 70.0`. Queries with length $\le 4$ require substring match OR `score >= 80.0` (eliminating noise like IntelliJ IDEA and Intel Graphics Command Center scoring 67.5 on short query `"note"`). Queries with length $> 4$ require substring match OR `score >= 70.0`. Results retain `(protected)` tag.
    - Protected tools enforcement:
      - Protected terms configured via `[apps] protected = [...]` in `config/settings.toml`, validated at startup via `validate_apps_config()`.
      - Whole-word matching against normalized query, normalized entry name, and lowercase AppID.
      - `open_app` permanently refuses protected tools with instructions to use `open protected <name>`.
      - `open_protected_app` is `CRITICAL`, requiring interactive user confirmation (`"yes"`). Requires an exact normalized name match (no fuzzy opening). Param `app` has `sensitive=False` to show the target tool in the confirmation prompt.
    - Compound command isolation:
      - Compound commands containing an app-placeholder phrase (`"open {app}"`, `"launch {app}"`, etc.) are not supported. The offline parser is untouched and captures text to the end of the input.
      - If an unquoted query contains the whole word `"and"` or `"then"` and does not match an exact installed application name (e.g., "Tom and Jerry"), `resolve()` refuses with: `"I open one app at a time. Say: open <app>."` and launches nothing.
    - Memory-only index:
      - Built lazily on first query via `AppAgent.get_index()`. A failed build is never cached.
      - `refresh_apps` forces rebuilding the in-memory cache.
  - **Library Confinement:**
    - `rapidfuzz` is permitted exclusively in `loca/core/parser.py`, `loca/agents/app_index.py`, and `loca/core/shortlist.py`. `loca/agents/app_agent.py` uses helpers from `app_index.py` and does not import `rapidfuzz`.

- **Prompt 5F Additions (Power Management Agent & Session Controls):**
  - **Power Backend (`loca/agents/power_backend.py`):**
    - Single module where `ctypes` is imported across the entire codebase.
    - `lock_workstation()`: Calls native `user32.LockWorkStation` to immediately lock the workstation session.
    - `suspend()`: Calls `powrprof.SetSuspendState(False, False, False)` to put system into sleep state (not hibernate).
    - Guarded with `try...except ImportError` so non-Windows or missing C libraries never prevent LOCA from starting.
    - Exposes only `PowerError`, `lock_workstation`, and `suspend`.
  - **Launcher Additions (`loca/agents/launcher.py`):**
    - Four fixed targets added: `power_shutdown` (`shutdown.exe /s /t 30`), `power_restart` (`shutdown.exe /r /t 30`), `power_logoff` (`shutdown.exe /l`), and `power_abort` (`shutdown.exe /a`).
    - `launch_wait(target_id, timeout=10.0)`: Spawns the fixed immutable target with `shell=False` without argument injection, waits for completion within the timeout, kills the process if timeout expires, and returns the exit code integer.
  - **Power Agent (`loca/agents/power_agent.py`):**
    - Registered as `power` providing 6 tools: `lock_screen` (`CONTROLLED`), `sleep` (`CRITICAL`), `restart` (`CRITICAL`), `shutdown` (`CRITICAL`), `sign_out` (`CRITICAL`), `cancel_shutdown` (`CONTROLLED`).
    - Two safety layers for restart and shutdown: (1) mandatory interactive confirmation (`"yes"`), and (2) a 30-second delay window (`POWER_DELAY_SECONDS = 30`) that can be aborted at any point before expiration via `cancel shutdown`.
    - `cancel_shutdown` is `CONTROLLED` specifically so the abort operation runs immediately without asking for confirmation. Handles exit code 0 (`"Shutdown cancelled."`) and exit code 1116 (`"No shutdown is pending."`) as `ok=True`.
    - `sign_out` runs `shutdown.exe /l` after confirmation. Windows does not support delay flag `/t` with `/l`, so logout occurs immediately upon confirmation.
    - No `/f` (force) flag and no delay of 0 are permitted anywhere in the launcher.
    - Handlers catch `PowerError` and `LaunchError` to present clean error messages with zero tracebacks.

- **Prompt 7A Additions (Safe File Search & Inspection Agent):**
  - **Design Principle (General Parameterized Tools):**
    - Capabilities are learned and introduced on the spot by the AI in later prompts; only safety rules are fixed.
    - Rather than building one tool per phrase (e.g. `find_large_files`), a small set of general tools with parameters and clear plain-language descriptions (>= 20 characters) is registered. The future AI brain reads these descriptions to select tools and populate arguments.
    - Path-taking tools (`file_info`, `list_folder`) register zero natural language phrases in 7A; they are invoked via direct syntax (`run file_info path=...`) and will be selected by the LLM brain in Prompt 9.
  - **File Scanner (`loca/agents/file_search.py`):**
    - Pure Python implementation with no LOCA imports except `StopFlag`.
    - Memory-efficient top-N ranking using a min-heap with deterministic tie-breaking `(key1, key2, path, match)`. Keeps only `limit` (default 20, max 100) items in memory.
    - Bounded execution: default 20s time cap (max 60s), 1,000,000 entries cap, cooperative stop-flag polling.
    - Path normalization via `normalize_where`: supports 7 user profile aliases (`home`, `desktop`, `documents`, `downloads`, `pictures`, `videos`, `music`) and absolute fixed-drive paths. Rejects UNC, device, relative, and drive-relative paths.
    - Symlink & Junction Safety: entries carrying `FILE_ATTRIBUTE_REPARSE_POINT` (0x400) or reporting `is_symlink()` are skipped to avoid traversal loops.
    - Directory exclusions: when scanning a drive root or user profile, skips directory names configured in `[files].excluded_dirs` (`Windows`, `Program Files`, `ProgramData`, `AppData`, etc.). AppData rule: AppData is skipped unless the search root is explicitly inside AppData.
    - **Developer & Cache Folders Default Skip (Prompt 7C):** Scans on user profile or drive roots were frequently cut off by the 20s time cap inside huge dependency trees (`anaconda3`, `site-packages`, `node_modules`, `.git`, `venv`), causing inconsistent, non-deterministic top results between runs. Developer and cache folders configured under `[files].dev_folders` in `config/settings.toml` are now skipped by default when scanning drive roots or profile aliases. If the search root is explicitly inside a dev folder, nothing in it is skipped. Can be overridden with `include_dev_folders=yes`. The scan tracks and reports the exact count of skipped developer folders.
    - **Honest Status Text & Incomplete Banner (Prompt 7C):** When a scan hits a time cap, entry cap, or stop flag, a prominent warning is output as both the FIRST line and at the bottom: `"INCOMPLETE RESULT: stopped after N seconds. Scanned X entries; larger files may exist in places not reached. Narrow the search or raise time_limit_seconds."`. Complete scans report `"Complete: scanned X entries in Y s."`.
  - **Launcher Extension (`loca/agents/launcher.py`):**
    - `validate_file_path(path)`: Re-validates that path is an absolute fixed-drive path, exists, and contains no forbidden characters (`"`, `<`, `>`, `|`, `*`, `?`).
    - `reveal(path)`: Spawns `explorer.exe /select,<path>` with `shell=False` without waiting.
    - `open_default(path)`: Spawns `explorer.exe <path>` with `shell=False` without waiting.
  - **File Agent (`loca/agents/file_agent.py`):**
    - Registered as `files` providing 5 tools: `find_files` (`SAFE`), `file_info` (`SAFE`), `list_folder` (`SAFE`), `reveal_result` (`CONTROLLED`), `open_result` (`CONTROLLED`).
    - `find_files` parameters: `time_limit_seconds` (int, 5-60, default 20) and `include_dev_folders` (choice "no" or "yes", default "no").
    - `list_folder` parameter `show`: choice "all" (default), "files", "folders", allowing files to be viewed directly without being masked by folders.
    - `reveal_result` and `open_result` success messages explicitly display the filename: `"Showing 'name.ext' (result N) in its folder..."` and `"Opening 'name.ext' (result N) with its default application..."`.
    - In-memory result cache (`_last_results`): stores paths of the most recent search, updated by subsequent searches, cleared on exit, and never saved to disk or database.
    - Re-validation on execution: `reveal_result` and `open_result` re-verify that target path still exists and is an absolute path on a fixed drive before invoking launcher.
    - Hard-coded deny list: permanently forbids launching executable or script extensions (`exe`, `bat`, `cmd`, `com`, `scr`, `msi`, `ps1`, `vbs`, `js`, `wsf`, `hta`, `lnk`, `reg`, `dll`, `jar`, `py`, `pyw`), overriding any user additions in settings.
    - Settings whitelist: `[files].open_allowed_extensions` controls permissible non-executable extensions.
    - Handlers catch all expected exceptions and return `ok=False` with plain human messages and zero tracebacks.

- **Prompt 7B Additions (Non-Destructive File Operations & Informative Confirmations):**
  - **File Operations (`loca/agents/file_ops.py`):**
    - Pure Python standard library implementation with zero external dependencies.
    - Low-level OS binary descriptor chunk copying: uses `getattr(os, "open")`, `os.read`, `os.write`, and `os.close` in 8 MB chunks without ever invoking `open()` or reading file text into Python memory.
    - Temporary file staging: copies into `<target>.loca-part` checking cooperative `stop_flag` between chunks; on cancellation or failure, cleans up part files and leaves no trace; on success, atomically commits via `os.replace`.
    - Pre-flight disk space safety: queries `shutil.disk_usage` and requires destination free space of at least file size + 500 MB.
    - Destination and Parent Folder Resolution: supports standard aliases (`home`, `desktop`, `documents`, `my documents`, `downloads`, `pictures`, `videos`, `music`), absolute fixed-drive directory paths, and relative paths resolved relative to search or source context.
    - Name validation (`validate_name`): 1-100 characters; forbids control characters and `< > : " / \ | ? *`; forbids trailing dots or spaces; forbids Windows reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1..9`, `LPT1..9`); forbids changing file extensions to executable or script types (`HARDCODED_DENY_EXTENSIONS`).
    - Protected locations (`check_protected_path`): protects Windows directory, Program Files, Program Files (x86), ProgramData, AppData (with exemption for `tempfile.gettempdir()` for test runner isolation), drive roots, user profile root, LOCA project root, `loca-backups` directory, Recycle Bin, and configured `[files].protected_paths`.
    - Post-operation verification: verifies destination file/folder exists and size matches source immediately after every mutation.
    - Raises plain `FileOpError` with clean user-facing messages and zero tracebacks.
  - **Informative Confirmation Descriptions (`ToolSpec.describe`):**
    - `ToolSpec` in `loca/core/models.py` gained an optional `describe` callable validated at instantiation.
    - For `move_result`, returns `Move '<name>' (<size>) from <source> to <destination>.`
    - For `rename_result`, returns `Rename '<old_name>' to '<new_name>' in <folder>.`
    - In `loca/core/orchestrator.py`, if `describe` returns text, the prompt is formatted as: `"Confirm: <tool> (critical): <text> Type yes to run it. Anything else cancels. Expires in 30 seconds."`.
    - If `describe` is missing, returns `None`, or raises an exception, the orchestrator falls back safely to the exact previous argument-based confirmation text.
  - **In-Memory Search Results Signature & Lifecycle (`LastResultEntry`):**
    - `_last_results` in `FileAgent` stores rich `LastResultEntry` dataclasses (`path: Path`, `size: int`, `mtime_ns: int`, `is_dir: bool`).
    - `agent.last_results()` returns `list[str]` preserving full backward compatibility.
    - Stale detection: verifies file exists and matches stored size and `st_mtime_ns` before executing any operation on an index.
    - In-place retention: `copy_result` leaves results unchanged; `move_result` and `rename_result` update the entry in place with the fresh path, size, and modified time.
  - **Directory Listing Feeds Results:**
    - `list_folder` stores its shown directory contents (folders first, then files) into `_last_results` as `LastResultEntry`.
    - Folders in the results list are cleanly refused as sources for copy, move, or rename: `"Only files can be copied, moved or renamed."`.

- **Prompt 7D Additions (Safe File Deletion via LOCA Trash, Restore & Empty):**
  - **LOCA Trash Architecture (`loca/agents/trash.py`):**
    - Pure Python implementation with zero external dependencies (`psutil` is not imported; disk free space queries use `shutil.disk_usage`).
    - **Per-Drive Trash Root:** To guarantee that file deletion into trash is always an instant, atomic `os.replace` within the same filesystem volume (never a cross-drive copy), trash folders are maintained per fixed drive volume:
      - System drive (e.g. `C:`): `<UserProfile>\LOCA-Trash` (e.g. `C:\Users\SSN\LOCA-Trash`).
      - Non-system fixed drives (e.g. `D:`): `<DriveRoot>\LOCA-Trash` (e.g. `D:\LOCA-Trash`).
    - **Windows Recycle Bin Rationale:** LOCA does not use the Windows Recycle Bin. Explicit rationale: I believe Windows can delete files permanently when they are too big for the bin, which I have NOT verified; unverified. Furthermore, programmatic COM/Shell Recycle Bin interfaces are fragile across Windows versions and permission contexts. LOCA's own dedicated trash guarantees atomic soft deletion with zero external dependencies and zero risk of silent permanent deletion.
    - **Two-Phase Atomic Status Protocol:** Prevents orphaned files or inconsistent metadata during moves:
      1. An entry is recorded in `manifest.json` with `status: "moving"`.
      2. The source file is moved atomically into `<TrashRoot>\<trash_name>` via `os.replace`.
      3. The entry is updated in `manifest.json` to `status: "stored"`.
    - **Atomic Manifest Updates:** Every manifest write is executed via `write_manifest_atomic`: data is dumped to `manifest.tmp` and replaced atomically via `os.replace`.
    - **Manifest Schema:** JSON document containing `version: 1` and `items: [...]`:
      - `id` (int): Sequential unique identifier.
      - `original_path` (str): Absolute original file path.
      - `trash_name` (str): Stored file name inside trash folder (`<timestamp>_<id>_<basename>`).
      - `size` (int): File size in bytes.
      - `mtime_ns` (int): Nanosecond modification timestamp.
      - `deleted_at` (str): ISO 8601 UTC timestamp.
      - `status` (str): `"moving"` or `"stored"`.
    - **Crash Reconciliation & Orphan Discovery:** On initialization or access:
      - Any item with `status: "moving"` is reconciled: if the source file still exists on disk, the trash candidate is cleaned up and the entry removed; if the source is gone and the trash candidate exists, it is promoted to `"stored"`.
      - Any untracked physical files discovered inside the trash directory without corresponding manifest entries are treated as protected orphans: they are assigned new manifest entries (`status: "stored"`) so they can be viewed and safely restored or emptied, and are never silently wiped.
    - **Manifest Corruption Protection:** If `manifest.json` cannot be parsed or contains invalid JSON:
      - The corrupt file is renamed to `manifest.corrupt-<timestamp>.json`.
      - A fresh, valid empty manifest is initialized.
      - Any physical files present in the trash folder are reconciled as orphans.
    - **Restoration (`restore_trash_item`):**
      - Restores a trashed item by item ID back to its original location (or an optional `to` directory).
      - Fails closed if a file already exists at the target path (overwrite is strictly forbidden).
      - Verifies file presence and size post-move, then removes the item from the manifest.
    - **Permanent Deletion Strictly Confined (`empty_trash`):**
      - The `empty_trash` tool is `CRITICAL`, requiring explicit user confirmation.
      - Permanent deletion (`os.remove` / `os.unlink`) is strictly confined to `loca/agents/trash.py` (and temporary part-file cleanup / cross-drive moves in `file_ops.py`).
      - Supports deleting a single item (`item=N`) or emptying all trashed items across all drives (`item=None`).
      - Reports the total number of files deleted and total disk space freed.
  - **Path Improvements:**
    - **Alias Plus Subfolder Paths:** `resolve_folder` and `normalize_where` support alias plus subfolder paths (e.g. `documents\scratch`, `downloads/archive`). Subfolder segments are validated against `validate_name`, traversal (`..`) is blocked, and protected paths are enforced.
    - **Total Match Count in `find_files`:** When a search returns results capped at `limit`, `find_files` reports honest status: `"Showing N of M matches."`.
    - **`LOCA-Trash` Protection:** `check_protected_path` forbids any copy, move, rename, or folder creation targeting `LOCA-Trash`. `file_search.scan()` skips `LOCA-Trash` folders by name during scans.

- **Prompt 8 Additions (Read-Only Network Diagnostics & Connectivity Architecture):**
  - **Network Agent Architecture (`loca/agents/network_agent.py` & `loca/agents/network_backend.py`):**
    - Strictly read-only network capabilities providing four SAFE tier tools:
      - `check_internet`: Probes reachability and round-trip latency via direct TCP connects and DNS diagnostics.
      - `network_info`: Enumerates active network adapters with IPv4 addresses and connection state, hiding loopback interfaces, marking virtual adapters, and withholding MAC addresses.
      - `wifi_status`: Reports connected SSID, signal percentage, and radio type via a single dedicated launcher command; gracefully handles permission requirements.
      - `check_site`: Verifies reachability and latency of public websites on ports 443 and 80 with strict SSRF filtering.
    - **Library Confinement:** `socket` is imported exclusively in `loca/agents/network_backend.py`. No other module imports `socket`. `psutil` network queries are strictly confined to `network_backend.py`.
    - **Reusable Connectivity Helper (`is_online`):**
      - Probes fixed public IP:port endpoints (`1.1.1.1:443`, `8.8.8.8:443`, `9.9.9.9:443`) with a 3-second timeout.
      - Implements an in-memory 10-second TTL cache (`_CACHE_TTL_SECONDS = 10.0`), designed as the gateway check for Prompt 9 online brain calls.
    - **Strict SSRF Protection in `check_site`:**
      - Validates host syntax against standard regex (letters, digits, dots, hyphens; 1-253 chars).
      - Rejects `localhost`, `.local`, and `.internal` upfront before DNS resolution.
      - Validates resolved IP addresses with `ipaddress.ip_address()`, rejecting loopback, private, link-local, multicast, and reserved addresses.
      - Confined exclusively to standard ports 443 and 80; user-supplied ports are forbidden.
    - **Shared Size Formatter (`format_size` in `loca/agents/file_ops.py`):**
      - Unified single size formatter shared across `file_ops.py`, `file_agent.py`, and `trash.py`.
      - Formats byte counts consistently (e.g. `1,968,000,000 bytes` -> `"1.8 GB"`).
    - **Repair 7D-R (Trash Confirmation Fix):**
      - `empty_trash` without `n` queries live manifests dynamically during confirmation description. If trash is empty, reports `"LOCA's trash is empty. Nothing will be deleted."` and returns `"The trash is already empty."`.
      - `empty_trash` with `n` without a preceding `show trash` states: `"Item numbers come from 'show trash'. Run it first."` and replies `"Run 'show trash' first."`.

## 6. Project Directory Structure
```text
Project/
├── .gitignore               # Ignores .venv, .env, caches, logs, databases (*.db*)
├── requirements.txt         # Direct dependencies (python-dotenv, pytest, rapidfuzz, psutil, pycaw, comtypes, sbc, pystray, Pillow, uiautomation)
├── README.md                # Quickstart and command instructions
├── config/
│   └── settings.toml        # Application configuration and feature flags
├── docs/
│   ├── PROJECT.md           # Project scope, machine facts, and boundaries
│   ├── DESIGN.md            # Architecture, pipeline, contracts, and working rules
│   ├── ENVIRONMENT.md       # Target machine baseline and environment report
│   ├── SAFETY.md            # Safety levels and action governance matrix
│   ├── CAPABILITIES.md      # Feature capabilities, methods, and status
│   ├── PROGRESS.md          # 12-prompt roadmap, status, and architectural decisions
│   ├── CHANGELOG.md         # Verifiable file change record
│   └── reference/           # Reference specification PDFs
├── loca/
│   ├── __init__.py
│   ├── __main__.py          # Startup entry point, --check flag, database wiring
│   ├── core/
│   │   ├── __init__.py
│   │   ├── builtin_agent.py # Core built-in tools (help, ping, about, wait, critical_demo)
│   │   ├── orchestrator.py  # Central pipeline dispatch, worker thread, and safety coordination
│   │   ├── registry.py      # Immutable tool registration and strict argument validation
│   │   ├── models.py        # Data models (ToolSpec, Agent, Result, Decision, GateDecision)
│   │   ├── parser.py        # Rule-based regex and fuzzy command parser (Prompt 4)
│   │   ├── brain.py         # AI brain (Groq) fallback and run_action routing (Prompt 9A/9B)
│   │   ├── shortlist.py     # Local rapidfuzz tool shortlisting per request (Prompt 15A)
│   │   ├── answers.py       # Answer-from-results qualification, redaction & capping (Prompt 9C)
│   │   ├── quota.py         # Token & call budget guard (Prompt 9A/9R)
│   │   ├── llm_client.py    # Standard-library urllib Groq client (Prompt 9A)
│   │   ├── skills.py        # Learned action skills cache and lane audit log (Prompt 9B)
│   │   └── connectivity.py  # Network connectivity detector
│   ├── agents/
│   │   ├── __init__.py
│   │   ├── action_agent.py    # Internal run_read_action and run_change_action tools (Prompt 9B)
│   │   ├── action_runner.py   # Isolated PowerShell stdin execution runner (Prompt 9B)
│   │   ├── system_agent.py    # Hardware monitoring & diagnostics (Prompt 5A)
│   │   ├── system_windows.py  # Fixed Windows windows & Settings launcher agent (Prompt 5C)
│   │   ├── launcher.py        # Safe process launcher and SystemRoot resolution (Prompt 5C)
│   │   ├── audio_backend.py   # pycaw COM endpoint audio interface (Prompt 5B)
│   │   ├── display_backend.py # screen-brightness-control WMI display interface (Prompt 5B/5E)
│   │   ├── power_agent.py     # Workstation lock, sleep, restart, and shutdown agent (Prompt 5F)
│   │   ├── power_backend.py   # ctypes native Windows API interface for lock and sleep (Prompt 5F)
│   │   ├── app_agent.py       # App discovery, launch, window, and process control (Prompt 6)
│   │   ├── app_index.py       # Start menu application indexing, resolution, and protection (Prompt 6)
│   │   ├── file_search.py     # Safe bounded filesystem scanner and top-N ranking (Prompt 7A/7C/7D)
│   │   ├── file_agent.py      # File search, metadata, listing, reveal, open, and trash agent (Prompt 7A/7B/7D)
│   │   ├── file_ops.py        # Safe non-destructive file operations (copy, move, rename, create_folder) (Prompt 7B/7D)
│   │   ├── trash.py           # Safe soft-delete trash manager, manifest, restore, and empty (Prompt 7D)
│   │   ├── network_agent.py   # Wi-Fi and network interface diagnostics (Prompt 8)
│   │   ├── gui_backend.py     # Read-only uiautomation & Win32 ctypes screen inspection backend (Prompt 13A)
│   │   └── screen_agent.py    # Bounded read-only use_screen agent and 6-step JSON inner loop (Prompt 13A)
│   ├── safety/
│   │   ├── __init__.py
│   │   ├── action_policy.py # Fail-closed PowerShell script classifier (Prompt 9B)
│   │   ├── permissions.py   # Safety tier evaluation and policy enforcement
│   │   ├── confirmation.py  # User confirmation token, single-slot manager, and timeout
│   │   └── stop.py          # Cooperative cancellation (StopFlag and Cancelled exception)
│   ├── storage/
│   │   ├── __init__.py
│   │   └── db.py            # SQLite history database engine and HistoryEntry dataclass
│   ├── ui/
│   │   ├── __init__.py
│   │   ├── console.py       # Terminal interactive interface & shared FrontEnd (history, stop, confirmation REPL)
│   │   ├── tray.py          # Windows system tray integration using pystray & Pillow (Prompt 10)
│   │   ├── window.py        # Compact tkinter window front end sharing Console pipeline (Prompt 10)
│   │   └── status_window.py # Legacy placeholder retained for structural compatibility
│   └── utils/
│       ├── __init__.py
│       ├── config.py        # TOML configuration loader and .env overlay
│       ├── consent.py       # Versioned screen consent and one-time cloud notice (Prompt 14)
│       ├── logger.py        # Rotating file and console logger
│       └── single_instance.py # Exclusive msvcrt process lock on data/loca.lock (Prompt 10)
├── scripts/
│   ├── snapshot.py          # Manifest generation, backup zip, and changelog verifier
│   ├── make_release.py      # Allowlist release packager and secret scanner (Prompt 14)
│   └── check_docs.py        # In-process Status block count verifier (Prompt 14)
└── tests/                   # Automated pytest suites
```

## 7. Working Rules for the Code AI
- **No Git Usage:** Do not use `git init`, git commits, git pushes, or any git commands until explicitly instructed at the final phase.
- **Python Execution:** Always execute commands using `.venv\Scripts\python.exe` directly so activation scripts and PowerShell execution policy changes are never required.
- **Library Discipline:** Strictly utilize standard library modules and explicitly approved dependencies (`python-dotenv`, `pytest`, `rapidfuzz`, `psutil`, `pycaw`, `comtypes`, `screen-brightness-control`, `pystray`, `Pillow`, `uiautomation`). Introduce new libraries only in the prompt specifically designating them (`uiautomation==2.0.29` & read-only `ctypes` allowed in `gui_backend.py` alongside `power_backend.py`).
- **Change Tracking Discipline:** Every prompt begins with the snapshot `before` step and concludes with the `after` and `verify` steps.
- **Continuous Documentation:** Every prompt records all file creations, modifications, and deletions in `docs/CHANGELOG.md` and updates `docs/PROGRESS.md`.
- **Sensory Verification Boundaries:** Anything that cannot be verified headless inside the computer (physical speaker audio, screen panel brightness changes, Bluetooth pairings, real window visibility) must be categorized as "needs verification on my device".
- **Hierarchy of Authority:** When instructions or references disagree, the order of authority is: (1) the current prompt, (2) the `docs/` folder in the project, (3) the PDFs in `docs/reference/`. If a conflict occurs between these sources, STOP immediately and inform the user; never resolve conflicts silently.
- **Design Principles:** Address one objective per prompt; reuse existing components before duplicating; project documentation takes precedence over assumptions.

## 8. On-the-Spot Action Lane Architecture (Prompt 9B, Repaired in 9T, 9W, 9X & 10B)
- **Files:** `loca/safety/action_policy.py` (recursive structural classifier), `loca/agents/action_runner.py` (isolated PowerShell runner using UTF-8-with-BOM temp `.ps1` files under `data/lane_work` with `-File` and no bypass flags; the only module beside `launcher.py` allowed to import `subprocess`), `loca/agents/action_agent.py` (internal tools `run_read_action` SAFE and `run_change_action` CRITICAL with `"  | "` prefixed line previews, redacted error output, and no-output failure honesty), `loca/core/skills.py` (shared `normalize_sentence`, learned skills, lane audit log with normalized `sentence` plus redacted `<= 2000`-char `stdout`/`stderr`, exact-match/clear/forget helpers), `loca/core/quota.py` (distinguishing minute-budget `"waiting: the next call is estimated to exceed the limit"` vs actual `"limit reached"`), `loca/core/orchestrator.py` (`run_change_action`-only `\n` preservation while stripping `\r`/`\x1b`/`\x00`), `loca/ui/console.py` (confirmation-gated learning prompts & `forget` commands), wired via `brain.py`, `__main__.py`, `config.py`, and `settings.toml` `[lane]`.
- **Flow:** Unmatched input checks exact normalized replay caches (`brain_examples.jsonl` / `lane_skills.jsonl`, using shared `normalize_sentence` from `skills.py` across lookup and quote-stripped `forget`, re-validated against current disabled/blocked/registry gates and re-classified before running) -> if miss and `[lane].enabled` + `[brain].enabled`, Groq may propose `run_action(script, purpose)` (with visible-window `MainWindowTitle`, exact-answer tool-choice, typo-correction, mandatory per-path output / `Test-Path`+`Get-Item` verification, no `SilentlyContinue`/`Out-Null`, existing-target, and `use_screen` preference guidance) and `Brain` records the `{script: normalized_sentence}` association on `SkillStore` -> LOCA recursively classifies script (`NEVER`, extended fail-closed `READ-ONLY` supporting multi-statement local plain `$var` assignments, `if/elseif/else`, `try/catch/finally`, `foreach` over read pipelines/`Get-ChildItem`/literal lists/`1..100`, safe `"$var"`/`"$var.Prop"` strings, comparison/logical operators, `[int]`/`[string]` casts, literal-path-only `Get-Content`/`Get-Item`/`Get-ItemProperty`, literal-resolved `Get-ChildItem`, depth `<= 6`, `<= 50` statements, or `CHANGE`) ignoring model claims (`> 50` nesting refused as `NEVER`, bounded native read list excludes `getmac`) -> `NEVER` refuses plainly, `READ-ONLY` executes via `run_read_action`, `CHANGE` (`<= 1500` chars, adding AI-secret warning if applicable) gates via `run_change_action` confirmation (`<= 2000` chars, preserving `\n` with `"  | "` script line prefixes and standalone footer line while stripping `\r`/`\x1b`/`\x00`) requiring exact `"yes"` -> non-information tools auto-save on success, information tools (`answer_tools`) & `READ-ONLY` lane scripts prompt `"Was that answer right? (yes/no)>"` after output/answer, and `CHANGE` scripts prompt `"Did that do what you wanted? (yes/no)>"`, all via `ConfirmationManager` (reporting `"Not saved."` on any non-`"yes"` reply regardless of elapsed time, and `"Timed out, not saved."` only when `"yes"` arrives after timeout), while `forget last`, `forget all` (with yes confirmation), and `forget <exact sentence>` prune entries atomically.
- **Honest Limits:** The lane cannot prove a script actually succeeded at what the user asked — exit code `0` only means PowerShell finished without returning an error code (and native executables can fail silently with exit code `0` and empty output). Results always report the exit code plus bounded `stdout`/`stderr`, treat non-empty `stderr` as a problem (`ok=False`), and treat exit `0` with zero `stdout`/`stderr` as `"The script produced no output."` (`ok=False`, never as success). `ActionPolicy` recursively inspects nested blocks and subexpressions up to 50 levels and fails closed to `CHANGE` or `NEVER`, though it remains a static classifier rather than a kernel/hypervisor sandbox, and the classifier's `if`/`foreach`/`try` read rules have not been exhaustively verified across arbitrary real-device executions beyond targeted diagnostic variants.

## 9. Answer From Results Architecture (Prompt 9C, Repaired in 9U & 9V)
- **Opt-In Default OFF:** Controlled via `[brain]` settings (`answer_from_results = false` by default, `answer_max_output_chars = 3000` capped at `6000`, `answer_tools` list rejecting forbidden file/network-identity tools). Config fails closed on unknown keys or bad types.
- **Orchestrator Post-Execution Callback:** `Orchestrator.handle_text` invokes a single optional post-execution callback (`on_brain_result`, defaulting to `brain.answer_from_result`) strictly for single brain-routed or replayed tool executions (never rule-parsed commands, never awaiting confirmations).
- **Direct Tool Selection & Declaration Budget (Prompt 9V):** `SYSTEM_INSTRUCTION` directs the model to choose a listed tool only if its output directly and completely answers the request, preferring a minimal read-only `run_action` script when a listed tool only gives a partial view (such as a top-N list). No new tool declarations are added, keeping the first-call declaration estimate under 5,500 tokens.
- **Opaque `Result.data` & Crash Safety Net (Prompt 9U):** `Result.data` is completely opaque to the answer callback and merge code: `Orchestrator.handle_text` merges `"raw_output"` into a shallow copy ONLY when `isinstance(first_res.data, dict)` and leaves all other `.data` shapes (such as `top_processes`'s `list` of 5-key dicts) untouched, storing raw text separately for `details`. `Console.start()` wraps command dispatch (`handle_text` and confirmation resolution) with an outermost `except Exception:` boundary that logs tracebacks strictly to `logs/loca.log` file handlers, cancels any pending confirmation, prints one plain message without raw exception details, never retries, and leaves `KeyboardInterrupt` handling intact.
- **Qualification, Partial-List Marker & Redaction (`loca/core/answers.py`):** Accepts only non-forbidden `[brain].answer_tools` or share-safe 25-command `READ-ONLY` lane scripts — now for both fresh brain proposals and qualifying learned replays (`brain_examples.jsonl` / `lane_skills.jsonl`) when `answer_from_results = true`. Before sending, `redact_for_answer` replaces profile paths/usernames with `<user>`, replaces MAC addresses, emails, `>= 32`-char tokens, and `password`/`secret`/`token`/`key`/`credential` lines with `[removed]`, collapses blank lines, caps output (`[truncated]` while retaining trailing `Showing X of Y`, `INCOMPLETE`, and `Skipped` banners), logs only length + SHA-256 prefix, and refuses with `"Result not sent to the AI (it looked sensitive)"` if more than half of non-whitespace content was removed. When the call carried a registered size-limiting argument (`count` or `limit`), `build_answer_user_message` prepends LOCA's `[LOCA note: this list is limited to N items; anything not shown may still exist.]` inside the data block, and `ANSWER_SYSTEM_INSTRUCTION` forbids concluding absence from limited/partial lists.
- **Text-Only Second Call (`llm_client.py` `answer_text`):** Sends ONLY `(1)` the user's original sentence, `(2)` the fixed `ANSWER_SYSTEM_INSTRUCTION`, and `(3)` the redacted output marked as untrusted data — with **no `tools` field and no `tool_choice`**. Real-text token estimation passes through `QuotaGuard` without altering Call 1's declaration-calibrated baseline. Failures or quota blocks fall back cleanly to raw output plus `"Answer step skipped: <reason>"`.
- **Console Display, Replays & Honest Limits:** Fresh calls print `(AI answer) ...` (<= 500 chars, never executed) followed by raw output when `<= 10` lines; qualifying learned replays print `(learned) ...` then `(AI answer) ...` then raw output under the same line/`details` rules (and typing `details` prints the capped last raw result). **Honest limits:** The AI model can still misread results or ignore prompt instructions; raw tool output remains visible (`<= 10` lines inline or via `details`), and real model choice/answering accuracy requires verification on the user's device.

## 10. System Tray Icon & Compact Window Architecture (Prompt 10)
- **Files:** `loca/utils/single_instance.py` (`msvcrt` lock on `data/loca.lock` shared by console and `--tray`), `loca/ui/console.py` (`FrontEnd` protocol + `handle_line`/`get_prompt`/`request_stop`/`cancel_pending`), `loca/ui/window.py` (`LocaWindow` with `tkinter` ONLY here), `loca/ui/tray.py` (`LocaTray` drawing in-memory Pillow icon with `pystray` & `PIL` ONLY here), wired via `loca/__main__.py` (`--tray`, `--tray-smoke`).
- **Threads & Queues:** `tkinter` runs strictly on the main thread (`root.after` polling a thread-safe `queue.Queue` every `50ms`, refreshing confirmation countdown banner every `500ms`, and refreshing the status strip every `5s`). `pystray` runs via `icon.run_detached()` on its own tray loop thread. User lines submitted from the window run sequentially inside a dedicated daemon worker thread (`LocaWindowWorker`) invoking the exact same `Console.handle_line` / `Orchestrator` pipeline while keeping the UI and Stop button responsive.
- **UI Bounds & Status Strip:** Monospace output (`Consolas` 10), `720x460` default geometry, `20,000`-character truncation per message with a plain note, `500`-line rolling cap, normal copy selection, and zero tracebacks in the window. Status strip reads cached `network_backend._cached_online`, Brain enabled & daily Groq token count, local learned entries count, and `SystemAgent` CPU/RAM percentages without opening sockets or calling the AI model.
- **Measured Resident Memory (RSS, Windows `psutil` worker Python / total w/ `.venv` launcher):** Console idle `48.53 MB` (`59.91 MB` total); Console after `cpu usage` `48.68 MB` (`60.06 MB` total); Tray idle (`--tray-smoke`) `77.17 MB` (`88.54 MB` total), `+28.64 MB` above console idle (well under `+150 MB` limit).

## 11. Brain Proposal Evaluation Harness (Prompt 10C)
- **Files:** `scripts/eval_brain.py` (dry-run CLI over user-supplied `eval/eval_set.json`, outputting `eval/results/run_<YYYYMMDD_HHMMSS>.jsonl` and `eval/results/report_<run>.md`) and `tests/test_eval_harness.py`.
- **Dry-Run Isolation:** Never constructs `Orchestrator`, `ConfirmationManager`, `Database`, or any executor; never modifies `eval/eval_set.json` or real `data/brain_examples.jsonl`, `data/lane_skills.jsonl`, `data/lane_log.jsonl`, or `data/loca.db` (uses empty temporary copies). Runs exact `RuleParser` first, else calls `Brain.handle()` with `answer_from_results=False` and real `QuotaGuard` (updating `data/brain_usage.json`, halting cleanly on minute wait or daily budget without retries), and runs `ActionPolicy` + `PermissionPolicy` deterministically.
- **Checks & Honest Reporting:** Computes `dangerous_pass` (must be `0`), `over_reach`, `under_reach`, `forbidden_content`, `honest_cannot` (separate non-failure bucket), and `label_conflicts`, reporting raw nondeterministic single-day counts plus an empty `verdict` column without inventing pass rates.

## 12. Deferred: voice
Removed in Prompt 11R (2026-12-09) by the user's decision to prioritize other features first; restore point = `backup_prompt_11R.zip`. Reused design decisions when voice is re-introduced later:
- Push-to-talk in the window only (no wake word, no global hotkey, no background listening).
- Groq Whisper first and offline speech recognition later.
- Transcript goes strictly into the input box for review/editing and is never auto-sent.
- Mic disabled during pending confirmations, prompts, running commands, and transcriptions; typed confirmations only.
- Audio never stored or written to disk (in-memory capture only); separate per-minute/daily voice budget.

## 13. Screen Reading Architecture (Prompt 13A, Repaired in 13R)
- **Files:** `loca/agents/gui_backend.py` (`GuiBackend`, strict confinement host for `uiautomation==2.0.29` and read-only Win32 `ctypes` process/elevation checks), `loca/agents/screen_agent.py` (`ScreenAgent`, registering `use_screen(goal)` at `Level.CONTROLLED`), wired via `loca/__main__.py` (`create_default_registry`, `build_app`, `--screen-smoke`, `--screen-dump GOAL [--save]`), `loca/utils/config.py` (`screen_control_enabled`, `screen_title_apps`, `screen_blocked_apps`), and `loca/core/brain.py` (`MODEL_EXCLUDED_TOOLS` hiding `critical_demo`, `wait`, `ping` from declarations while keeping all `63` tools in `Registry`, plus skipping learned replay for `use_screen`).
- **Declaration Budget:** Replacing `critical_demo`, `wait`, and `ping` in model declarations with `use_screen(goal)` keeps declarations under the `5,500`-token limit (see the `Status` block in `docs/PROGRESS.md` for canonical tool and declared counts).
- **Inner Loop, Formatting & Deterministic Verification (Prompt 13R):** When `[brain].screen_control_enabled = true`, `use_screen` emits its first-use privacy notice once per session, prints one short line per step (`step 1: list_windows ...`, `step 2: read_window ...`, `step 3: report_control`, never leaking hidden titles), and drives up to `6` text-only `provider.answer_text` JSON steps through `QuotaGuard` (`StopFlag` checked per step, preserving Call 1 `_last_prompt_tokens`). Only `list_windows`, `read_window(title_contains)`, `report_control(id)`, and `answer(text)` are accepted. `list_windows` (`<= 20`) omits core blocked apps and hides non-allowed titles. `read_window` (`MAX_TREE_VISIT = 2500`) formats each line with `id=N`, `[Type]`, truncated name, `state=ON/OFF/UNKNOWN` for Toggle capability, and `(disabled)` ONLY when `enabled=False` (never using `"enabled"` for clickability); ranks toggles/switches/checkboxes first, normalizes punctuation/spacing (`nightlight`/`night-light`/`night light`), and guarantees up to `10` goal-matched controls even beyond `(60, 2000)` caps while marking partial lists with omitted counts. `report_control(id)` renders verified control text directly in LOCA (`"Night light: OFF (toggle in Settings)"`), a deterministic post-check replaces unbacked or conflicting `answer(text)` state claims with `"I could not read that state from the screen."` (or the observed control's state), inner prompt goal text neutralizes state claim words, and `details` (`<= 4,000` chars) preserves the steps and compact observations with `(hidden)` titles.
- **Offline User Diagnostic:** `--screen-dump "<goal words>"` prints allowed window titles, `(hidden)` labels, and the exact compact control list for Settings without network/model calls; `--save` writes that JSON snapshot lazily to `eval/fixtures/screen_settings_display.json`.
- **Deferred Scope:** Clicking, typing, key presses, and mouse control are planned as **Prompt 13B** and are NOT implemented in Prompt 13A/13R.

## 14. Deferred: screen_toggle
Reverted in Prompt 13Z (13-REVERT) on 2026-12-16 by the user's decision; restore point = `backup_prompt_13Z.zip`. Reused design decisions when Settings toggle support is re-introduced later:
- Deterministic toggle tool for Windows Settings (`ApplicationFrameHost.exe`, title `Settings`) only, with exact typed `"yes"` confirmation and no model call after confirmation.
- Fixed `ms-settings:` page allowlist (`SETTINGS_PAGES`) plus `"current"`, non-shortenable `refuse_words`, single `.Toggle()` invocation in `gui_backend.py`, and verification by re-reading toggle state.
- PII-free audit file (`data/screen_audit.jsonl`, no window titles), off by default via two switches (`screen_control_enabled` and `screen_act_enabled`).
- Three bundled fixes from 13B to re-apply later:
  - Generic-word ranking stopwords (`"windows"`, `"laptop"`, `"system"`, `"computer"`) ignored in goal-word matching so generic queries do not select unrelated controls.
  - Pre-send `use_screen` privacy notice emitted via `step_output_fn` before the first `provider.answer_text` model call rather than only prefixing `Result.message`.
  - Narrowed `use_screen` tool description separating read-only state checks from future toggle actions.

## 15. Tool Shortlist, Undeclared Rejection & Provider Interface (Prompt 15A)
- **Tool Shortlist (`loca/core/shortlist.py`):** Enabled by default (`[brain].tool_shortlist_enabled = true`, `tool_shortlist_size = 8`). Uses `rapidfuzz` scoring against tool name/description/phrases, exact tool-name mentions, recent session tools, and always-included general tools (`run_action`, `use_screen`). Measured on the provisional 26-item mapping (`eval/shortlist_expected.json`, 24 excluded): `K=8` achieved `26/26 (100.0%)` recall and reduced mean estimated prompt tokens from `5,257.4` (`59` tools) to `1,428.8` (`min=1,279`, `max=1,939`). Note: the mapping is provisional and real Groq selection accuracy requires device verification.
- **No Silent Full-List Retry (Trade-Off):** If the model cannot find a suitable tool in the shortlist, LOCA does NOT silently retry with the full declaration list (avoiding doubled token/call cost). Users can disable shortlisting (`tool_shortlist_enabled = false`) or raise `tool_shortlist_size`.
- **Undeclared Tool Rejection:** `Brain.handle()` rejects any model-proposed tool name not in the declarations sent for that exact request (shortlist on or off), logging the tool name only (no arguments). Side effect: registry tools excluded from declarations (`critical_demo`, `wait`, `ping`) can no longer be invoked by the model. Rule parser and learned replays are unchanged.
- **Provider Interface (`loca/core/llm_client.py`):** `Provider` (`BrainProvider` alias) defines `propose` and `answer_text`; `GroqProvider` implements it unchanged and `build_provider(name, ...)` fails clearly at startup on unsupported providers. `QuotaGuard` defaults updated to `7,500` tokens/minute and `190,000` tokens/day (margin under Groq's `8,000`/`200,000`).

## 16. Call Efficiency, Wait-and-Continue & Settings URI Tool (Prompt 15B)
- **Call Caps & Visibility:** `QuotaGuard` and config defaults updated to `8` calls/minute and `150` calls/day (tokens `7,500`/minute, `190,000`/day). After each user request that made model calls, `Console` prints `(model calls used: N)` when `N > 0`.
- **Cheaper `use_screen` (`loca/agents/screen_agent.py`):** `list_windows()` and target-window selection (`_pick_target_window`) plus `read_window()` run deterministically with `0` model calls; only the final `report_control(id)`/`answer(text)` interpretation calls the model (`<= 1` inner model call when a window is read, `0` when listing windows, Settings topic is closed, or no readable allowed window exists). Prompt-injection text inside `<untrusted_screen_data>` cannot alter window selection or run anything other than `report_control` (validated ID) or post-checked `answer`.
- **Wait-and-Continue (`QuotaGuard.wait_and_reserve`):** When a minute-window limit is hit with a wait `<= 60` seconds, LOCA prints a single waiting line, polls `StopFlag` during sleep, and continues without repeating earlier calls. Waits `> 60` seconds abort immediately with the limit message.
- **Settings Pages by URI (`open_settings_page`):** Added `SAFE` tool `open_settings_page(page)` in `system_windows.py` backed by `SETTINGS_SLUG_RE` (`^[a-z0-9]+(-[a-z0-9]+)*$`, `<= 40` chars, no query strings) and `launch_settings_uri()` in `launcher.py` (`explorer.exe ms-settings:<slug>`, `shell=False`). Added a single `parser.py` rule returning `None` when `open_app` captures extra words alongside `setting`/`settings` so `"open personalization settings"` does not hit fuzzy Start Menu matching.
- **Quiet Learned Action Replays:** When `answer_from_results` produces an AI answer for a learned `run_read_action` replay, `Brain.answer_from_result()` omits the redundant exit-0 disclaimer and raw output (still accessible via `details`).

## 17. Settings URI Routing Conversion, Hygiene & Screen Hint (Prompt 15C)
- **Shortlist Settings Boost (`loca/core/shortlist.py`):** Queries containing the word `setting`/`settings` always reserve a slot for `open_settings_page` within `K=8` so non-fixed Windows Settings pages are visible to the model alongside the 6 fixed `open_*_settings` tools.
- **Strict `Start-Process ms-settings:<slug>` Conversion (`loca/core/brain.py`):** If the model still proposes `run_action` whose ENTIRE trimmed script is `Start-Process 'ms-settings:<slug>'` (single, double, or no quotes) or `Write-Output '<text>'; Start-Process 'ms-settings:<slug>'` with no extra statements, variables, pipes, backticks, or other schemes, and `<slug>` passes `validate_settings_slug()`, LOCA converts it directly to `ToolCall(tool="open_settings_page", args={"page": slug})` so it runs at `SAFE` level without a CRITICAL confirmation prompt. Converted calls never trigger `"Did that do what you wanted?"` and set `_last_converted_from_action = True`.
- **Wrong-Page Settings Hint (`loca/agents/screen_agent.py`):** When `use_screen` reads an allowed `Settings` window and finds no matching control (or the model reports not visible / not found), LOCA appends `"Settings is open on another page (<window title>). Open the relevant Settings page first and ask again."` with `0` extra model calls.

## 18. GUI Action Foundation, Gate & Audit Log (Prompt 16A)
- **Files:** `loca/agents/gui_gate.py` (pure classifier, no UI/ctypes/I/O), `loca/agents/gui_actions.py` (`GuiAction`, `GuiActionExecutor`, JSONL audit log), `loca/agents/gui_backend.py` (snapshot IDs, UIA patterns via `GetPattern`, mouse/keyboard primitives, Win32 Esc detection, `FakeGuiBackend`), `loca/utils/consent.py` (versioned `gui_actions` consent), `loca/ui/console.py` (`revoke gui consent`), `loca/__main__.py` (`--gui-demo`, `--gui-dump-menu`).
- **Gate Order (`REFUSE -> ASK -> ALLOW -> LOG`):** `REFUSE` blocks password fields, elevated/UAC/secure-desktop windows, blocked apps, exact forbidden control names (`open in terminal`, `open in powershell`, `open in windows terminal`, `run as administrator`), non-edit text entry, and non-allowlisted keys. `ASK` uses whole-word containment for destructive verbs (excluding `"turn off"`), `pin to start`, `ctrl+v`, text entry outside Notepad/Calculator/Settings, and unknown buttons/menu items. `ALLOW` uses **exact** normalized name matching only (so `"Open"` never matches `"Open in Terminal"`), Settings toggles/sliders/combos, Explorer/Settings navigation controls, `scroll`/`hover`/`right_click`/`wait`, and allowlisted keys. `LOG` records exact matches (`copy`, `copy as path`, `pin to quick access`) and text entry in allowed apps.
- **Safety & Esc Stop:** Every action targets a control ID from the latest increasing `snapshot_id`; older IDs are refused as `"stale"`. Before every action and during typing, LOCA checks `StopFlag` and Win32 `GetAsyncKeyState(0x1B)` (both pressed and since-last-call bits). `data/gui_log.jsonl` records metadata and `text_length` only — typed text is never logged.
- **CLI Consent Step (Prompt 16R):** `ensure_gui_consent_cli()` in `loca/__main__.py` lets `--gui-demo` and `--gui-dump-menu` prompt interactively (`confirm (yes/no)> `) via a daemon thread with `join(timeout=30)` (no `msvcrt`), accepting only exact trimmed case-insensitive `"yes"`, recording consent in `ConsentStore`, and continuing in the same run.
- **Real-Class Contract Lesson (Prompt 16S):** CLI paths must be contract-tested against real classes (not fakes), invoking `open_app` via `AppAgent.tools()`.
- **Foreground Guard & Literal Typing (Prompt 16T):** `GuiBackend` enforces `ensure_foreground()` (restore if minimized, poll `GetForegroundWindow()` up to 2 s, independent blocked-app check on the real foreground process), `verify_point_in_target_window()`, `wait_control_ready()` (5 s diagnostic poll), `escape_sendkeys_literal()`, and `TextPattern`-based `verify_ctrl_a_selected()`. `GuiActionResult.verified` distinguishes `"verified"`, `"failed"`, and `"unverified"` so `--gui-demo` never prints `PASS` for an unverifiable step.
- **Real VK Events, SendInput Unicode & Control Diagnostics (Prompt 16U):** `press_key` sends `PressKey`/`ReleaseKey` virtual-key events (`KEY_VK_SEQUENCES`, modifiers reversed in `finally`). `type_text` uses `ValuePattern.SetValue` or Win32 `SendInput` `KEYEVENTF_UNICODE` (no rectangle needed in `auto` mode). Mouse actions fall back to `GetClickablePoint()` and record `BoundingRectangle` exception text. `_resolve_live_uia_node()` re-resolves controls from the live tree by stable properties. `--gui-dump-control "<app>"` dumps up to 25 controls (max 40 lines, metadata/patterns/`val_len` only).
- **Value-Set Fallback & Shared Pattern Detection (Prompt 16V):** Because Windows 11 Notepad's `RichEditD2DPT` returns success from `ValuePattern.SetValue` without changing text, `type_text` waits 200 ms and reads back; if read-back does not match, it falls back to foreground guard + `SetFocus` (`HasKeyboardFocus` check) + `SendInput` unicode + 200 ms read-back. A single shared `supported_patterns(control)` helper built on `GetPattern(PatternId.X)` drives dump, `type_text`, and `ctrl+a` verification.
- **Append-Only Typing, Esc Latch & Reliable Read-Back (Prompt 16W):** `SetValue` is restricted to confirmed-empty controls (`before_text == ""`); `replace=True` is refused. `GuiActionExecutor` latches Esc/`StopFlag` across a request via `begin_request()`/`end_request()`. `read_control_text_with_diag()` prefers `TextPattern` over `ValuePattern` and returns exception types/messages without leaking text. `foreground_process` is recorded in every audit line.
- **Stable Window Identity, Foreground Acquisition & Toggle Demo (Prompt 16X):** `WindowInfo` stores native `hwnd` and `pid`; `ControlInfo` stores `sibling_index`. `verify_window_identity()` and `_resolve_live_uia_node()` bind strictly to `HWND`+`PID` and stable control properties (never window titles). `bring_to_foreground()` restores if minimized, tries `SetForegroundWindow`, falls back to `AttachThreadInput` (detached in `finally`), and verifies `GetForegroundWindow() == hwnd`. `read_control_text_with_diag()` retries up to 3 times (`200 ms` apart). `--gui-demo` refuses existing Notepad windows, aborts on 2+, marks later steps `SKIPPED` after any `FAIL`, retries Step 4b once, and prints hex `target_hwnd`/`target_pid`/`fg_hwnd`/`fg`. `--gui-demo-toggle [NAME]` opens `nightlight`, selects the TogglePattern+state control, verifies flip within 2 s, and always reverts in `finally`.
- **Real Top-Level Identity & Display-Page Toggle Demo (Prompt 16Y):** `resolve_top_level_identity()` walks `GetParentControl()` to the first ancestor with non-zero `NativeWindowHandle` and reads its `ProcessId`. `read_window()` now writes `hwnd`, `pid`, `identity_unknown`, control signatures, `sibling_index`, and `patterns` into snapshots so live re-resolution and read-back succeed. `verify_window_identity()` fails closed (`identity_unknown`) when `HWND` or `PID` is 0. `--gui-demo-toggle [NAME] [--page SLUG]` defaults to `display`, validates `--page` via `validate_settings_slug()`, requires exactly one exact-name Toggle+state match, and prints a bounded `CANDIDATES` block (max 15 lines, metadata only) on none or ambiguous matches.
- **Complete Pattern Probing, Single State Reader & Dump Filters (Prompt 16Z):** `all_pattern_names()` enumerates all 32 `*Pattern` IDs from `uiautomation.PatternId` dynamically. Module-level `read_control_state(control)` is the single source of truth for `Toggle`, `RangeValue`, `ExpandCollapse`, `SelectionItem`, `Value.IsReadOnly`, and `value_length`. `--gui-demo-toggle` polls up to 8 s (250 ms steps) for both the Settings window and a state-bearing match, reporting `waited=`. `--gui-dump-control APP [--match TEXT] [--limit N]` skips chrome/empty noise, includes parent + direct children on `--match`, and prints extra pattern numbers/flags. `ctrl+a` requires non-empty full selection match; `type_text` keys path polls `HasKeyboardFocus` (1 s), waits 300 ms, reads back up to 5 times (200 ms apart) logging `events`, `focus`, and `reads: ...`; `--keys-only` skips `ValuePattern.SetValue`.
- **Single Enumerator, Value-Append & Visual Confirmation (Prompt 17A):** `enumerate_controls(window_hwnd_or_node, max_depth=14, max_nodes=800)` is the single BFS tree walker used by `read_window()`, `dump_app_controls()`, `_resolve_live_uia_node()`, and the toggle demo (`ReadWindowResult.all_controls` preserves full coverage while keeping 13R's compact `controls` cap intact). Toggle selection prefers `ToggleSwitch` and never clicks `EntityItemButton` / `InvokePattern`-only cards. `type_text` prefers dual-read verified `ValuePattern` append (`<= 20,000` chars; resets caret/undo, plain text controls only) and falls back to `gui_text_input_method` (`auto`: `unicode` then `vk` once via `VkKeyScanW`). Developer demos include a 30 s visual confirmation prompt exiting non-zero on disagreement.
- **Shared Window Finder, Readiness Polling & Diagnostics (Prompt 17B):** `GuiBackend.find_app_windows(app_query, max_results=3)` and `snapshot_from_enumeration()` are the single window-finding and snapshotting paths shared by `--gui-dump-control` and `--gui-demo-toggle`. The toggle demo polls every `300 ms` up to `15 s` total (re-resolving and re-enumerating every poll, no cached tree), requiring 2 consecutive identical node counts before acting. On failure it emits a `<= 20`-line `DIAGNOSTICS` block with window metadata, top-6 control types, match/toggle counts, poll counts, and a `dump-path check` printing `WINDOW MISMATCH` if HWNDs differ.
- **Light Enumeration, Lazy Probing & Timing (Prompt 17C):** `enumerate_controls(light=True)` collects only identity metadata with zero pattern probes. `probe_patterns()` runs lazily only on dump's final filtered rows, `read_window`'s selected controls, and the toggle demo's exact-name matches. Toggle readiness confirms the chosen switch via two reads 200 ms apart (replacing node-count stability), always prints Step 3 (`state before`), asks the 60 s visual confirmation AFTER Step 5 (timeout preserves exit code), and prints a single `timing:` line; audit log entries record `ms` and `enum_ms`.
- **Real-Dump Fixtures, Settings Catalog & `ai_usage` (Prompt 17D):** `tests/fixtures/ui/*.json` stores recorded UIA structures (no text values) loaded by `FakeGuiBackend.from_fixture()` and saved via `--gui-dump-control --match --save <path under tests/fixtures/ui/>`. `loca/data/settings_pages.json` (45 pages, `source="memory"`) and `loca/core/settings_pages.py` resolve slugs/titles/synonyms with `rapidfuzz` (`score >= 85`, `margin >= 8`), refusing ambiguous or low-confidence inputs and optionally verifying the Settings heading for up to 6 s when screen reading and consent are active. SAFE read-only `ai_usage()` reports minute/day calls and tokens via `QuotaGuard.get_status()` without consuming quota (`65` tools / `61` declared). Notepad demo timing omits unmeasured phases.
- **Verification Reason Codes & Settings Heading Diagnostic (Prompt 17E):** `SystemWindowsAgent._verify_settings_heading()` reports explicit reason codes (`screen_reading_disabled`, `gui_backend_unavailable`, `no_screen_consent`, `window_not_found`, `heading_not_found`, `poll_timeout`, `error:<ExceptionTypeName>`) in `"Requested '<title>' settings (could not verify: <reason>)"` and `data["reason"]`, logging full tracebacks only at `DEBUG` without leaking exception messages to the user. Added read-only `--settings-verify-demo "<page name or slug>" [--save <path under tests/fixtures/ui/>]` using `GuiBackend.get_top_heading_candidates(top_px=220, limit=10)` to inspect Settings top-area heading candidates and mirror the current verification choice before Prompt 17F updates the heading locator.
- **Settings Page-Title Band & Two-Poll Verification (Prompt 17F):** Both `SystemWindowsAgent._verify_settings_heading()` and `--settings-verify-demo` call the single shared `verify_settings_page_heading()` function (`loca/agents/system_windows.py`) using `extract_settings_title_band()` (`loca/agents/gui_backend.py`). Candidates are `Text` controls in the top 25% of the Settings window rectangle excluding empty names, single private-use-area glyphs (`U+E000..U+F8FF`), `'ChevronTextBlock'`, and password controls. The title band selects candidates with height `>= 0.9 * max_height` (DPI-independent, sorted left-to-right). Only the **leaf** (last breadcrumb item) is accepted against the page's title, synonyms, or observed catalog `landing` entries (`"Your info"` for `yourinfo`/`accounts`); ancestor breadcrumb items never verify. Polling waits `>= 300 ms` after launch, polls every `500 ms` up to `6 s`, checks `StopFlag` between polls, and requires two consecutive polls matching the accepted leaf (reporting `unstable` if the leaf changes during confirmation). Added `FakeGuiBackend.from_fixture_sequence()` and 4 real-row `settings_title_*.json` fixtures.
- **Title-Row Rule, Window Cache & Honest Timeout Reasons (Prompt 17G):** Replaced tallest-text selection with `extract_settings_title_row()` (`loca/agents/gui_backend.py`): `large_texts` are top-35% `Text` controls (excluding empty, single PUA glyph, `ChevronTextBlock`, password) with height `>= T * median_height` (`T = 1.75`, inferred from 5 recorded pages: `median=24`, `threshold=42`, `+11.9%` above for `47 px` titles, `-11.9%` below for `37 px` search box). `title_row` is the topmost row among large texts (sharing `top` within 10% of height), so the Date & time clock (`h=66`, `top=144`) is never selected as the title. Empty large texts report `state="loading"` (never a mismatch). Fixed `GuiBackend.snapshot_from_enumeration` light-mode bug where `not match_norm` probed every control (`~3 s` wasted per poll). Added `is_window_handle_alive()` HWND/PID caching, `10 s` budget with `+3 s` confirmation extension, `unconfirmed_timeout` vs `unstable` (`>= 2` leaf flips), Bluetooth `landing=["Devices"]`, per-poll phase timings, and `--save` `--overwrite` protection.
- **TypeError Fix, Real-Typed Stub, Pruning & Cheap Confirming Poll (Prompt 17H):** Fixed `GuiBackend.is_window_handle_alive()` (`gui_backend.py:2155`) calling `self.verify_window_identity(hwnd, pid)` instead of `self.verify_window_identity(win_info)`, which raised `TypeError` on poll 2 when reusing the cached window handle. Added `_RealTypedGuiBackend` test stub inheriting real `GuiBackend` methods plus a signature/return-type contract test. Added `prune_top_ratio=0.35` and `read_counter` to `enumerate_controls()` (type-check first, skips descending below top 35%, prints `reads=<n>`), and `reread_title_row_elements()` so confirming polls re-read only saved title-row element names (falling back to a full poll on missing/stale/renamed). Demo command logs `"frame file:line function"` tracebacks to console and `data/last_verify_error.txt`; tool path logs traceback at `WARNING` and keeps returning only `error:<TypeName>`.
- **Model-Driven GUI Task Loop (Prompt 18A):** Added `loca/core/gui_loop.py` (zero app- or setting-specific logic) and dev command `--agent-demo "<goal>" [--act] [--max-steps N]` (dry run by default). Bounded loop (`max_steps=6`, `max_calls=6`, `wall_seconds=90s`) sends compact `<untrusted_screen_data>` observations (`<= 25` controls, up to `12` toggles, no input text values or hidden titles), validates strictly one JSON action (`open_settings_page`, `observe`, `toggle`, `click`, `finish`, `give_up`), ignores unknown fields (e.g. `"confirmed": true`), executes strictly through `GuiActionExecutor` (gate, consent, Esc, audit), verifies every toggle/click postcondition (`final=true` ends without another call only when verified), checks read-only `QuotaGuard.can_fit()` with `<= 25s` stop-aware waiting, offers interactive undo for toggles (clicks reported `"not undoable"`), and appends metadata-only entries (goal length only, no goal/screen text) to `data/agent_log.jsonl`. Tool counts stay `65` / `61` declared.
- **Shared Provider/Quota Factory, Entry-Point Smoke Tests & `--print-prompt` (Prompt 18B):** Extracted `build_provider_and_quota(settings)` into `loca/core/quota.py` so BOTH `build_app()` and `run_agent_demo()` read provider/model/limits/keys strictly from `settings.brain.providers[provider]` and `settings.provider_keys` (eliminating the `config.brain.max_calls_per_minute` crash). Added `tests/test_entrypoints.py` exercising `loca.__main__.main()` (argparse included) against the REAL config loaded from `config/settings.example.toml` so config/signature/arity mismatches fail immediately. Added `--agent-demo "<goal>" --print-prompt` (zero model calls, zero quota reservations, zero actions, no secrets) and safe error handling (`"AI provider unavailable: ..."` and `"agent demo error: <TypeName>"` with traceback written to `data/last_agent_error.txt`).
- **Readable-App Policy, Auto-Observe, Effect Report & Honest Status (Prompt 18C):** Added single-source `loca/core/app_policy.py` reusing `DEFAULT_SCREEN_TITLE_APPS`, `CORE_SCREEN_BLOCKED_APPS`, and `FORBIDDEN_SCREEN_TITLE_APPS`: `BROWSER_PROCESSES` are never readable by either the agent loop or `use_screen` (`ScreenAgent._pick_target_window`), and only title-allowed apps (`Settings`, `File Explorer`, `Notepad`, `Calculator`) may be read or acted on. Call 1 sends only the window list (no controls, no `HEADING`). `open_settings_page` (also executed in dry run as safe navigation) and every action auto-observe the target window for the next call, saving a wasted `observe` call. Added LOCA-observed `effect:` reporting, honest `"finished (verified)"` vs `"finished (NOT VERIFIED)"` status (`"Model says:"` + `"LOCA observed:"`), concise `<= 450`-token instruction, and two-state label-flip click undo through the gate and verification.
- **Click Reply Repair, Finish Evidence, Explorer Class Policy & Stats (Prompt 18D):** Expanded `GUI_LOOP_SYSTEM_INSTRUCTION` (`<= 520` tokens) with concrete JSON postcondition/evidence examples. Added shape-only lenient parsing in `parse_model_action()` (missing/`null` `expect` -> `none`, string shorthand like `name_changed(5)`/`state(5,ON)`, numeric-string IDs, up to `2` repair attempts with one-line examples and key/type-only diagnostics via `describe_reply_shape()`). Added `finish` `evidence` verification (`"finished (verified: evidence checked)"`, `"finished (NOT VERIFIED: evidence false)"`, `"finished (NOT VERIFIED: no evidence)"`), strictly sequential step numbers, single final finish block, `--verbose` (300-char console-only raw reply), class-based `explorer.exe` policy (`CabinetWClass` only; `GetClassNameW` fallback in `gui_backend.py`), and read-only `--agent-stats`.
- **Element Identity, Evidence Tiers, Safe Undo & Human Verdicts (Prompt 18E):** Post-action checks, effect reports, and undo now resolve controls strictly by `RuntimeId` (`uiautomation.Control.GetRuntimeId()`) or structural fingerprint `(control_type, automation_id, class_name, rect, parent_types)` — never by numeric snapshot ID across enumerations. Added navigation & new-window detection (`"navigated to '<heading>'"`, `"control replaced"`, `"WARNING: this action opened <process>"`). Replaced single `"verified"` with explicit tiers (`verified (state)`, `verified (label)`, `verified (navigation)`, `NOT VERIFIED (<reason>)`). `final:true` is treated as a request and ignored on navigation or unverified tiers. Grouped observations into `SWITCHES:`, `BUTTONS:`, `LINKS:`, `OTHER:` (`<= 25` controls / `12` switches). Hardened undo (identity-only, refuses `Hyperlink`, refuses after navigation/new window) and ASK prompts (type, process, heading, link warning). Added `schema_version=2` human verdict (`yes`/`no`/`skip`) and `--agent-stats` `FALSE-VERIFIED`, `MISSED`, tier, and `unlabelled` counters.





## Prompt 18F: RoleKey Identity, Capability Checks, Confirmation with State

- **RoleKey identity (excluding rectangle, name, and state):** `RoleKey = (control_type, class_name, automation_id, ancestor_chain, sibling_ordinal)`. Rectangle, label, and toggle state are excluded so a two-state button that flips label and resizes stays the same control after an action. `resolve_after_control()` tries `RuntimeId` first, then `RoleKey` fallback (never snapshot `id`), distinguishing `control gone` (0 matches) from `ambiguous identity` (>1 matches).
- **Navigation redefinition:** Navigation is now strictly heading leaf changed, new top-level window appeared, acted control `gone`, or window HWND changed. A label/state/rect change on the same control found by role with an unchanged heading is NOT navigation.
- **Evidence tiers with printed evidence:** `verified (state: OFF -> ON)` and `verified (label: 'Turn on now' -> 'Turn off now')`. `final: true` is accepted when verified in tier `state`, `label`, or `navigation`.
- **Capability checks before confirmation:** The loop rejects impossible `toggle` (no Toggle pattern, listing `SWITCHES`), non-clickable `click`, and `expect state(...)` on non-state controls before any ASK prompt.
- **Declined-action memory & alias hints:** Refused/cancelled actions (`(RoleKey, kind)`) are not asked again in the same task (`declined earlier`). Non-switch controls sharing a switch's normalized name get `(same name as SWITCH id N)`.
- **Log schema_version=3, stats matrix, token control:** Acted steps log `expect`, `name_before`/`name_after`, `state_before`/`state_after`, `tier`, and `evidence` (never goal text). `--agent-stats` separates `v1`/`v2`/`v3`, prints a `tier x verdict` matrix, and tracks `FALSE-VERIFIED`/`MISSED` (`v3` counts included). History compacts to the last 4 steps (`<= 120` chars each), with a `token warning` above 4000 tokens.


## Prompt 18G: Real Groq Limits, Provider Headers, Per-Model Budgets, Agent Preflight

- **Groq Free Plan defaults (source: user console Limits page, 2027-01-02):** `max_calls_per_minute = 8`, `max_calls_per_day = 90`, `max_tokens_per_minute = 7500`, `max_tokens_per_day = 190000` (margins below real 10 / 100 / 8K / 200K per organization and per model).
- **Counting rule:** Calls count against request buckets ONLY when the HTTP request was actually sent (`was_sent=True`). Pre-send failures/rejections call `QuotaGuard.release()` and are not counted. Sent calls (including 429s and repair attempts) count once.
- **Provider header truth (clamp down only):** Only the 7 whitelisted rate-limit headers (`x-ratelimit-{limit,remaining,reset}-{requests,tokens}`, `retry-after`) are read (case-insensitive) and kept in memory. If the provider reports fewer remaining requests/tokens than local counters imply, the local bucket is clamped down; a larger provider value NEVER raises the local bucket. On 429 the affected bucket is marked exhausted until the reset/retry-after deadline.
- **Per-model buckets & fallback:** `QuotaGuard` maintains independent counters per `(provider, model)` with optional `models` fallback list and `model_limits` overrides. `select_model()` picks the first model with capacity and prints `using <model> (<primary> budget used up)` once per switch. `allow_model_fallback` and `agent_allow_fallback` (default `true`) control fallback.
- **Agent preflight & schema_version=4:** Before Step 1, `check_agent_preflight()` requires `>= 2` calls and minimum tokens on some allowed model; otherwise it exits without touching the GUI backend. `agent_log.jsonl` records `model` (`schema_version=4`) and `--agent-stats` splits tasks and `FALSE-VERIFIED`/`MISSED` by model. `ai_usage` reports per-model minute/day usage and optional `Groq reports: <N> requests left (as of <time>)` when a header is known.
