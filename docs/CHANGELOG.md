# Project Changelog



This changelog records all file additions, modifications, and deletions for each prompt step in LOCA. It is parsed and verified by `scripts/snapshot.py verify <N>`.



### Format Specification

Each prompt entry must strictly adhere to the following schema:

```markdown

## Prompt N: Name (YYYY-MM-DD)



### Created

- relative/path/to/file :: Reason for creation



### Modified

- relative/path/to/file :: Reason for modification



### Deleted

- relative/path/to/file :: Reason for deletion

```

If any section has no entries, write `- none`. Paths must use forward slashes (`/`).



## Prompt 1: Foundation (2026-11-14)



### Created

- .env.example :: Template for optional Gemini API key configuration

- .gitignore :: Git exclusion rules for virtual environment, logs, caches, and secrets

- README.md :: Project overview and PowerShell setup/execution instructions

- config/settings.toml :: Application settings, logging level, brain, and network flags

- data/private/.gitkeep :: Placeholder preserving private data storage directory

- docs/CAPABILITIES.md :: Matrix tracking planned Windows capabilities and verification states

- docs/DESIGN.md :: System architecture, contracts, pipeline, and AI working rules

- docs/ENVIRONMENT.md :: Pre-flight hardware and OS environment findings and warnings

- docs/PROGRESS.md :: 12-prompt roadmap, status tracking, and architectural decisions

- docs/PROJECT.md :: Core project scope, constraints, and non-goals

- docs/SAFETY.md :: Security level definitions and action governance framework

- docs/reference/LOCA_Guide_Plain_Language.pdf :: Copied plain-language reference guide

- docs/reference/LOCA_Guide_Technical.pdf :: Copied technical architecture reference guide

- loca/__init__.py :: Root package initialization docstring

- loca/__main__.py :: Python version check, startup banner, and entry point

- loca/agents/__init__.py :: Agents subpackage initialization docstring

- loca/agents/app_agent.py :: App agent placeholder docstring for Prompt 6

- loca/agents/file_agent.py :: File agent placeholder docstring for Prompt 7

- loca/agents/network_agent.py :: Network agent placeholder docstring for Prompt 8

- loca/agents/system_agent.py :: System agent placeholder docstring for Prompt 5

- loca/core/__init__.py :: Core subpackage initialization docstring

- loca/core/brain.py :: Online Gemini fallback placeholder docstring for Prompt 9

- loca/core/connectivity.py :: Network connectivity detector placeholder docstring for Prompt 9

- loca/core/models.py :: Data models (ToolSpec, Agent, Result) placeholder docstring for Prompt 2

- loca/core/orchestrator.py :: Central orchestrator placeholder docstring for Prompt 2

- loca/core/parser.py :: Rule-based parser placeholder docstring for Prompt 4

- loca/core/registry.py :: Tool registry placeholder docstring for Prompt 2

- loca/safety/__init__.py :: Safety subpackage initialization docstring

- loca/safety/confirmation.py :: Confirmation manager placeholder docstring for Prompt 3

- loca/safety/permissions.py :: Permissions engine placeholder docstring for Prompt 3

- loca/storage/__init__.py :: Storage subpackage initialization docstring

- loca/storage/db.py :: SQLite storage placeholder docstring for Prompt 3

- loca/ui/__init__.py :: UI subpackage initialization docstring

- loca/ui/console.py :: Console interface placeholder docstring for Prompt 2

- loca/ui/status_window.py :: GUI status window placeholder docstring for Prompt 10

- loca/ui/tray.py :: System tray icon placeholder docstring for Prompt 10

- loca/utils/__init__.py :: Utilities subpackage initialization docstring

- loca/utils/config.py :: TOML configuration loader and masked settings utility

- loca/utils/logger.py :: Rotating file and console logger utility

- loca/voice/__init__.py :: Voice subpackage initialization docstring

- loca/voice/stt.py :: Speech-to-text placeholder docstring for Prompt 11

- loca/voice/tts.py :: Text-to-speech placeholder docstring for Prompt 11

- loca/voice/wake_word.py :: Wake-word listener placeholder docstring for Prompt 11

- logs/.gitkeep :: Placeholder preserving log output directory

- requirements.txt :: Direct dependency pins for python-dotenv and pytest

- scripts/snapshot.py :: Baseline, manifest, backup, and changelog verification tool

- tests/test_config.py :: Unit tests for configuration loading, error handling, and masking

- tests/test_logger.py :: Unit tests for rotating file logger and duplicate handler prevention

- tests/test_snapshot.py :: Unit tests for snapshot manifest, backup pruning, disk space check, and verification

- tests/test_structure.py :: Unit tests for file structure, imports, and docstring-only placeholders



### Modified

- none



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 2: Core (2026-11-14)



### Created

- loca/core/builtin_agent.py :: Built-in core agent providing help, ping, and about tools

- tests/test_console.py :: Unit tests for interactive console interface and startup check flag

- tests/test_core_agent.py :: Unit tests for help, ping, and about built-in tools

- tests/test_orchestrator.py :: Unit tests for orchestrator execution, gating, and error handling

- tests/test_registry.py :: Unit tests for tool registry, argument validation, and declarations



### Modified

- README.md :: Added console interactive usage, commands, and --check documentation

- docs/DESIGN.md :: Added builtin_agent.py to structure, recorded contracts, gating, and pipeline

- docs/PROGRESS.md :: Marked Prompt 2 done and recorded decisions and deviations

- docs/SAFETY.md :: Added help, ping, and about entries to the action governance matrix

- loca/__main__.py :: Added argparse CLI supporting --check and default interactive console launch

- loca/core/models.py :: Replaced placeholder with Level, ParamSpec, ToolSpec, Result, ToolCall, Agent

- loca/core/orchestrator.py :: Replaced placeholder with Orchestrator, default gate, and logging

- loca/core/registry.py :: Replaced placeholder with Registry, validate_args, and declarations

- loca/ui/console.py :: Replaced placeholder with Console loop and shlex non-POSIX run parser

- tests/test_structure.py :: Updated placeholder list and added builtin_agent.py to required files



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 2B: Repair (2026-11-14)



### Created

- tests/conftest.py :: Pytest autouse fixture isolating test logging to temporary directory



### Modified

- docs/DESIGN.md :: Documented console terminal log silencing, test log isolation, and expanded run syntax rules

- docs/PROGRESS.md :: Added Prompt 2 repair note and decisions/deviations for fixes

- loca/ui/console.py :: Silenced console INFO logging and hardened parse_run_command with extended word characters

- loca/utils/logger.py :: Added silence_console_info function to raise StreamHandler to WARNING level

- tests/test_console.py :: Added comprehensive unit test suite covering all 14 run-syntax test cases

- tests/test_logger.py :: Added unit tests for silence_console_info idempotency and level verification



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 3: Safety and history (2026-11-15)



### Created

- loca/safety/stop.py :: Implemented StopFlag and Cancelled exception for cooperative cancellation

- tests/test_confirmation.py :: Unit tests for confirmation manager single-slot tracking and expiry

- tests/test_history.py :: Unit tests for SQLite execution history logging, schema, and concurrency

- tests/test_permissions.py :: Unit tests for permission policy evaluation, elevation, and fail-closed safety

- tests/test_stop.py :: Unit tests for StopFlag cooperative cancellation, thread safety, and reset



### Modified

- README.md :: Documented Prompt 3 completion, history/stop commands, confirmation prompt, and debug tools

- docs/DESIGN.md :: Updated directory structure with stop.py, documented pipeline, worker threads, and SQLite schema

- docs/PROGRESS.md :: Marked Prompt 3 as Done, updated decisions/deviations and test counts

- docs/SAFETY.md :: Added safety policy table, confirmation rules, stop control rules, and debug tools

- loca/__main__.py :: Initialized Database in console mode and passed to Orchestrator while keeping --check free of DB

- loca/core/builtin_agent.py :: Added wait (safe) and critical_demo (critical) debug tools with stop flag support

- loca/core/models.py :: Added Decision enum and GateDecision dataclass, and awaiting_confirmation field to Result

- loca/core/orchestrator.py :: Integrated worker threads, StopFlag, PermissionPolicy, ConfirmationManager, and SQLite history

- loca/safety/confirmation.py :: Replaced placeholder with ConfirmationManager single-slot token and expiry engine

- loca/safety/permissions.py :: Replaced placeholder with fail-closed PermissionPolicy and override elevation rules

- loca/storage/db.py :: Replaced placeholder with SQLite Database engine and HistoryEntry dataclass

- loca/ui/console.py :: Added history and stop commands, confirm (yes/no)> prompt handling, and command discard

- scripts/snapshot.py :: Excluded SQLite database files (*.db*) from manifests and backup zips

- tests/conftest.py :: Added test isolation fixture preventing pytest from creating or modifying data/loca.db

- tests/test_console.py :: Added unit tests for history, stop, confirmation prompt flow, and command discard

- tests/test_core_agent.py :: Added unit tests for wait and critical_demo specifications and execution

- tests/test_orchestrator.py :: Updated tests for worker threading, cooperative cancellation, confirmation, and history

- tests/test_snapshot.py :: Added unit test verifying exclusion of data/*.db files from manifests

- tests/test_structure.py :: Added stop.py to required files and removed permissions, confirmation, db from placeholders



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 3B: Safety repair (2026-11-15)



### Created

- none



### Modified

- README.md :: Updated console commands description for confirmation resolution and history columns

- docs/DESIGN.md :: Documented shared stop flag and build_app, grace expiry, confirmation resolution, and history table columns

- docs/PROGRESS.md :: Added Prompt 3B repair note and decisions/deviations for fixes

- docs/SAFETY.md :: Documented shared stop flag, CONTROLLED default allowance, confirmation format and resolution, and elevation removal

- loca/__main__.py :: Added build_app function sharing single StopFlag across orchestrator and CoreAgent

- loca/core/orchestrator.py :: Handled grace expiry message, late result discard, clean stop result, and confirmation format

- loca/safety/confirmation.py :: Standardized confirmation prompt format, case-insensitive yes confirmation, and cancel on any other input

- loca/safety/permissions.py :: Allowed CONTROLLED by default and eliminated unrequested runtime elevation overrides

- loca/storage/db.py :: Updated history schema with level, confirmed, ok, message columns while maintaining backward compatibility

- loca/ui/console.py :: Updated confirmation flow to cancel on non-yes input without executing typed text, and formatted local time history table

- tests/test_confirmation.py :: Added unit tests for confirmation prompt message formatting, case-insensitive yes, and cancel inputs

- tests/test_console.py :: Added unit tests for case-insensitive yes, confirmation cancelling inputs, and history columns with local time

- tests/test_orchestrator.py :: Added unit tests for shared StopFlag, builder stop within 2s, ignoring handler grace expiry and busy status, and KeyboardInterrupt

- tests/test_permissions.py :: Added unit tests for CONTROLLED default allow, confirm_controlled, and ToolSpec immutability, removing elevation overrides



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 3C: Stop control repair (2026-11-15)



### Created

- none



### Modified

- docs/DESIGN.md :: Documented worker outcome state machine and robust KeyboardInterrupt stop handling

- docs/PROGRESS.md :: Added Prompt 3C repair note and decision record for worker state machine

- loca/core/orchestrator.py :: Implemented WorkerState and worker_done event to fix premature thread liveness exit on interrupt

- loca/ui/console.py :: Protected execute and handle_text calls in console loop against unhandled KeyboardInterrupt

- tests/test_console.py :: Updated parse_run_command 14-case unit test with exact Prompt 3C task 2 input strings

- tests/test_orchestrator.py :: Added permanent interrupt stop tests covering delays of 0.05s, 0.2s, 0.5s, 1.0s and console session



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 4: Offline rule parser and natural phrasing (2026-11-15)



### Created

- tests/test_parser.py :: Unit tests for RuleParser cleaning, matching, specificity, compounds, suggestions, and self-check



### Modified

- README.md :: Documented Prompt 4 status, natural phrasing usage, compound commands, and suggestions

- docs/DESIGN.md :: Documented phrase template rules, cleaning, specificity, compound commands, suggestions, and pipeline position

- docs/PROGRESS.md :: Marked Prompt 4 complete and added decision records for rapidfuzz, templates, and carry-over evidence

- docs/SAFETY.md :: Documented parser non-bypass safety and restriction of fuzzy matching to hints

- loca/__main__.py :: Wired RuleParser and suggester into application builder

- loca/core/builtin_agent.py :: Added natural phrase templates to the five built-in core tools

- loca/core/models.py :: Added ToolSpec.phrases validation, raw_text to ToolCall, and console command protection

- loca/core/orchestrator.py :: Added suggester wiring, suggestion formatting, raw_text history tracking, and schema migration

- loca/core/parser.py :: Replaced docstring placeholder with offline RuleParser, regex compilation, cleaning, and rapidfuzz suggestions

- loca/core/registry.py :: Added cross-tool duplicate phrase rejection and all_phrases listing

- requirements.txt :: Pinned rapidfuzz dependency to installed version 3.14.6

- tests/test_console.py :: Added tests verifying free text natural phrasing and that console built-ins are never shadowed

- tests/test_core_agent.py :: Added unit test asserting phrase templates exist on all built-in core tools

- tests/test_orchestrator.py :: Added unit tests for handle_text single, compound, suggestion hints, critical stop, and validation refusal

- tests/test_registry.py :: Added unit tests for ToolSpec phrase validation rules, duplicate cross-tool phrases, and declarations

- tests/test_structure.py :: Updated placeholder and required file checks reflecting parser.py implementation



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 5A: System monitoring and diagnostics (2026-11-15)



### Created

- tests/test_system_agent.py :: Unit and integration tests for SystemAgent tools, boundaries, fake psutil, real smoke test, and phrases



### Modified

- README.md :: Documented Prompt 5A status, system monitoring phrases, and psutil dependency

- docs/CAPABILITIES.md :: Added monitoring rows for cpu, ram, disk, battery, top processes, and why slow with limits and pending status

- docs/DESIGN.md :: Documented SystemAgent, sampling helper, stop behavior, thresholds, grouping, and history flattening

- docs/PROGRESS.md :: Marked Prompt 5A complete, split Prompt 5 roadmap, and added decision records

- docs/SAFETY.md :: Added six SystemAgent monitoring tools to action governance matrix

- loca/__main__.py :: Wired SystemAgent with shared StopFlag into build_app after CoreAgent

- loca/agents/system_agent.py :: Replaced placeholder with SystemAgent implementing six safe read-only monitoring tools

- loca/ui/console.py :: Flattened whitespace in history table message display to prevent multi-line row splitting

- requirements.txt :: Pinned psutil dependency to installed version 7.2.2

- tests/test_console.py :: Updated registered tool count to 11 and added test for multi-line history flattening

- tests/test_structure.py :: Moved system_agent.py from placeholder list to required files and updated placeholder count to 10



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 5B: Volume, mute and brightness controls (2026-11-15)



### Created

- loca/agents/audio_backend.py :: Hardware audio interface using pycaw and comtypes with per-call COM threading management

- loca/agents/display_backend.py :: Display brightness interface using screen-brightness-control via WMI method and COM management

- tests/test_audio_display.py :: Unit and integration tests for audio and display tools, backends, clamping, bounds, and smoke tests



### Modified

- README.md :: Documented Prompt 5B completion, controlled actuation, volume/brightness phrases, and dependency additions

- docs/CAPABILITIES.md :: Added capability rows for volume, mute, and brightness controls with boundaries and test status

- docs/DESIGN.md :: Documented audio and display backends, COM confinement, read-back verification, bounds, and percent normalization

- docs/PROGRESS.md :: Marked Prompt 5B complete and added decisions and deviations for libraries, clamping, and exclusions

- docs/SAFETY.md :: Added 10 audio and display tools to action governance matrix with safe and controlled safety tiers

- loca/__main__.py :: Wired AudioBackend and DisplayBackend into SystemAgent inside build_app

- loca/agents/system_agent.py :: Implemented 10 audio and display tools, top_processes headers, and process exclusion

- loca/core/parser.py :: Added percent normalization converting digit followed by % to 'percent' during text cleaning

- requirements.txt :: Pinned pycaw, comtypes, and screen-brightness-control dependencies

- tests/test_console.py :: Updated registered tool count assertion to 21 tools

- tests/test_parser.py :: Added unit test asserting percent normalization in parser cleaning

- tests/test_structure.py :: Added audio_backend.py and display_backend.py to required files and updated placeholder count

- tests/test_system_agent.py :: Updated tool count to 16, total registry to 21, and added tests for headers and process exclusions



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 5D: Repair COM release order and brightness reliability (2026-11-15)



### Created

- none



### Modified

- docs/DESIGN.md :: Added Section 5.3 documentation on COM lifecycle, release order, explicit GC collection, and apartment scope rules

- docs/PROGRESS.md :: Added Prompt 5D entry and decision record for COM lifecycle repair, reproduction evidence, and brightness verification

- loca/agents/display_backend.py :: Repaired COM release order using scoped pythoncom initialization, explicit variable reference dropping, in-apartment garbage collection, and wmi.obj cleanup

- tests/test_audio_display.py :: Added test_com_release_and_collection_order verifying that references are dropped and garbage collection runs before CoUninitialize



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 5E: Real COM test, guarded pythoncom confinement and dead code cleanup (2026-11-15)



### Created

- none



### Modified

- docs/DESIGN.md :: Documented guarded pythoncom exception in display_backend.py and bans on pywintypes and wmi

- docs/PROGRESS.md :: Added Prompt 5E roadmap entry and decisions for real COM lifecycle testing, mutation proof, and confinement

- loca/agents/display_backend.py :: Guarded pythoncom import with try/except and removed dead try/except blocks around variable deletion

- tests/test_audio_display.py :: Replaced fake COM test with real monkeypatched DisplayBackend lifecycle test and extended library confinement assertions



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 5C: System agent: Settings and windows (2026-11-15)



### Created

- loca/agents/launcher.py :: Safe process launcher with immutable target table, SystemRoot resolution, argument isolation, and subprocess confinement

- loca/agents/system_windows.py :: SystemWindowsAgent providing 12 CONTROLLED tools to open fixed administrative windows and Settings pages

- tests/test_launcher.py :: Unit tests for launcher targets table, SystemRoot resolution, fake popen, error handling, and security confinement

- tests/test_system_windows.py :: Unit and integration tests for SystemWindowsAgent, phrase recognition, safety checks, and tool disabling



### Modified

- README.md :: Documented Prompt 5C completion, SystemWindowsAgent, launcher rules, disabled tools config, and 12 new phrases

- config/settings.toml :: Added [tools] disabled = [] configuration table

- docs/CAPABILITIES.md :: Added 12 capability matrix rows for administrative utility windows and Windows Settings pages

- docs/DESIGN.md :: Documented launcher, SystemWindowsAgent, tools disabling switch, and updated project directory structure

- docs/PROGRESS.md :: Marked Prompt 5C complete, updated roadmap, and added decisions for launcher, naming, disabling, and tool counts

- docs/PROJECT.md :: Added AI-behaviour acceptance criteria section and note for Prompt 9 test set

- docs/SAFETY.md :: Added launcher confinement rules, updated governance matrix with 12 CONTROLLED tools, and explained rationale

- loca/__main__.py :: Registered SystemWindowsAgent, wired disabled tools into build_app, and added startup config validation

- loca/core/orchestrator.py :: Added disabled_tools support, refusal before permission gate with refusal history auditing, and compound all-or-nothing check

- loca/utils/config.py :: Added ToolsConfig dataclass, parsed [tools].disabled, and added validate_tools_config

- tests/test_console.py :: Updated registered tool count assertion to 33 tools

- tests/test_structure.py :: Added launcher.py and system_windows.py to required files existence test



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 5G: Documentation repair of 5C (2026-11-15)



### Created

- none



### Modified

- docs/PROGRESS.md :: Recorded Prompt 5G roadmap entry and decisions for criteria alignment and guarantees separation

- docs/PROJECT.md :: Replaced acceptance criteria with six specified criteria, status, and evidence, and added Launcher guarantees heading



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 6: App agent (2026-11-15)



### Created

- loca/agents/app_index.py :: Start menu application indexing, exact and token-aware rapidfuzz resolution, and protection checks

- tests/test_app_agent.py :: Unit and integration tests for AppAgent, open_app, open_protected_app, find_app, and refresh_apps

- tests/test_app_index.py :: Unit tests for parse_start_apps, normalize, resolve thresholds, and whole-word protection



### Modified

- README.md :: Documented Prompt 6 completion, AppAgent tools, [apps] protected config, and application phrases

- config/settings.toml :: Added [apps] protected list for shells and administrative tools requiring explicit confirmation

- docs/CAPABILITIES.md :: Added matrix rows for open installed apps, open protected tools, find app, and refresh app list

- docs/DESIGN.md :: Documented app_index.py architecture, matching thresholds, memory-only caching, and rapidfuzz confinement update

- docs/PROGRESS.md :: Marked Prompt 6 complete, updated roadmap, and added decisions for two open tools, exact match, and compound isolation

- docs/PROJECT.md :: Updated acceptance criteria 1, 3, 4, and 6 with Prompt 6 evidence and 37 tool count

- docs/SAFETY.md :: Added application launch security, AppID validation rules, protected list rationale, and compound isolation

- loca/__main__.py :: Registered AppAgent with real launcher functions, passed apps config, and wired startup validation

- loca/agents/app_agent.py :: Implemented AppAgent with open_app, open_protected_app, find_app, and refresh_apps

- loca/agents/launcher.py :: Added list_start_apps with stop-aware communicate polling, launch_app via explorer, and AppID validator

- loca/utils/config.py :: Added AppsConfig dataclass, parsed [apps].protected, and added validate_apps_config

- tests/test_audio_display.py :: Updated rapidfuzz import confinement test to allow app_index.py per user approval

- tests/test_console.py :: Updated registered tool count assertion to 37 tools

- tests/test_launcher.py :: Added unit tests for validate_app_id, launch_app, and list_start_apps with stop flag

- tests/test_structure.py :: Added app_agent.py and app_index.py to required files and removed app_agent.py from placeholder list



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 6B: App agent repair (2026-11-15)



### Created

- none



### Modified

- docs/DESIGN.md :: Documented exact match and duplicate name resolution rules, tiered search ranking, and short query threshold

- docs/PROGRESS.md :: Marked Prompt 6B complete, documented Notepad dead end cause/fix, Ctrl+C stop confirmation, and search ranking

- loca/agents/app_agent.py :: Appended note on duplicate match resolution in open_app and open_protected_app

- loca/agents/app_index.py :: Preserved +, #, & in normalize, added duplicate name resolution in resolve, and implemented tiered ranking in search_apps

- tests/test_app_agent.py :: Added tests for ambiguity candidate suggested commands resolving to match and duplicate name resolution

- tests/test_app_index.py :: Updated normalize tests for +, #, &, added duplicate name tests, and added search_apps tiered ranking tests



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 5F: System agent: Power management (2026-11-17)



### Created

- loca/agents/power_agent.py :: PowerAgent implementing lock_screen, sleep, restart, shutdown, sign_out, cancel_shutdown

- loca/agents/power_backend.py :: Native Windows API bindings for lock screen and sleep via ctypes

- tests/test_power.py :: Unit and integration tests for power controls, safety levels, confirmation, exit codes, and confinement



### Modified

- README.md :: Documented Prompt 5F completion, 43 tools, Power Agent, power phrases, and compound confirmation refusal

- docs/CAPABILITIES.md :: Added 6 power management capabilities rows with safety levels, commands, and verification states

- docs/DESIGN.md :: Documented power_backend ctypes isolation, launcher power targets, launch_wait, 30s delay, and compound refusal

- docs/PROGRESS.md :: Marked Prompt 5F complete, updated roadmap to 220 tests, and recorded power safety and compound decisions

- docs/PROJECT.md :: Updated principle 7, criteria 3 & 4 with Prompt 5F evidence, 43 tool count, and 220 passing tests

- docs/SAFETY.md :: Added 6 power tools to matrix, added Section 7 power safety rules, 30s abort window, and compound refusal

- loca/__main__.py :: Registered PowerAgent in create_default_registry

- loca/agents/launcher.py :: Added 4 power targets, launch_wait with timeout, and TargetsTuple for agent target isolation

- loca/core/orchestrator.py :: Added upfront compound command refusal for CRITICAL/BLOCKED tools (Option B decision)

- tests/test_console.py :: Updated registered tool count assertion from 37 to 43

- tests/test_launcher.py :: Added launch_wait tests, updated target count to 16, and optimized security scan

- tests/test_orchestrator.py :: Updated critical compound tests to verify upfront refusal and single command confirmation

- tests/test_structure.py :: Added power_backend.py and power_agent.py to required files list



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 5H: System agent: Windows tools UAC repair (2026-11-17)



### Created

- none



### Modified

- docs/CAPABILITIES.md :: Updated Device Manager and Services launch mechanism to explorer.exe UAC hand-off

- docs/DESIGN.md :: Documented explorer.exe .msc hand-off and WinError 740 elevation error mapping

- docs/PROGRESS.md :: Recorded Prompt 5H completion, mmc.exe elevation cause, and UAC delegation decision

- docs/SAFETY.md :: Documented UAC delegation rationale and WinError 740 error handling

- loca/agents/launcher.py :: Handed devmgmt.msc and services.msc to explorer.exe and mapped WinError 740

- loca/agents/system_windows.py :: Updated success message for device manager and services to mention permission

- tests/test_launcher.py :: Added tests for explorer.exe .msc argv, WinError 740, and 10 unchanged targets

- tests/test_system_windows.py :: Added tests for new permission success message and CONTROLLED level invariant



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 7A: File agent: Read-only search and inspection (2026-11-17)



### Created

- loca/agents/file_search.py :: High-performance bounded filesystem scanner with min-heap ranking and directory exclusion

- tests/test_file_agent.py :: Tests for FileAgent tools, in-memory result retention, execution gates, and path re-validation

- tests/test_file_search.py :: Unit tests for normalize_where, symlink/junction skipping, date/size filters, and bounded caps



### Modified

- README.md :: Documented Prompt 7A completion, 48 tools, File Agent, file search/inspection phrases, and run examples

- config/settings.toml :: Added [files] section with excluded_dirs and open_allowed_extensions

- docs/CAPABILITIES.md :: Added 5 read-only file inspection capabilities with SAFE/CONTROLLED levels and verification states

- docs/DESIGN.md :: Documented Section 5 read-only File Agent, bounded scanner, and launcher reveal/open_default contracts

- docs/PROGRESS.md :: Marked Prompt 7A complete, updated roadmap to 241 tests and 48 tools, and recorded search decisions

- docs/PROJECT.md :: Updated principle 7 and criteria 3 and 6 with Prompt 7A evidence, 48 tools, and 241 passing tests

- docs/SAFETY.md :: Added 5 file tools to governance matrix and documented Section 8 file safety invariants

- loca/__main__.py :: Registered FileAgent and files config validation in create_default_registry

- loca/agents/file_agent.py :: Replaced placeholder with FileAgent exposing 5 read-only search and inspection tools

- loca/agents/launcher.py :: Added validate_file_path, reveal via explorer /select, and open_default via os.startfile

- loca/utils/config.py :: Added FilesConfig dataclass, hard-coded deny list, and validate_files_config helper

- tests/test_console.py :: Updated registered tool count assertion from 43 to 48

- tests/test_launcher.py :: Added unit tests for validate_file_path, reveal, and open_default launcher functions

- tests/test_structure.py :: Added file_search.py to required files and removed file_agent.py from placeholders



### Deleted

- none





## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 7C: File agent: Repair search and inspection (2026-11-18)



### Created

- none



### Modified

- README.md :: Documented time_limit_seconds, include_dev_folders, and list_folder show parameters with run examples

- config/settings.toml :: Added [files] dev_folders key and separated developer folders from excluded_dirs

- docs/CAPABILITIES.md :: Updated capabilities matrix for new search and folder listing parameters and dev folder skipping

- docs/DESIGN.md :: Documented default developer folder skipping, honest status banner, and new parameter contracts

- docs/PROGRESS.md :: Recorded Prompt 7C completion, 249 passing tests, and deterministic real laptop scan results

- docs/SAFETY.md :: Documented that reveal_result and open_result success messages explicitly state the target file name

- loca/agents/file_agent.py :: Added time_limit_seconds, include_dev_folders, show mode, honest banners, and file names in messages

- loca/agents/file_search.py :: Implemented default dev folder skipping, root inside dev folder rule, and dev folder counter

- loca/utils/config.py :: Added DEFAULT_DEV_FOLDERS, updated FilesConfig, and implemented dev_folders configuration validation

- tests/test_file_agent.py :: Added tests for honest incomplete banner, complete line, time limit bounds, show modes, and file names

- tests/test_file_search.py :: Added tests for default dev folder skipping, override, root inside dev folder, and skipped counter



### Deleted

- none



## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none

## Prompt 7B: File agent: Safe modifications and informative confirmations (2026-11-18)

### Created
- loca/agents/file_ops.py :: Safe non-destructive file operations with chunked binary IO, staging, space checks, and validation
- tests/test_confirm_describe.py :: Unit tests for ToolSpec describe callable and informative confirmation prompt formatting
- tests/test_file_ops.py :: Unit tests for file operations validation, space checks, staging, and security scans

### Modified
- README.md :: Documented Prompt 7B completion, 52 registered tools, file operations, and informative confirmations
- config/settings.toml :: Added protected_paths setting under [files] configuration
- docs/CAPABILITIES.md :: Added 4 file operation tools and informative confirmation capability with SAFE and CRITICAL governance
- docs/DESIGN.md :: Documented Section 5 safe file operations, staging protocol, and informative confirmation contracts
- docs/PROGRESS.md :: Marked Prompt 7B complete, updated roadmap to 276 tests and 52 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented informative confirmations, CRITICAL level for move/rename, and safe staging invariants
- loca/agents/file_agent.py :: Registered create_folder, copy_result, move_result, rename_result with describe callbacks and in-place updates
- loca/core/models.py :: Added optional describe callable field to ToolSpec model with callable validation
- loca/core/orchestrator.py :: Enhanced pending confirmation formatting to use ToolSpec.describe callback for CRITICAL tools
- loca/utils/config.py :: Added protected_paths configuration support and validation in FilesConfig
- tests/test_console.py :: Updated registered tool count assertion from 48 to 52
- tests/test_file_agent.py :: Updated tool count assertion to 9 and added tests for stale list, list_folder feed, in-place updates
- tests/test_structure.py :: Added file_ops.py to required codebase files

### Deleted
- none



## Prompt 7D: File agent: Safe soft delete & trash (2026-11-18)

### Created
- loca/agents/trash.py :: Safe soft-delete trash manager, per-drive trash, two-phase atomic status protocol, crash reconciliation, restore, and permanent empty
- tests/test_trash.py :: Comprehensive unit tests for trash operations, atomic status protocol, corrupt recovery, restore, empty, and security confinement

### Modified
- README.md :: Documented Prompt 7D completion, 56 registered tools, trash commands (delete_result, list_trash, restore_trash_item, empty_trash), phrases, and run syntax
- docs/CAPABILITIES.md :: Added 4 trash tools (delete_result, list_trash, restore_trash_item, empty_trash) with safety levels and governance
- docs/DESIGN.md :: Documented LOCA trash architecture, two-phase status protocol, manifest schema, crash recovery, and directory tree
- docs/PROGRESS.md :: Marked Prompt 7D complete with 297 tests, 56 tools, and recorded trash architectural decisions
- docs/SAFETY.md :: Documented Action Governance Matrix additions for trash tools and Section 10 on Safe Soft-Delete & Trash Governance
- loca/agents/file_agent.py :: Registered 4 trash tools, added informative delete and empty describe callbacks, and updated find_files honest match count
- loca/agents/file_ops.py :: Protected LOCA-Trash from modification and added alias plus subfolder path resolution to resolve_folder
- loca/agents/file_search.py :: Added total_matches tracking, LOCA-Trash directory skipping by name, and alias plus subfolder support in normalize_where
- tests/test_console.py :: Updated registered tool count assertion from 52 to 56
- tests/test_file_agent.py :: Updated tool count assertion from 9 to 13 and updated find_files match count assertion format
- tests/test_file_search.py :: Updated relative path error regex to match alias instruction message
- tests/test_structure.py :: Added loca/agents/trash.py to required codebase files

### Deleted
- none


## Prompt 8: Network agent (2026-11-18)

### Created
- loca/agents/network_backend.py :: Read-only network diagnostics, is_online with 10s caching, adapter enumeration, Wi-Fi status parser, and SSRF-safe public site reachability
- tests/test_network_agent.py :: Unit tests for NetworkAgent, SAFE-tier execution, phrase parsing, disabled tools, descriptions length, and stop-flag handling
- tests/test_network_backend.py :: Unit tests for network backend, connectivity caching, adapter filtering, Wi-Fi parsing, SSRF rules, and launcher configuration

### Modified
- README.md :: Documented Prompt 8 completion, 60 registered tools, network commands, phrases, and run syntax
- docs/CAPABILITIES.md :: Added 4 read-only network tools with safety tiers and Windows method documentation
- docs/DESIGN.md :: Documented network agent architecture, socket confinement, is_online gateway helper, and Repair 7D-R
- docs/PROGRESS.md :: Marked Prompt 8 complete with 324 tests, 60 tools, and recorded network architectural decisions
- docs/SAFETY.md :: Documented Section 4 Action Governance additions for network tools and Section 11 on Read-Only Network Diagnostics & SSRF Security
- loca/__main__.py :: Wired NetworkAgent into create_default_registry
- loca/agents/file_agent.py :: Repaired 7D-R empty_trash describe and handler for dynamic manifest count, aliased _format_size to file_ops
- loca/agents/file_ops.py :: Added shared format_size function for unified byte size formatting across agents
- loca/agents/launcher.py :: Added run_wlan_interfaces and READ_ONLY_COMMANDS table for netsh wlan show interfaces
- loca/agents/network_agent.py :: Implemented NetworkAgent with 4 SAFE tools (check_internet, network_info, wifi_status, check_site)
- loca/agents/trash.py :: Updated to import and use shared format_size from file_ops
- tests/test_audio_display.py :: Updated psutil allowlist to include network_backend.py and added socket confinement check
- tests/test_console.py :: Updated registered tool count assertion from 56 to 60
- tests/test_file_agent.py :: Added test for shared format_size consistency
- tests/test_structure.py :: Added network_backend.py and network_agent.py to required files and removed placeholder assertion
- tests/test_trash.py :: Updated empty_trash tests to verify Repair 7D-R live manifest dynamic empty description and n validation

### Deleted
- none


## Prompt 8B: Network agent repair (2026-11-18)

### Created
- none

### Modified
- docs/CAPABILITIES.md :: Updated network_info and wifi_status method constraints, marking on-device verification as yes
- docs/PROGRESS.md :: Marked Prompt 8B complete with 326 tests and recorded architectural decisions for adapter heuristics and Wi-Fi parsing
- loca/agents/network_agent.py :: Formatted adapter output with single virtual tag, 169.254 masking, speed filtering, and band reporting
- loca/agents/network_backend.py :: Added VirtualBox 192.168.56.0/24 heuristic, Local Area Connection* virtual keyword, speed filtering, exact SSID matching, and location guidance
- tests/test_network_agent.py :: Added unit tests for adapter formatting, single virtual word rule, Wi-Fi band reporting, location guidance, and security scans
- tests/test_network_backend.py :: Added unit tests for adapter classification, 4294/100000 Mbps filtering, Fixture A location permission, and Fixture B AP BSSID isolation

### Deleted
- none


## Prompt 9A: AI brain core using Groq (2026-11-28)

### Created
- loca/core/llm_client.py :: Standard-library urllib Groq Cloud provider with HTTPS and api.groq.com host allowlist, error mappings, key redaction, and FakeProvider
- loca/core/quota.py :: Sliding-window per-minute limits and persistent daily token and call limits with atomic commits, rollover, and corrupt file recovery
- tests/test_brain.py :: Unit tests for rules-first, learned replay, offline checks, clarifying questions, confirmation flows, and declaration size
- tests/test_llm_client.py :: Unit tests for GroqProvider host allowlist, auth header, payload formatting, error mappings, key scrubbing, and FakeProvider
- tests/test_quota.py :: Unit tests for minute and day call/token budgets, pre-reservation, token adjustment, midnight rollover, and corrupt recovery

### Modified
- .env.example :: Template listing GROQ_API_KEY, MISTRAL_API_KEY, CEREBRAS_API_KEY, OPENROUTER_API_KEY with empty values and no real keys
- README.md :: Documented Prompt 9A completion, Groq AI brain fallback, setup instructions, and console commands
- config/settings.toml :: Added [brain] order, timeout_seconds, declaration_mode, and [brain.providers.groq] budget settings
- docs/CAPABILITIES.md :: Added AI intent routing, learned replay cache, and quota guard capabilities matrix rows
- docs/DESIGN.md :: Documented AI brain architecture, Groq provider, propose-validate-execute boundary, and rate limits note
- docs/PROGRESS.md :: Marked Prompt 9A complete with 364 tests and recorded Groq-first architectural decisions
- docs/SAFETY.md :: Documented Section 12 on AI Brain Core & Groq Security Framework
- loca/__main__.py :: Wired GroqProvider, QuotaGuard, and Brain into Orchestrator in build_app
- loca/core/brain.py :: Implemented Brain coordinator managing declarations, learned replay cache, clarifying question context, and model proposals
- loca/core/orchestrator.py :: Added minimal fallback integration calling self.brain.handle when RuleParser yields no match and recording successes
- loca/ui/console.py :: Updated brain command to display provider status lines, connectivity, key presence, quota metrics, and learned example counts
- loca/utils/config.py :: Added ProviderConfig, BrainConfig, provider_status_lines, and banner formatting
- tests/test_audio_display.py :: Added urllib confinement check ensuring urllib is imported strictly within loca/core/llm_client.py
- tests/test_structure.py :: Added brain.py, llm_client.py, and quota.py to required codebase files and removed brain.py from placeholders

### Deleted
- none

## Prompt 9R: AI brain repair (2026-12-02)

### Created
- none

### Modified
- .env.example :: Removed MISTRAL_API_KEY, CEREBRAS_API_KEY, and OPENROUTER_API_KEY; left GROQ_API_KEY only
- README.md :: Updated brain console command description to include next call availability wait line
- config/settings.toml :: Set [brain] order = ["groq"] only and updated max_tokens_per_minute comment with measured cost (~2,640 tokens/call)
- docs/CAPABILITIES.md :: Updated ai_intent_routing and quota_guard capabilities for null-arg filtering, wait calculation, specific limit messages, and calibrated estimation
- docs/DESIGN.md :: Replaced older provider note with single Groq; (later: other providers) note
- docs/PROGRESS.md :: Added 9R | AI brain repair row for Prompt 9R (repair of 9A) and cleaned up Groq-only notes
- docs/SAFETY.md :: Updated Section 12.5 Quota Guard documentation for 7,000 TPM cap, calibrated estimation, null-arg stripping, and specific limit messages
- loca/__main__.py :: Updated QuotaGuard fallback default from 6000 to 7000 tokens/minute
- loca/core/brain.py :: Added parameter-minimalism instruction line, stripped None/null args before validate_args, and wired prompt_tokens calibration
- loca/core/llm_client.py :: Added prompt_tokens field to BrainResult and populated it from Groq usage responses
- loca/core/quota.py :: Added differentiated limit messages with sliding-window wait math, get_minute_wait_seconds(), calibrated estimate_tokens(), and 7000 TPM default
- loca/ui/console.py :: Added Next call possible line to the brain status command
- loca/utils/config.py :: Restricted DEFAULT_ORDER and SUPPORTED_PROVIDERS to groq with fail-closed validation and 7000 TPM default
- tests/conftest.py :: Added autouse isolate_brain_and_network fixture redirecting brain data files to tmp_path, blocking real .env and HTTP calls, and defaulting brain.enabled to False (authorized scope extension)
- tests/test_brain.py :: Added tests for system instruction sentence, null-arg filtering, apps above 50mb before/after behavior, and build_app isolation with fake .env
- tests/test_config.py :: Updated tests for Groq-only defaults, .env.example, and added fail-closed checks for removed/unsupported providers
- tests/test_console.py :: Updated test_console_brain_command for Groq-only output and Next call possible line
- tests/test_quota.py :: Updated limit message assertions and added fake-clock wait tests, blocked-counter invariance, and calibrated estimation tests

### Deleted
- none

## Prompt 9S: AI brain argument and replay repair (2026-12-02)

### Created
- none

### Modified
- docs/PROGRESS.md :: Added 9S | AI brain argument & replay repair row for Prompt 9S (repair of 9R)
- docs/SAFETY.md :: Updated Section 12.5 argument-handling note for ToolCall.args, display summary, and replay cache null stripping
- loca/core/brain.py :: Added strip_none_args helper and stripped None/null values from ToolCall.args, display summary, replay cache validation, and learned-example recording
- tests/test_brain.py :: Updated test_apps_above_50mb_before_and_after_fix_a for non-None ToolCall.args and added tests for exact device evidence find_files reply, string None/null numeric refusal, and replay cache null stripping

### Deleted
- none

## Prompt 9B: On-the-spot action lane (2026-12-02)

### Created
- data/lane_log.jsonl :: Event log created during Task E real-device check recording routed, blocked, and executed on-the-spot actions
- data/lane_skills.jsonl :: Learned on-the-spot action skill cache populated and replayed during Task E real-device check
- loca/agents/action_agent.py :: Registered SAFE run_read_action and CRITICAL run_change_action tools with verbatim describe confirmation and defense-in-depth re-classification
- loca/agents/action_runner.py :: Isolated PowerShell runner using stdin (-NoProfile -NonInteractive -Command -), secret env scrubbing, CREATE_NO_WINDOW, 30s timeout, and 64 KB output cap
- loca/core/skills.py :: SkillStore managing learned lane skills and capped JSONL event logs with atomic writes
- loca/safety/action_policy.py :: Deterministic fail-closed ActionPolicy classifying proposed PowerShell scripts into NEVER, READ-ONLY, or CHANGE
- tests/test_action_agent.py :: Unit tests for run_read_action, run_change_action, verbatim confirmation lengths, [lane] config validation, and argument safety
- tests/test_action_policy.py :: Comprehensive unit and fuzz tests for ActionPolicy NEVER/READ-ONLY/CHANGE classification, normalizer, and extra_blocked
- tests/test_action_runner.py :: Static and mocked unit tests for ActionRunner argv, stdin execution, env scrubbing, timeout tree-kill, and 64 KB output capping
- tests/test_skills.py :: Unit tests for SkillStore persistence, replay re-classification, CHANGE replay confirmation, 200-char history truncation, and prompt token budget

### Modified
- README.md :: Documented Prompt 9B completion, 62 registered tools, and on-the-spot PowerShell action lane
- config/settings.toml :: Added [lane] configuration section (enabled, timeout_seconds, extra_blocked, max_script_chars)
- data/brain_examples.jsonl :: Updated during Task E real-device check when Groq-routed queries saved learned examples
- data/brain_usage.json :: Updated during Task E real-device check tracking real Groq call and token usage
- docs/CAPABILITIES.md :: Added action_lane capability with SAFE/CRITICAL governance and NEVER block rules
- docs/DESIGN.md :: Documented Section 13 On-the-spot action lane architecture, ActionPolicy, ActionRunner, SkillStore, and confirmation flow
- docs/PROGRESS.md :: Added Prompt 9B row, marked complete with 402 passing tests and 62 tools, and recorded architectural decisions
- docs/SAFETY.md :: Documented Section 13 on-the-spot PowerShell lane classification, blocked patterns, env scrubbing, and 1,500/2,000-char review rule
- loca/__main__.py :: Registered ActionAgent in create_default_registry and wired action_runner, action_policy, skill_store, and clock_fn in build_app
- loca/core/brain.py :: Added run_action meta-tool declaration, internal action exclusion, maxLength schema emission, learned lane skill lookup/re-classification, and action routing
- loca/core/models.py :: Allowed positive integer maximum up to 10,000 on str ParamSpec lines 95-97 for 9B script parameter (authorized scope extension)
- loca/core/orchestrator.py :: Added 200-char script history truncation and 2,000-char confirmation ceiling for run_change_action only (authorized scope extension)
- loca/core/registry.py :: Respected ParamSpec.maximum for str parameters and enforced 10,000-char registration ceiling (authorized scope extension)
- loca/utils/config.py :: Added LaneConfig dataclass and fail-closed [lane] validation (max timeout 60s, max_script_chars 4000)
- tests/conftest.py :: Redirected SkillStore files and ActionRunner.work_dir to tmp_path and blocked uninjected real PowerShell execution in tests
- tests/test_audio_display.py :: Updated subprocess allowlist from launcher.py only to (launcher.py, action_runner.py) (authorized scope extension)
- tests/test_brain.py :: Added unit test verifying str ParamSpec.maximum exports JSON schema maxLength and length description
- tests/test_console.py :: Updated registered tool count assertion from 60 to 62
- tests/test_file_agent.py :: Updated subprocess allowlist from launcher.py only to (launcher.py, action_runner.py) (authorized scope extension)
- tests/test_file_ops.py :: Updated subprocess allowlist from launcher.py only to (launcher.py, action_runner.py) (authorized scope extension)
- tests/test_launcher.py :: Updated subprocess allowlist from launcher.py only to (launcher.py, action_runner.py) (authorized scope extension)
- tests/test_power.py :: Updated subprocess allowlist from launcher.py only to (launcher.py, action_runner.py) (authorized scope extension)
- tests/test_registry.py :: Added tests for str ParamSpec default 500 cap, custom maximum, 10,000 ceiling, and ParamSpec str maximum construction rules
- tests/test_structure.py :: Added the four Prompt 9B source files to required codebase files
- tests/test_trash.py :: Updated subprocess allowlist from launcher.py only to (launcher.py, action_runner.py) (authorized scope extension)

### Deleted
- none

## Prompt 9T: Action lane safety and honesty repair (2026-12-02)

### Created
- none

### Modified
- data/brain_examples.jsonl :: Updated externally by live interactive LOCA runs on the device at 20:07:50 and 20:17:41 (recorded in logs/loca.log; pytest isolation never modifies data/)
- docs/CAPABILITIES.md :: Updated on_the_spot_actions and learned_actions limits stating the lane cannot prove success and native silent-failure caveats
- docs/DESIGN.md :: Updated Section 8 for recursive classification, 50-level nesting limit, honest output, confirm-to-save CHANGE skills, and forget commands
- docs/PROGRESS.md :: Added 9T row (2026-12-02, 418 tests passing) and Prompt 9T architectural decisions
- docs/SAFETY.md :: Updated Section 13 with recursive classification, netsh rules, native allowlist, honest output, AI secret warning, confirm-to-save learning, and forget
- loca/agents/action_agent.py :: Replaced "Action completed successfully." with honest exit-code/stdout/stderr formatting, native empty-output warning, and AI literal-secret confirmation warning
- loca/agents/action_runner.py :: Marked exit-code 0 with non-empty stderr as a failed/problem result preserving bounded stdout/stderr
- loca/core/brain.py :: Added no-invented-values rule to SYSTEM_INSTRUCTION, disabled automatic saving of CHANGE skills, and added record_confirmed_change, forget_sentence, and forget_last
- loca/core/skills.py :: Added atomic JSONL entry lookup and removal helpers (remove_sentence_from_jsonl, last_entry_info, remove_last_entry_from_jsonl) and SkillStore removal methods
- loca/safety/action_policy.py :: Implemented recursive structural block/subexpression/here-string scanner, 50-level depth limit, netsh firewall/winhttp/portproxy NEVER rules, bounded native read allowlist excluding getmac, and contains_literal_secret/is_native_command helpers
- loca/ui/console.py :: Added post-CHANGE "Did that do what you wanted? (yes/no)>" ConfirmationManager gate, "forget last" / "forget <exact sentence>" commands, and help listing
- tests/test_action_agent.py :: Added tests for SYSTEM_INSTRUCTION no-invented-values rule, honest exit/stderr/native formatting, secret warning, and 2,000-char ceiling
- tests/test_action_policy.py :: Added tests for all 6 wrapped NEVER forms, top-level/nested alias bypasses, hotspot netsh classification, native read bounds/getmac exclusion, random nesting fuzz, and >50 nesting refusal
- tests/test_action_runner.py :: Added test verifying exit-code 0 with non-empty stderr is treated as a problem
- tests/test_console.py :: Updated help/shadow checks and added tests for "Did that do what you wanted? (yes/no)>" confirm-to-save and forget last / forget <exact sentence>
- tests/test_skills.py :: Added tests verifying CHANGE actions do not auto-save while clean READ-ONLY actions do

### Deleted
- none

## Prompt 9C: Answer from results (2026-12-03)

### Created
- loca/core/answers.py :: Qualification gate, pre-send redaction (<user>, [removed], blank-line collapse, >50% refusal), [truncated] capping, ANSWER_SYSTEM_INSTRUCTION, and user prompt builder
- tests/test_answers.py :: Comprehensive fake-only tests for config fail-closed validation, answer_from_results=false parity, qualification, redaction, text-only second call, injection defense, budget/error fallback, and orchestrator callback isolation

### Modified
- README.md :: Documented optional [brain].answer_from_results setting, redaction rules, details command, and privacy boundaries
- config/settings.toml :: Added [brain] answer_from_results = false, answer_max_output_chars = 3000, and real-registry answer_tools list
- data/lane_skills.jsonl :: Updated externally by live interactive LOCA session (user ran forget last at 07:59:17 after 07:55:09 hostname run, while pytest isolation never touched data/)
- docs/CAPABILITIES.md :: Added answer_from_results capability row noting cost of second call and Verified on device: pending
- docs/DESIGN.md :: Documented Section 9 Answer From Results architecture and added answers.py to directory tree
- docs/PROGRESS.md :: Added 9C row (2026-12-03, 431 tests passing) and Prompt 9C architectural decisions
- docs/SAFETY.md :: Updated Section 12.2 stating narrow opt-in relaxation for redacted, allowlisted system results via text-only second call
- loca/core/brain.py :: Read answer_* settings cleanly, tracked last plan metadata, and added answer_from_result second-round orchestrator hook preserving Call 1 calibration
- loca/core/llm_client.py :: Added text-only answer_text path (shared _send_chat_payload helper) sending NO tools and NO tool_choice fields
- loca/core/orchestrator.py :: Added single pre-authorized optional post-execution callback on_brain_result strictly for brain-originated single calls
- loca/ui/console.py :: Kept capped raw output for new "details" command, printed (AI answer) first with <=10-line raw results below, and listed "details" in help
- loca/utils/config.py :: Added answer_from_results, answer_max_output_chars (max 6000), and answer_tools defaults with fail-closed validation on [brain] keys, types, and forbidden tools
- tests/test_brain.py :: Added end-to-end second-round answer test for share-safe vs disallowed read actions and verified RuleParser.self_check()
- tests/test_console.py :: Added tests for "details" command, <=10 vs >10 line answer display, help listing, and details builtin protection
- tests/test_llm_client.py :: Added test verifying GroqProvider.answer_text omits tools/tool_choice, ignores unexpected tool_calls, caps at 500 chars, and never leaks key
- tests/test_quota.py :: Added test verifying second-call real-text token estimation and Call 1/Call 2 quota tracking

### Deleted
- none

## Prompt 9U: Crash repair and console safety net (2026-12-03)

### Created
- tests/test_crash_9u.py :: Crash reproduction ("is edge opened" -> top_processes), opaque Result.data tests, all-62-tools fake-backend brain/9C test, and Console.start() catch-all safety net tests

### Modified
- docs/DESIGN.md :: Documented Section 9 opaque Result.data rule and Console.start() outermost exception boundary
- docs/PROGRESS.md :: Added 9U row (2026-12-03, 504 tests passing) and Prompt 9U architectural decisions
- docs/SAFETY.md :: Added Section 14 Crash Safety Net & Opaque Result Boundaries
- loca/core/orchestrator.py :: Treated Result.data as completely opaque on 9C answer merge (dict shallow-copy merge only, preserving non-dict .data untouched while saving _last_answer_raw_output for details)
- loca/ui/console.py :: Added Console.start() catch-all logging tracebacks strictly to file handlers, cancelling pending confirmations, keeping KeyboardInterrupt/stop intact, and preserving details for non-dict Result.data
- tests/test_answers.py :: Tested BrainConfig and minimal-TOML answer_from_results=False default without depending on local config/settings.toml overrides

### Deleted
- none

## Prompt 9V: Brain accuracy and replay answer repair (2026-12-03)

### Created
- tests/test_accuracy_9v.py :: Added unit and integration tests for 9V SYSTEM_INSTRUCTION & 5,500-token ceiling, ANSWER_SYSTEM_INSTRUCTION partial-list guard, count/limit partial markers & banner preservation, HTTP no-tools/partial-marker payload, and learned phrase / READ-ONLY skill replay answers (incl. budget block & setting=false)

### Modified
- docs/CAPABILITIES.md :: Updated answer_from_results, learned_phrases_replay, on_the_spot_actions, and learned_actions limits for partial-list notes, replay second calls, and model misreading caveats
- docs/DESIGN.md :: Updated Section 9 Answer From Results architecture with 9V direct-selection rule, partial-list marker, replay answers, and honest limits
- docs/PROGRESS.md :: Added 9V row (2026-12-03, 517 tests passing) and Prompt 9V architectural decisions
- docs/SAFETY.md :: Updated Section 12.2 with 9V partial-list guard, LOCA limit marker, completeness banner preservation, and replay second-call boundaries
- loca/core/answers.py :: Updated ANSWER_SYSTEM_INSTRUCTION partial-list guard, added SIZE_LIMIT_PARAM_NAMES/get_result_limit and LOCA partial-list note in build_answer_user_message, preserved trailing completeness banners on truncation, and enabled qualifies_for_answer for learned replays under 9C rules
- loca/core/brain.py :: Appended exact-answer rule to SYSTEM_INSTRUCTION, passed get_result_limit(tool_args) to build_answer_user_message, and formatted learned replay answers as (learned) ... then (AI answer) ... then raw output under 9C display rules
- tests/test_answers.py :: Updated test_qualification_table_tools_sources_and_lane_scripts assertion where is_learned=True previously returned False in 9C (now True when answer_from_results=True and source='brain', per 9V Task 6)

### Deleted
- none

## Prompt 9W: Action lane and learning repair (2026-12-03)

### Created
- tests/test_repair_9w.py :: Tests for exact normalized replay equality, 45-case extended READ-ONLY if/else grammar & fuzz, MainWindowTitle instruction & 5,500-token ceiling, first-sentence partial-tool limits in compact declarations, info-confirmation learning vs non-info auto-save & CHANGE prompts, quoted/case/whitespace forget normalization, forget all atomic clear, and unmatched forget message

### Modified
- data/brain_examples.jsonl :: Updated externally by live interactive LOCA session on user device (never modified by pytest isolation)
- data/brain_usage.json :: Updated externally by live interactive LOCA session quota counters on user device (never modified by pytest isolation)
- docs/CAPABILITIES.md :: Updated learned_phrases_replay, on_the_spot_actions, and learned_actions rows for exact replay equality, extended READ-ONLY grammar, info-confirmation saving, and forget all
- docs/DESIGN.md :: Updated Section 8 for extended READ-ONLY grammar, MainWindowTitle guidance, three-tier learning confirmation rules, and forget all
- docs/PROGRESS.md :: Added 9W row (2026-12-03, 524 tests passing) and Prompt 9W architectural decisions
- docs/SAFETY.md :: Documented exact normalized replay cache, extended fail-closed READ-ONLY grammar, confirmation-gated info learning rules, and forget all
- loca/agents/app_agent.py :: Updated find_app first-sentence description (<=120 chars) to state its top-8 Start menu limit and that it does not check running processes
- loca/agents/file_agent.py :: Updated find_files and list_folder first-sentence descriptions (<=120 chars) to state limit/partial/truncated bounds
- loca/agents/system_agent.py :: Updated top_processes first-sentence description (<=120 chars) to state top-N CPU/memory limit and inability to check one named running program
- loca/core/brain.py :: Added MainWindowTitle open-window rule to SYSTEM_INSTRUCTION, enforced exact normalized lookup in _check_replay_cache, stopped auto-saving info tools/READ-ONLY scripts (staging pop_pending_info_learn/save_confirmed_info), and added count_all_learned and forget_all
- loca/core/skills.py :: Enforced exact normalized comparison in lookup_skill and added atomic count_entries_in_jsonl, clear_all_entries_from_jsonl, count_skills, and clear_all_skills helpers
- loca/safety/action_policy.py :: Extended fail-closed READ-ONLY grammar to allow single safe if/else literal Write-Output/Write-Host scripts, -ErrorAction (SilentlyContinue/Stop/Ignore), .Count/.Length, $_.MainWindowTitle, and literal filter comparisons while keeping NEVER checks recursive
- loca/ui/console.py :: Added "Was that answer right? (yes/no)>" confirmation for info answers/READ-ONLY scripts (preserving details access), stripped surrounding matching quotes in forget <sentence>, added "forget all" confirmation & atomic clear, help listing, and "No learned entry for that sentence." when unmatched
- tests/test_console.py :: Updated unmatched forget assertion to match "No learned entry for that sentence." per Prompt 9W Task 6
- tests/test_skills.py :: Updated two pre-9W READ-ONLY auto-save tests to reflect 9W Task 6(b) requirement that READ-ONLY lane scripts require explicit info-learn confirmation rather than auto-saving inside handle_text

### Deleted
- none

## Prompt 9X: Action lane grammar, shared normalization, and instruction repair (2026-12-03)

### Created
- tests/test_repair_9x.py :: Tests for verbatim Task A & Task F SYSTEM_INSTRUCTION and <= 5,500 token budget, compact & full limited-tool descriptions, shared normalize_sentence identity & quote/case/space forget variants, and 85-case + fuzz extended Task E READ-ONLY grammar and path literal fail-closed rules

### Modified
- data/brain_examples.jsonl :: Updated externally by live interactive LOCA session on user device before 9X completion (never modified by pytest isolation)
- data/brain_usage.json :: Updated externally by live interactive LOCA session quota counters on user device before 9X completion (never modified by pytest isolation)
- data/lane_log.jsonl :: Updated externally by live interactive LOCA session on user device before 9X completion (never modified by pytest isolation)
- data/lane_skills.jsonl :: Updated externally by live interactive LOCA session on user device before 9X completion (never modified by pytest isolation)
- docs/CAPABILITIES.md :: Updated on_the_spot_actions row for multi-statement extended READ-ONLY grammar, depth/statement caps, and literal path rules
- docs/DESIGN.md :: Updated Section 8 On-the-Spot Action Lane Architecture with shared normalize_sentence, Task F guidance, and extended Task E READ-ONLY grammar
- docs/PROGRESS.md :: Added 9X row (2026-12-03, 527 tests passing) and Prompt 9X architectural summary
- docs/SAFETY.md :: Updated Section 13.2 READ-ONLY extended grammar and fail-closed literal path / Get-ChildItem rules
- loca/core/brain.py :: Imported shared normalize_sentence from loca.core.skills and appended Task F typo-correction sentence to SYSTEM_INSTRUCTION (5,205 <= 5,500 est. tokens)
- loca/core/skills.py :: Renamed _normalize_sentence to public shared normalize_sentence (keeping _normalize_sentence alias)
- loca/safety/action_policy.py :: Extended fail-closed READ-ONLY grammar (local plain vars, if/elseif/else, try/catch/finally, foreach, safe expandable "$var"/"$var.Prop" strings, comparison/logical operators, [int]/[string] casts, <= 6 depth, <= 50 statements) and enforced fail-closed literal-path-only checks for Get-Content/Item/ItemProperty and literal-resolved Get-ChildItem
- loca/ui/console.py :: Updated _handle_forget_command to normalize all/last/target sentence using shared normalize_sentence from loca.core.skills after stripping matching outer quotes
- tests/test_action_policy.py :: Replaced two pre-9X grammar CHANGE assertions ('Get-Date; Get-Process' and '$x = Get-Date', now valid READ-ONLY under Task E) with genuine CHANGE cases ('while ($true) { Get-Date }' and '$global:x = Get-Date')
- tests/test_repair_9w.py :: Replaced six pre-9X single-if CHANGE assertions (multi-statement if/else, elseif, seq if+stmt, $true, foreach) with genuine 9X CHANGE cases under Task E

### Deleted
- none

## Prompt 10: Tray icon and status window (2026-12-03)

### Created
- loca/ui/window.py :: Added compact tkinter window (tkinter confined here) sharing Console's FrontEnd handle_line/confirmation/stop pipeline via worker thread + queue polling, 20,000-char truncation, 500-line cap, 30s countdown banner, hide-on-close, safe Quit, and zero-network/zero-brain 5s status strip
- loca/utils/single_instance.py :: Added exclusive non-blocking msvcrt file lock (msvcrt confined here) on data/loca.lock shared by console and --tray modes without blocking on stale crashed-process lock files
- tests/test_single_instance.py :: Added unit tests for single-instance lock contention, release cleanup, stale lock recovery, duplicate CLI/tray exit 0 without data mutation, and msvcrt confinement
- tests/test_tray.py :: Added unit tests with fake pystray/PIL for in-memory Pillow icon generation, detached start, 4-item tray menu callbacks, clean stop, and pystray/PIL confinement
- tests/test_window.py :: Added headless fake-tk unit tests for shared FrontEnd handle_line call, typed-yes CRITICAL & info-learn confirmations with expiry/countdown, AST no-auto-confirm scan, Stop/hide/Quit lifecycle, zero-network/zero-brain status strip, 20k truncation, 500-line cap, plain error fallback, global hotkey/startup/tkinter/psutil confinement, and RuleParser.self_check

### Modified
- README.md :: Documented how to launch python -m loca --tray, optional manual Windows Startup instructions, and --tray-smoke
- data/brain_usage.json :: Initialized/refreshed on live Task A.2/E subprocess startup check outside pytest (PRE/POST pytest hashes identical)
- data/lane_log.jsonl :: Touched on live Task A.2/E subprocess startup check outside pytest (PRE/POST pytest hashes identical)
- docs/CAPABILITIES.md :: Added tray_icon and window rows with honest limits and pending device verification
- docs/DESIGN.md :: Updated directory layout and added Section 10 System Tray Icon & Compact Window Architecture including measured console and tray RSS memory
- docs/PROGRESS.md :: Marked Prompt 10 Done (2026-12-03, 541 tests passing) and added Prompt 10 architecture notes
- docs/SAFETY.md :: Added Section 15 System Tray Icon & Compact Window Security Controls (no auto-confirm, single-instance lock, no hotkeys/auto-start/listener, safe Quit, UI confinement)
- loca/__main__.py :: Added --tray and --tray-smoke flags, SingleInstanceLock guard for both console and tray modes, and lazy tray/window wiring cleanly keeping console default unchanged
- loca/ui/console.py :: Extracted @runtime_checkable FrontEnd protocol and handle_line/get_prompt/request_stop/cancel_pending methods shared identically by Console.start() and LocaWindow
- loca/ui/tray.py :: Implemented LocaTray in existing Prompt 1 placeholder module using in-memory Pillow icon drawing and pystray detached 4-item menu (pystray and PIL confined here)
- requirements.txt :: Pinned pystray==0.19.5 and Pillow==13.0.0
- tests/test_structure.py :: Updated section-D required files for window.py, tray.py, and single_instance.py and removed implemented tray.py from docstring-only placeholder list

### Deleted
- none

## Prompt 10A: Tray and window repair (2026-12-03)

### Created
- none

### Modified
- docs/SAFETY.md :: Updated Section 15 for independent status strip telemetry, Ctrl+C clean exit rules, startup banner clarification, and 60-second status error rate limiting
- loca/__main__.py :: Injected independent SystemAgent(stop_flag=None) status monitor for tray window, suppressed CLI startup banner in tray/tray-smoke modes while keeping it for --check/console, and caught KeyboardInterrupt across full lifecycle to print 'LOCA stopped.', cancel pending, trigger StopFlag, flush logs, remove tray, and release data/loca.lock
- loca/ui/console.py :: Separated KeyboardInterrupt from EOFError in Console.start() to cancel pending confirmation, trigger StopFlag, flush logs, and print 'LOCA stopped.' cleanly without traceback
- loca/ui/window.py :: Decoupled status strip from orchestrator/stop_flag/history via injected status_agent with 60s rate-limited file-only error logging, and caught KeyboardInterrupt in LocaWindow.start() for clean quit + 'LOCA stopped.'
- tests/test_window.py :: Added Prompt 10A gap tests for status-strip independence & 60s error rate-limiting, FakeActionRunner CRITICAL confirmation in window, Ctrl+C clean exit in console/window/main, queue-driven 20k truncation/500-line cap/post-error continuation, Stop button callback, and expanded startup/hotkey scans

### Deleted
- none

## Prompt 10C: Brain evaluation harness (2026-12-06)

### Created
- eval/results/report_20261206_125916.md :: Markdown summary and per-item proposal table from single --limit 3 real run (id=1 saved before minute quota stop)
- eval/results/run_20261206_125916.jsonl :: JSONL record from single --limit 3 real dry-run evaluation (never executed anything)
- scripts/eval_brain.py :: Dry-run brain proposal evaluation harness over eval/eval_set.json (RuleParser + single Brain.handle call with temporary empty learning files, real QuotaGuard, zero execution, 6 deterministic checks)
- tests/test_eval_harness.py :: Fake-provider tests for zero execution, unchanged data files, resume & --start-after, quota limit stop, all 6 automatic checks, report output, malformed JSON error handling, confinement, and RuleParser.self_check

### Modified
- data/brain_usage.json :: Updated by real QuotaGuard during single --limit 3 real dry-run evaluation (PRE/POST pytest hashes identical)
- docs/CAPABILITIES.md :: Added eval_harness row with dry-run limits and pending status
- docs/DESIGN.md :: Added Section 11 Brain Proposal Evaluation Harness architecture
- docs/PROGRESS.md :: Updated 10 row note (10A count) and added Prompt 10C Done row (549 tests passing) and architectural summary
- docs/SAFETY.md :: Added Section 16 Evaluation Harness Safety Controls (zero execution, data/secret isolation, urllib confinement)

### Deleted
- none

## Prompt 11: Push-to-talk speech input (2026-12-07)

### Created
- loca/voice/guard.py :: Added VoiceGuard tracking per-minute and daily voice STT calls lazily in data/voice_usage.json (separate from token QuotaGuard)
- loca/voice/recorder.py :: Added MicRecorder using sounddevice.RawInputStream (16 kHz, mono, int16, no numpy), in-memory WAV via stdlib wave, peak/RMS silence detection, plain device/permission errors, and guaranteed stream closing (sounddevice strictly confined here)
- tests/test_stt_client.py :: Added fake-HTTP tests for Groq Whisper multipart format, model/file/prompt/auto-language, host allowlist, Authorization-header-only key, and plain errors without key/body leakage
- tests/test_voice_guard.py :: Added fake-clock tests for lazy voice_usage.json creation, per-minute/daily limits and midnight rollover, and fail-closed voice settings validation
- tests/test_voice_recorder.py :: Added fake-sounddevice tests for max-second cap, silence skip, stream closing on error/stop, in-memory WAV without disk files, duration/outcome-only logging, --mic-test CLI, and sounddevice/numpy confinement

### Modified
- README.md :: Documented how to enable push-to-talk voice in config/settings.toml, Windows Microphone privacy permission check, --mic-test, and Tamil script behavior
- config/settings.toml :: Added [brain] voice defaults (voice_enabled=false, voice_max_seconds=15, voice_calls_per_minute=6, voice_calls_per_day=100, voice_language="auto")
- docs/CAPABILITIES.md :: Added voice_input row with honest limits and pending device verification status
- docs/DESIGN.md :: Updated dependency/directory tree notes and added Section 12 Push-to-Talk Speech Input architecture
- docs/PROGRESS.md :: Marked Prompt 11 Done (2026-12-07, 563 tests passing) and recorded architectural decisions
- docs/SAFETY.md :: Added Section 17 Push-to-Talk Voice Input Safety Controls (typed confirmations only, disabled Mic states, no auto-submit/wake-word/hotkey, audio sent to Groq and unverified retention)
- loca/__main__.py :: Added --mic-test option (no network, no disk writes) and wired voice settings into LocaWindow in --tray/--tray-smoke modes
- loca/core/llm_client.py :: Shared endpoint POST/error helper and added GroqProvider.transcribe and transcribe(...) for manual stdlib multipart/form-data upload to Groq Whisper
- loca/ui/window.py :: Added push-to-talk Mic button, Recording.../Transcribing... indicator, first-use notice, disabled states during confirmations/prompts/running commands, stream cleanup on Stop/hide/Quit, window help note, and transcript input-box placement without auto-submit
- loca/utils/config.py :: Added voice_enabled, voice_max_seconds (ceiling 30), voice_calls_per_minute, voice_calls_per_day, and voice_language to BrainConfig with fail-closed validation
- requirements.txt :: Pinned sounddevice==0.5.6 (brings cffi==2.1.1 and pycparser==3.12)
- tests/test_audio_display.py :: Extended test_library_import_confinement to enforce sounddevice import confinement strictly to loca/voice/recorder.py
- tests/test_structure.py :: Added loca/voice/recorder.py and loca/voice/guard.py to test_section_d_files_exist
- tests/test_window.py :: Added headless fake-tk/fake-recorder tests for voice-off default, offline/missing-key guard, first-use notice once, silence skip, disabled Mic states, stream closing on Stop/hide/Quit, no auto-submit/confirm even on "yes", window help voice text, and AST/hotkey/wake-word/background-listening scans

### Deleted
- none

## Prompt 11R: Remove push-to-talk voice feature (2026-12-09)

### Created
- none

### Modified
- README.md :: Removed Prompt 11 push-to-talk voice configuration, microphone permission steps, and --mic-test CLI documentation
- docs/CAPABILITIES.md :: Removed the voice_input row from current built capabilities
- docs/DESIGN.md :: Removed active voice references and added Section 12 Deferred: voice with design decisions and backup_prompt_11R.zip restore point
- docs/PROGRESS.md :: Marked Prompt 11 Voice as Removed (11R) on 2026-12-09 by user decision and recorded the removal summary
- docs/SAFETY.md :: Removed Section 17 Push-to-Talk Voice Input Safety Controls
- loca/__main__.py :: Removed --mic-test CLI flag/handler and voice_* window arguments from tray/smoke startup
- loca/core/llm_client.py :: Removed TranscriptionResult, GroqProvider.transcribe, top-level transcribe(...), DEFAULT_VOICE_*, and _build_multipart_form_data while leaving chat path, host allowlist, and key handling unchanged
- loca/ui/window.py :: Removed Mic button, voice indicator, first-use notice, _voice_worker, and mic-disabled states while preserving confirmation/Stop/hide/Quit behavior
- loca/utils/config.py :: Removed voice_* fields/validation from BrainConfig and ignored legacy voice_* keys in [brain] for backward compatibility with older settings files
- requirements.txt :: Removed sounddevice==0.5.6 pin
- tests/test_audio_display.py :: Removed sounddevice import confinement branch from test_library_import_confinement
- tests/test_config.py :: Added test_legacy_voice_keys_ignored_while_other_unknown_keys_fail_closed
- tests/test_structure.py :: Removed loca/voice/recorder.py and loca/voice/guard.py from test_section_d_files_exist (retained pre-11 loca.voice package and stt/tts/wake_word placeholder checks)
- tests/test_window.py :: Removed the three voice-specific window tests and sounddevice confinement branch while retaining all non-voice window tests and generic typed-confirmation invariants

### Deleted
- loca/voice/guard.py :: Removed Prompt 11 VoiceGuard module (new in Prompt 11)
- loca/voice/recorder.py :: Removed Prompt 11 MicRecorder module and sounddevice dependency wrapper (new in Prompt 11)
- tests/test_stt_client.py :: Removed Prompt 11 Groq Whisper STT client tests (new in Prompt 11)
- tests/test_voice_guard.py :: Removed Prompt 11 VoiceGuard and voice settings tests (new in Prompt 11)
- tests/test_voice_recorder.py :: Removed Prompt 11 MicRecorder and --mic-test tests (new in Prompt 11)

## Prompt 12R: Review repair of replay gate, single-instance isolation, config isolation, and truthful learning replies (2026-12-10)

### Created
- none

### Modified
- data/brain_examples.jsonl :: Updated on device by user run between before_12R (2026-12-09) and resume (2026-12-10) prior to 12R pytest verification (PRE/POST pytest hashes identical)
- data/brain_usage.json :: Updated on device by user run between before_12R (2026-12-09) and resume (2026-12-10) prior to 12R pytest verification (PRE/POST pytest hashes identical)
- docs/DESIGN.md :: Updated Section 8 learning prompt behavior ("Not saved." on non-"yes" vs "Timed out, not saved." on expired "yes") and replay-gate wording
- docs/PROGRESS.md :: Marked Prompt 12 Done (repaired 12R) on 2026-12-10
- docs/SAFETY.md :: Updated Section 13 learning-tier rules for truthful "Not saved." vs "Timed out, not saved." messages
- loca/ui/console.py :: Reported "Not saved." whenever learning confirmation receives non-"yes" input (even if >30s elapsed) and "Timed out, not saved." only when "yes" arrives after timeout
- tests/conftest.py :: Isolated load_config() in pytest so config_path=None uses a temporary settings TOML and explicit paths to config/settings.toml raise RuntimeError
- tests/test_brain.py :: Added test_replay_cache_enforces_current_disabled_blocked_validation_and_policy_gates (catches mutation m2) and replaced live load_config() call with explicit Settings
- tests/test_config.py :: Replaced live load_config() calls with tmp_path TOMLs and added test_production_settings_toml_blocked_in_pytest
- tests/test_console.py :: Updated expired-"yes" assertion in test_console_change_confirm_to_save_prompt_yes_no_other_empty_expiry and added tests for late "no" ("Not saved.") and info-learn timeout ("Timed out, not saved.")
- tests/test_parser.py :: Replaced live load_config() call in core_parser fixture with explicit Settings
- tests/test_single_instance.py :: Guarded Database, build_app, LocaWindow, LocaTray, and Console.start against real backend construction and added test_single_instance_guard_fails_if_real_tray_or_window_constructed
- tests/test_skills.py :: Replaced live load_config() call in test_declaration_size_under_budget_and_history_script_truncation with explicit Settings

### Deleted
- none

## Prompt 13A: Read-only screen reading through Windows UI Automation (2026-12-11)

### Created
- loca/agents/gui_backend.py :: Read-only Windows UI Automation backend (uiautomation==2.0.29 and read-only Win32 ctypes confined strictly here) with title privacy, core blocked apps, TogglePattern detection, redaction, elevation guard, and relevance-filtered partial control caps
- loca/agents/screen_agent.py :: Read-only ScreenAgent registering use_screen(goal) (CONTROLLED) with OFF-by-default gate, first-use notice, 6-step text-only JSON inner loop through QuotaGuard/StopFlag, and strict 3-action whitelist
- tests/test_gui_backend.py :: Fake-UIA unit tests for screen config defaults/validation/shortening warning, window title privacy/blocked apps/20-cap, TogglePattern button detection, password/edit redaction, elevation refusal, and relevance partial-list ranking
- tests/test_screen_agent.py :: Fake-backed tests for OFF default, one-time notice, 3-action whitelist, 6-step cap, stop flag, quota waits, prompt injection framing, no learned replay, 59-declaration budget <= 5500, security/confinement scans, and --screen-smoke CLI

### Modified
- README.md :: Documented [brain].screen_control_enabled, screen_title_apps, screen_blocked_apps, --screen-smoke, and planned Prompt 13B scope
- data/brain_usage.json :: Updated on device between before_13A (2026-12-10) and resume (2026-12-11) prior to 13A pytest verification (PRE/POST pytest SHA-256 identical)
- docs/CAPABILITIES.md :: Added use_screen row with read-only UIA limits and pending device verification status
- docs/DESIGN.md :: Updated dependency/directory notes and added Section 13 Screen Reading Architecture (Prompt 13A)
- docs/PROGRESS.md :: Marked Prompt 13A Done on 2026-12-11 and recorded UIA library selection and architecture summary
- docs/SAFETY.md :: Updated library confinement list (uiautomation in gui_backend.py; ctypes in power_backend.py and gui_backend.py) and added Section 17 Screen Reading Safety Controls
- loca/__main__.py :: Registered ScreenAgent in create_default_registry, wired provider/quota/online in build_app, and added --screen-smoke CLI probe
- loca/core/brain.py :: Added MODEL_EXCLUDED_TOOLS excluding critical_demo, wait, and ping from model declarations while keeping all 63 tools in Registry, and disabled learned replay for use_screen
- loca/utils/config.py :: Added [brain].screen_control_enabled (default false), screen_title_apps (forbidding browsers/mail/chat), and non-shortenable core screen_blocked_apps with plain warning
- requirements.txt :: Pinned uiautomation==2.0.29 (reuses existing comtypes==1.5.0)
- tests/test_accuracy_9v.py :: Updated expected model declaration count from 61 to 59 after excluding critical_demo/wait/ping and adding use_screen
- tests/test_audio_display.py :: Extended test_library_import_confinement to confine uiautomation strictly to loca/agents/gui_backend.py
- tests/test_console.py :: Updated expected Registered Tools count in run about check from 62 to 63
- tests/test_crash_9u.py :: Updated parameterized tool check count from 62 to 63 with fake ScreenAgent coverage for use_screen
- tests/test_power.py :: Updated ctypes confinement allowlist in test_confinement_scan_ctypes_and_subprocess to allow loca/agents/gui_backend.py alongside power_backend.py
- tests/test_repair_9w.py :: Updated expected model declaration count from 61 to 59 in both declaration-budget tests
- tests/test_structure.py :: Added loca/agents/gui_backend.py and loca/agents/screen_agent.py to test_section_d_files_exist

### Deleted
- none

## Prompt 10B: Action lane silent failures repair (2026-12-11)

### Created
- none

### Modified
- data/brain_usage.json :: Updated during user's live python -m loca session at 09:26:19 between before_10B and after_10B (PRE/POST pytest SHA-256 identical)
- docs/DESIGN.md :: Updated Section 8 Action Lane architecture and honest limits for UTF-8-with-BOM -File execution, prefixed confirmations, empty-output failure, lane_log streams/sentence, and unverified classifier if/foreach/try real-execution note
- docs/PROGRESS.md :: Added Prompt 10B Done row (2026-12-11) and updated declaration estimate (5,253 <= 5,500) and test count (567 passing)
- docs/SAFETY.md :: Updated Section 13 CHANGE confirmation formatting, result/no-output honesty, lane_log recording, SYSTEM_INSTRUCTION guidance, and ActionRunner -File isolation rules
- loca/agents/action_agent.py :: Prefixed every script line with "  | " in _describe_change, failed exit-0 empty output as "The script produced no output" (ok=False), redacted capped stderr, and resolved/logged sentence plus stdout/stderr to SkillStore
- loca/agents/action_runner.py :: Replaced piped -Command - stdin execution with unique UTF-8-with-BOM temp .ps1 files in data/lane_work executed via -NoProfile -NonInteractive -File (no bypass flags) and deleted unconditionally in finally
- loca/core/brain.py :: Added SYSTEM_INSTRUCTION rules (per-path output, no error hiding, existing-target check, Test-Path/Get-Item verification, prefer use_screen) and recorded routed {script: sentence} in SkillStore
- loca/core/orchestrator.py :: User-approved 1-line confirmation exception preserving "\n" ONLY for run_change_action with standalone footer line while stripping "\r", "\x1b", "\x00", and other control characters
- loca/core/quota.py :: Distinguished minute budget "waiting: the next call is estimated to exceed the limit" when tokens_minute < max_tokens_per_minute vs "AI minute limit reached" when budget is actually full
- loca/core/skills.py :: Added in-memory script-to-sentence lookup helpers and recorded normalized sentence plus redacted, <=2000-char capped stdout and stderr fields in lane_log.jsonl
- tests/test_action_agent.py :: Updated 2 assertions for prefixed confirmation and empty-output no-output failure; added tests for run_change_action-only newlines, \r/\x1b/\x00 stripping, "  | " spoof-line protection, byte-for-byte confirmed script execution, and sentence/stream logging & SYSTEM_INSTRUCTION rules
- tests/test_action_runner.py :: Updated 2 assertions from -Command - stdin to -File UTF-8-with-BOM temp .ps1 verification; added test verifying BOM, UTF-8 prologue, multiline CRLF, U+2011 bytes, and cleanup on failure
- tests/test_quota.py :: Updated 3 assertions for waiting wording when tokens_minute < max_tokens_per_minute; added test_minute_limit_reached_vs_waiting_distinction
- tests/test_skills.py :: Added test_lane_log_records_sentence_stdout_stderr_redacted_and_capped_2000

### Deleted
- none

## Prompt 13R: Accuracy repair of screen reading (2026-12-11)

### Created
- none

### Modified
- docs/CAPABILITIES.md :: Updated use_screen row for report_control(id), state=ON/OFF/UNKNOWN formatting, --screen-dump, and Verified on device: pending user run
- docs/DESIGN.md :: Updated Section 13 Screen Reading Architecture for normalized ranking, report_control(id), deterministic post-check, step visibility, details dump, and --screen-dump
- docs/PROGRESS.md :: Added Prompt 13R Done row (2026-12-11) documenting accuracy fixes and pending user run desktop checks
- docs/SAFETY.md :: Updated Section 17 controls for state=ON/OFF/UNKNOWN vs (disabled), deterministic state validation, neutralized goal prompt, details masking, and --screen-dump
- loca/__main__.py :: Wired ScreenAgent.step_output_fn to console.output_fn and added offline --screen-dump GOAL [--save] writing JSON to eval/fixtures/screen_settings_display.json on demand
- loca/agents/gui_backend.py :: Replaced 'enabled' clickability label with '(disabled)'-only false flag, added id= and state=ON/OFF/UNKNOWN formatting, prioritized toggles/switches/checkboxes and compact goal normalization (nightlight/night-light/night light) with 10-control goal-match bypass (MAX_TREE_VISIT=2500)
- loca/agents/screen_agent.py :: Added report_control(id), deterministic answer post-check replacing unbacked/conflicting state claims, neutralized inner goal prompt, visible step lines without hidden titles, and details raw_output (<=4000 chars)
- tests/test_gui_backend.py :: Updated control-format assertions to state=OFF / no 'enabled' and added regression tests for 174-control pos-150 Night light, normalization, disabled toggle, 10-match cap, and ranking
- tests/test_screen_agent.py :: Updated one notice-test fixture/assertion for report_control/OFF rendering and added tests for clickability/'enabled' goal override, unbacked claim fallback, steps, details dump, and --screen-dump --save

### Deleted
- none

## Prompt 13B: Screen toggle changes in Settings (2026-12-12)

### Created
- loca/agents/screen_toggle.py :: Added deterministic ScreenToggleHandler (Steps 1-9 execution and plan_toggle dry-run), describe_screen_toggle confirmation text, ALLOWED_SETTINGS_PAGES, and lazy PII-free data/screen_audit.jsonl logger
- tests/test_screen_toggle.py :: Added 7 unit and integration test suites covering launcher 15-page Settings allowlist, screen_act config/refuse-words, confirmation/expiry/double-switch gating, real fixture shape matching/ambiguity/non-Settings/elevated guards, refuse words/already-ON/no-retry failure/stop/20s-cap/audit privacy, learning/replay gate/forget/window parity, and --screen-plan plus 13B bundled fixes

### Modified
- README.md :: Updated section 5 for screen_act_enabled, screen_act_refuse_words, and --screen-plan offline diagnostic
- data/brain_usage.json :: Updated outside pytest between before_13B and after_13B snapshots (PRE/POST pytest SHA-256 identical)
- docs/CAPABILITIES.md :: Updated use_screen row and added screen_toggle capability row with Verified on device: pending user run
- docs/DESIGN.md :: Updated Section 13 deferred scope and added Section 14 Screen Toggle Architecture (Prompt 13B)
- docs/PROGRESS.md :: Added Prompt 13B Done row (2026-12-12) with 64 registered / 60 declarations, 5,412 est. tokens, and 578 tests passing
- docs/SAFETY.md :: Updated Section 17 read-only/notice scope and added Section 18 Screen Toggle Changes (Settings Only) Security Controls
- loca/__main__.py :: Added --screen-plan <control words> <on|off> [--page <name>] dry-run CLI handler calling ScreenToggleHandler.plan_toggle without toggling
- loca/agents/gui_backend.py :: Added generic ranking stopwords (windows, laptop, system, computer), sole toggle_control_once primitive calling .Toggle(), Settings window/stateful-node lookup, inspect_settings_toggles, and toggle_settings_control
- loca/agents/launcher.py :: Added 15-entry constant SETTINGS_PAGES map (using ms-settings:appsfeatures) and open_settings_page leaving TARGETS at 16 (15 URIs pending user run)
- loca/agents/screen_agent.py :: Registered screen_toggle(page, control, to) at Level.CRITICAL, emitted use_screen privacy notice strictly before first model send, and narrowed use_screen vs screen_toggle descriptions
- loca/core/brain.py :: Updated SYSTEM_INSTRUCTION routing (turn on/off vs is X on), excluded screen_toggle from auto-save in record_success, and added record_confirmed_screen_toggle saving strictly {page, control, to}
- loca/ui/console.py :: Generalized CHANGE_LEARN_TOOLS to {run_change_action, screen_toggle} and added exact-yes Did that do what you wanted? learning path for {page, control, to}
- loca/utils/config.py :: Added [brain].screen_act_enabled (default false), CORE_SCREEN_ACT_REFUSE_WORDS (19 non-shortenable words), and screen_act_refuse_words validation with warning
- tests/test_accuracy_9v.py :: Updated expected model declaration count from 59 to 60 after adding screen_toggle
- tests/test_console.py :: Updated expected Registered Tools count from 63 to 64
- tests/test_crash_9u.py :: Updated parameterized registered tool count from 63 to 64 and added screen_toggle sample arguments
- tests/test_repair_9w.py :: Updated expected model declaration count from 59 to 60 in declaration-budget tests
- tests/test_screen_agent.py :: Updated registered/model declaration assertions (64 tools / 60 declarations) and screen_toggle presence check
- tests/test_structure.py :: Added loca/agents/screen_toggle.py to test_section_d_files_exist

### Deleted
- none

## Prompt 13Z: (revert of Prompt 13B) (2026-12-16)

### Created
- none

### Modified
- README.md :: Restored byte-for-byte from backup_prompt_13B.zip (matching manifest_before_13B.json) removing 13B screen_toggle documentation
- data/brain_usage.json :: Daily usage file updated during pre-test QuotaGuard initialization between before_13Z and after_13Z snapshots (PRE/POST pytest SHA-256 identical)
- docs/CAPABILITIES.md :: Restored byte-for-byte from backup_prompt_13B.zip removing screen_toggle row
- docs/DESIGN.md :: Restored from backup_prompt_13B.zip and added Section 14 Deferred: screen_toggle noting Prompt 13Z (13-REVERT), restore point backup_prompt_13Z.zip, and three 13B bundled fixes to re-apply later
- docs/PROGRESS.md :: Kept historical rows and marked Prompt 13B Reverted (13Z) on 2026-12-16 (Prompt 13Z (13-REVERT), restore point backup_prompt_13Z.zip, 572 tests passing)
- docs/SAFETY.md :: Restored byte-for-byte from backup_prompt_13B.zip removing Section 18 and 13B notices
- loca/__main__.py :: Restored byte-for-byte from backup_prompt_13B.zip removing --screen-plan CLI handler
- loca/agents/gui_backend.py :: Restored byte-for-byte from backup_prompt_13B.zip removing toggle_control_once, Settings toggle helpers, and 13B stopwords
- loca/agents/launcher.py :: Restored byte-for-byte from backup_prompt_13B.zip removing SETTINGS_PAGES and open_settings_page
- loca/agents/screen_agent.py :: Restored byte-for-byte from backup_prompt_13B.zip removing screen_toggle, pre-send notice emit change, and narrowed description
- loca/core/brain.py :: Restored byte-for-byte from backup_prompt_13B.zip removing screen_toggle routing/learning changes
- loca/ui/console.py :: Restored byte-for-byte from backup_prompt_13B.zip reverting CHANGE_LEARN_TOOLS generalization
- loca/utils/config.py :: Restored from backup_prompt_13B.zip and added backward-compatibility skip ignoring legacy screen_act_* keys in [brain]
- tests/test_accuracy_9v.py :: Restored byte-for-byte from backup_prompt_13B.zip (model declarations 60 -> 59)
- tests/test_brain.py :: Added test_legacy_screen_toggle_replay_rejected_as_unknown_tool verifying cached screen_toggle entries are rejected safely
- tests/test_config.py :: Added test_legacy_screen_act_keys_ignored_while_other_unknown_keys_fail_closed verifying legacy screen_act_* tolerance while failing closed on unknown keys
- tests/test_console.py :: Restored byte-for-byte from backup_prompt_13B.zip (Registered Tools 64 -> 63)
- tests/test_crash_9u.py :: Restored byte-for-byte from backup_prompt_13B.zip (parameterized tool count 64 -> 63)
- tests/test_repair_9w.py :: Restored byte-for-byte from backup_prompt_13B.zip (model declarations 60 -> 59)
- tests/test_screen_agent.py :: Restored byte-for-byte from backup_prompt_13B.zip (63 registered / 59 declarations)
- tests/test_structure.py :: Restored byte-for-byte from backup_prompt_13B.zip removing screen_toggle.py check

### Deleted
- loca/agents/screen_toggle.py :: Deleted file created in Prompt 13B
- tests/test_screen_toggle.py :: Deleted test file created in Prompt 13B

## Prompt 14: Release hygiene, screen consent, privacy notice, docs truth (2027-01-01)

### Created
- config/settings.example.toml :: Added safe-by-default example config matching code defaults (brain/answers/screen OFF, no legacy keys)
- data/consent.json :: Created during initial un-isolated test run before isolate_consent_store fixture was added to tests/conftest.py (contains cloud_notice_version only; not edited afterwards)
- docs/PRIVACY.md :: Documented truthful cloud data transfer, redaction facts, local storage, and privacy controls
- docs/RELEASE.md :: Documented release build and manual clean-install verification procedure (pending user run)
- loca/utils/consent.py :: Added ConsentStore for lazy atomic versioned screen consent and one-time cloud notice persistence
- scripts/check_docs.py :: Added in-process Status block verifier comparing tool/declared counts against real registry
- scripts/make_release.py :: Added allowlist release packager with in-process forbidden-path and secret scanning
- tests/test_prompt_14.py :: Added 7 tests covering release allowlist, secret scan, forbidden .env check, screen consent lifecycle, privacy/notice, docs check, and legacy keys

### Modified
- .env.example :: Set GROQ_API_KEY=your_key_here placeholder per Prompt 14
- README.md :: Pointed Status to docs/PROGRESS.md, added Known limits, documented privacy/revoke commands, updated quota line, and replaced placeholder GROQ_API_KEY line
- data/brain_usage.json :: Updated by QuotaGuard initialization during check_docs.py/build_app
- docs/CAPABILITIES.md :: Pointed counts to docs/PROGRESS.md Status block
- docs/DESIGN.md :: Removed loca/voice placeholders from tree, added consent.py/make_release.py/check_docs.py, pointed declaration counts to PROGRESS.md Status block
- docs/PROGRESS.md :: Added canonical Status block (63 tools, 59 declared, snapshot 14) and Prompt 14 Done row
- docs/PROJECT.md :: Fixed contradictions on action-lane scripts, voice deferral, and tool count reference
- loca/agents/screen_agent.py :: Allowed narrow protected edit adding ConsentStore parameter and single screen-consent gate inside use_screen
- loca/ui/console.py :: Added privacy and revoke screen consent commands, one-time cloud notice, and ConfirmationManager-backed screen consent flow
- tests/conftest.py :: Added isolate_consent_store autouse fixture preventing tests from touching real data/consent.json
- tests/test_accuracy_9v.py :: Built fake test key string at runtime instead of literal
- tests/test_answers.py :: Built fake test key string at runtime instead of literal
- tests/test_brain.py :: Built fake test key string at runtime instead of literal
- tests/test_config.py :: Built fake test key string at runtime and updated .env.example assertion to GROQ_API_KEY=your_key_here
- tests/test_core_agent.py :: Built fake test key string at runtime instead of literal
- tests/test_llm_client.py :: Built fake test key string at runtime instead of literal
- tests/test_screen_agent.py :: Passed pre-granted temp ConsentStore to inner-loop tests
- tests/test_structure.py :: Removed loca.voice package and deleted voice placeholder assertions

### Deleted
- loca/voice/__init__.py :: Removed leftover voice placeholder
- loca/voice/stt.py :: Removed leftover voice placeholder
- loca/voice/tts.py :: Removed leftover voice placeholder
- loca/voice/wake_word.py :: Removed leftover voice placeholder

## Prompt 15A: Repairs, tool shortlist, provider abstraction (2027-01-01)

### Created
- eval/shortlist_expected.json :: Provisional read-only 26-item expected-tool mapping created before shortlist scoring (eval/eval_set.json untouched)
- loca/core/shortlist.py :: Deterministic rapidfuzz tool shortlist selecting K=8 relevant declarations plus always-include (run_action, use_screen), exact tool-name mentions, and recent session tools
- tests/test_prompt_15a.py :: Added 7 tests for side-effect-free check_docs, LocaWindow consent parity, shortlist rules, undeclared-tool rejection, shortlist config, Provider interface, and 7500/190000 quota defaults

### Modified
- README.md :: Updated quota limit text from 7,000/150,000 to 7,500/190,000 tokens
- config/settings.example.toml :: Added tool_shortlist_enabled=true, tool_shortlist_size=8, max_tokens_per_minute=7500, and max_tokens_per_day=190000
- docs/DESIGN.md :: Updated directory tree and rapidfuzz confinement allowlist, and added Section 15 Tool Shortlist, Undeclared Rejection & Provider Interface
- docs/PROGRESS.md :: Updated canonical Status block (snapshot 15A) and added Prompt 15A Done row
- docs/PROJECT.md :: Clarified Action Lane classification policy in No Direct AI Execution bullet
- docs/SAFETY.md :: Updated QuotaGuard budget text to 7,500/190,000 tokens
- loca/__main__.py :: Wired build_provider(), tool_shortlist_enabled/size, and 7500/190000 fallback quota defaults
- loca/core/brain.py :: Added shortlist-enabled get_declarations(sentence), _recent_tools tracking, Provider typing, and rejection of undeclared model tool proposals (logging tool name only)
- loca/core/llm_client.py :: Added Provider alias and build_provider() failing clearly on unsupported providers
- loca/core/quota.py :: Updated default token limits to 7500/minute and 190000/day (call caps unchanged)
- loca/utils/config.py :: Added tool_shortlist_enabled/size defaults and validation, and updated token limit defaults to 7500/190000
- scripts/check_docs.py :: Removed build_app()/QuotaGuard side effects so count check runs strictly read-only
- scripts/make_release.py :: Aligned exact allowlist paths with real docs/ locations (docs/CHANGELOG.md, docs/DESIGN.md, docs/SAFETY.md, docs/PROGRESS.md)
- tests/test_audio_display.py :: Added loca/core/shortlist.py to rapidfuzz confinement allowlist
- tests/test_brain.py :: Updated 7 legacy tests to use declared test tools instead of MODEL_EXCLUDED_TOOLS (ping/critical_demo/wait)
- tests/test_crash_9u.py :: Passed tool_shortlist_enabled=False and asserted undeclared rejection for critical_demo/ping/wait
- tests/test_eval_harness.py :: Used declared tool about instead of excluded ping and disabled shortlist for synthetic check test
- tests/test_window.py :: Updated expected Groq daily token limit display from 150000 to 190000

### Deleted
- none

## Prompt 15B: Call efficiency, wait-and-continue, settings pages by URI (2027-01-01)

### Created
- tests/test_prompt_15b.py :: Added 28 tests covering 8/150 call caps, (model calls used: N), deterministic use_screen window pick and 0/1 call counts, QuotaGuard.wait_and_reserve (wait, stop cancel, 60s cap), open_settings_page slug validation & launcher argv, parser settings rule, and quiet learned read-only action replays

### Modified
- README.md :: Updated quota guard call caps to 8 calls/minute and 150 calls/day
- config/settings.example.toml :: Added max_calls_per_minute=8 and max_calls_per_day=150 under [brain.providers.groq]
- docs/CAPABILITIES.md :: Added open_settings_page capability row (verified on device: pending user run)
- docs/DESIGN.md :: Added Section 16 documenting call caps, deterministic use_screen, wait-and-continue, open_settings_page, and quiet learned action replays
- docs/PROGRESS.md :: Updated canonical Status block (64 tools, 60 declared, snapshot 15B) and added Prompt 15B Done row
- docs/SAFETY.md :: Updated QuotaGuard text to 8 calls/minute and 150 calls/day
- loca/__main__.py :: Updated fallback QuotaGuard call caps from 2/30 to 8/150
- loca/agents/launcher.py :: Added SETTINGS_SLUG_RE, validate_settings_slug(), and launch_settings_uri() using explorer.exe ms-settings:<slug> with shell=False (TARGETS untouched)
- loca/agents/screen_agent.py :: Replaced multi-step inner JSON loop with deterministic list_windows/window pick/read_window and at most 1 model call using wait_and_reserve, tracking last_model_calls
- loca/agents/system_windows.py :: Added SAFE tool open_settings_page(page) calling validate_settings_slug() before launch_settings_uri()
- loca/core/brain.py :: Added _last_model_calls, stop_flag, wait_output_fn, pop_last_model_calls(), switched to wait_and_reserve(), and quieted exit-0 disclaimer/raw output on learned run_read_action replays with AI answer
- loca/core/parser.py :: Added single rule returning None when open_app matches extra words alongside whole word setting/settings
- loca/core/quota.py :: Updated call cap defaults to 8/150, added sleep_fn, and added wait_and_reserve() checking daily limits first and honoring StopFlag with <=60s wait cap
- loca/ui/console.py :: Wired brain stop_flag/wait_output_fn and added _emit_model_calls_used() printing (model calls used: N) when N > 0
- loca/utils/config.py :: Updated ProviderConfig and loader defaults to max_calls_per_minute=8 and max_calls_per_day=150
- tests/test_accuracy_9v.py :: Updated declaration count to 60, (model calls used: 1) line offset, quiet learned read-only assertion, and daily cap in budget-block test
- tests/test_answers.py :: Used max_calls_per_day=1 in budget-block fallback test to avoid 60s wait
- tests/test_console.py :: Updated registered tool count to 64 and (model calls used: 2) line offset in details test
- tests/test_crash_9u.py :: Updated tool count to 64, added open_settings_page tool args, and adjusted (model calls used: 2) line offset
- tests/test_eval_harness.py :: Used max_calls_per_day=2 so quota-stop test halts without sleeping
- tests/test_prompt_14.py :: Updated fake use_screen answer_responses to single report_control step
- tests/test_prompt_15a.py :: Updated fake use_screen answer_responses to single report_control step
- tests/test_repair_9w.py :: Updated declaration count to 60 and adjusted (model calls used: 2) line offset
- tests/test_screen_agent.py :: Updated tests for deterministic 0/1-call use_screen, 64/60 counts, and raw_output (hidden) check
- tests/test_system_windows.py :: Updated tool count from 12 to 13 including SAFE open_settings_page

### Deleted
- none

## Prompt 15C: Routing repair, learned-action hygiene, screen hint, first GitHub push (2027-01-01)

### Created
- tests/test_prompt_15c.py :: Added 34 tests for settings shortlist boost, declaration updates, strict Start-Process ms-settings conversion (accepted/rejected), SAFE routing without learning prompt, wrong-page Settings hint, and .gitignore rules

### Modified
- .gitignore :: Added required private and runtime ignores (.env, .venv/, data/, logs/, __pycache__/, .pytest_cache/, *.pyc, *.db, *.sqlite, *.log, *.jsonl, eval/results/, config/settings.toml)
- docs/DESIGN.md :: Added Section 17 documenting shortlist settings boost, strict ms-settings conversion rule, and wrong-page Settings hint
- docs/PROGRESS.md :: Updated Status snapshot ID to 15C and added Prompt 15C Done row (64 tools / 60 declared unchanged)
- loca/agents/screen_agent.py :: Appended wrong-page Settings hint when an allowed Settings window is open with no matching control (0 extra model calls)
- loca/agents/system_windows.py :: Updated open_settings_page compact description to list 6 example slugs without internal periods
- loca/core/brain.py :: Tightened run_action description and added strict extract_settings_slug_from_script() converting pure Start-Process ms-settings:<slug> proposals to SAFE open_settings_page without learning prompt
- loca/core/shortlist.py :: Added settings/setting word boost ensuring open_settings_page is included in K=8 shortlist

### Deleted
- none

## Prompt 16A: GUI action primitives, per-action gate, audit log, consent, routing text (2027-01-01)

### Created
- loca/agents/gui_actions.py :: Added GuiAction, GuiActionResult, GuiActionExecutor with consent/stale/Esc checks, verification, window diff, and metadata-only JSONL audit log (never logs typed text)
- loca/agents/gui_gate.py :: Added pure classification gate (REFUSE -> ASK -> ALLOW -> LOG), normalization, key allowlist, and exact ALLOW matching
- tests/test_prompt_16a.py :: Added 24 tests covering 15-item folder menu gate matrix, normalization/safety rules, executor/stale/Esc/auto-vs-mouse/audit/verify, consent lifecycle, config, and use_screen shortlist

### Modified
- config/settings.example.toml :: Added gui_actions_enabled = false and gui_input_mode = "auto" under [brain]
- docs/DESIGN.md :: Added Section 18 documenting GUI action foundation, gate order, exact ALLOW matching, and Esc stop
- docs/PROGRESS.md :: Updated Status snapshot ID to 16A and added Prompt 16A Done row (64 tools / 60 declared unchanged)
- docs/SAFETY.md :: Added Prompt 16A controls, known limits (elevated windows, missing UIA, mouse takeover), and audit privacy guarantee
- loca/__main__.py :: Added developer CLI commands --gui-demo and --gui-dump-menu routed strictly through GuiActionExecutor and gui_gate
- loca/agents/gui_backend.py :: Added snapshot IDs, UIA pattern/mouse/keyboard/scroll primitives, Win32 Esc detection, read-back state, GuiBackendError, and FakeGuiBackend
- loca/agents/screen_agent.py :: Updated use_screen declaration description to cover current state of Windows settings/toggles and visible screen text
- loca/core/brain.py :: Updated run_action declaration description to exclude reading Settings toggles from registry and opening settings/apps/folders/URIs
- loca/ui/console.py :: Added "revoke gui consent" command next to "revoke screen consent"
- loca/utils/config.py :: Added gui_actions_enabled (bool, default false) and gui_input_mode ("auto" or "mouse") to BrainConfig and load_config()
- loca/utils/consent.py :: Added versioned gui_actions consent (GUI_CONSENT_VERSION, GUI_CONSENT_TEXT, has/grant/revoke_gui_consent)
- tests/test_prompt_15c.py :: Updated run_action description assertion to match Prompt 16A wording
- tests/test_screen_agent.py :: Allowed SendKeys exclusively inside loca/agents/gui_backend.py

### Deleted
- none

## Prompt 16R: GUI consent prompt for CLI commands (2027-01-01)

### Created
- tests/test_prompt_16r.py :: Added 10 tests covering CLI GUI consent yes/YES/no/y/empty/extra/EOF/KeyboardInterrupt/timeout/already-granted/disabled/version-bump

### Modified
- docs/DESIGN.md :: Added CLI consent step note under Section 18
- docs/PROGRESS.md :: Updated Status snapshot ID to 16R and added Prompt 16R Done row (64 tools / 60 declared unchanged)
- loca/__main__.py :: Added ensure_gui_consent_cli() using a 30s daemon-thread input timeout (no msvcrt) for --gui-demo and --gui-dump-menu

### Deleted
- none

## Prompt 16S: Fix GUI demo and menu dump against real classes (2027-01-01)

### Created
- tests/test_prompt_16s.py :: Added real-class signature contract test plus end-to-end --gui-demo and --gui-dump-menu tests and failure paths

### Modified
- docs/DESIGN.md :: Added one-line lesson that CLI paths must be contract-tested against real classes
- docs/PROGRESS.md :: Updated Status snapshot ID to 16S and added Prompt 16S Done row (64 tools / 60 declared unchanged)
- loca/__main__.py :: Extracted run_gui_demo() and run_gui_dump_menu(), replaced missing app_agent.open_app() with AppAgent.tools() open_app handler plus 5s Notepad window polling

### Deleted
- none

## Prompt 16T: Foreground guard, literal typing, honest verification for GUI input (2027-01-01)

### Created
- tests/test_prompt_16t.py :: Added 6 tests covering blocked foreground refusal, activation wait, minimized restore, point-owner check, literal SendKeys escaping, 5s readiness diagnostics, and honest ctrl+a / type_text verification

### Modified
- docs/DESIGN.md :: Added foreground guard, literal typing, and honest verification note under Section 18
- docs/PROGRESS.md :: Updated Status snapshot ID to 16T and added Prompt 16T Done row (64 tools / 60 declared unchanged)
- docs/SAFETY.md :: Added Prompt 16T foreground guard, literal typing, and UNVERIFIED verification rules
- loca/__main__.py :: Updated run_gui_demo() to warn about existing Notepad windows, print PASS/FAIL/UNVERIFIED honestly, pass edit control_id to ctrl+a, and report foreground after demo
- loca/agents/gui_actions.py :: Added GuiActionResult.verified ("verified"|"failed"|"unverified"), honest type_text/set_value/ctrl+a verification, and auto-mode force_mouse forwarding
- loca/agents/gui_backend.py :: Added escape_sendkeys_literal(), get_foreground_info(), ensure_foreground(), verify_point_in_target_window(), wait_control_ready(), read_control_text(), verify_ctrl_a_selected(), and upgraded FakeGuiBackend

### Deleted
- none

## Prompt 16U: Real key events, literal text input, rectangle only for mouse, control diagnostics (2027-01-01)

### Created
- tests/test_prompt_16u.py :: Added 5 tests covering VK down/up sequences with reverse modifier release on error, literal UTF-16 unicode typing & bounds, no-rect auto-mode type_text, real uiautomation API contract, disappeared control, and --gui-dump-control

### Modified
- docs/DESIGN.md :: Added real VK events, SendInput unicode, live re-resolution, and --gui-dump-control notes under Section 18
- docs/PROGRESS.md :: Updated Status snapshot ID to 16U and added Prompt 16U Done row (64 tools / 60 declared unchanged)
- docs/SAFETY.md :: Added Prompt 16U rules for real key events, literal unicode text, rectangle scope, and read-only diagnostics
- loca/__main__.py :: Added --gui-dump-control "<app>" reusing CLI consent flow and added unsaved-text discard notice to --gui-demo
- loca/agents/gui_actions.py :: Stopped forcing mouse/rectangle for type_text in auto mode and marked unreadable type_text read-back as unverified
- loca/agents/gui_backend.py :: Replaced SendKeys shorthand with PressKey/ReleaseKey VK events and SendInput KEYEVENTF_UNICODE UTF-16 typing, added live UIA re-resolution, GetClickablePoint fallback with exception diagnostics, TextPattern read-back, and dump_app_controls()
- tests/test_prompt_16t.py :: Updated literal typing event kind assertion from send_keys_literal to unicode_text
- tests/test_screen_agent.py :: Allowed SendInput exclusively inside loca/agents/gui_backend.py alongside SendKeys

### Deleted
- none

## Prompt 16V: Value-set fallback to typing, one pattern-detection function, honest read-back (2027-01-01)

### Created
- tests/test_prompt_16v.py :: Added 3 tests covering SetValue success vs noop fallback to keys, read-only/both-fail/fg+focus checks, single supported_patterns() helper across dump & verification, and Step 5 suffix append

### Modified
- docs/DESIGN.md :: Added Prompt 16V note explaining RichEdit SetValue fallback and single shared supported_patterns()
- docs/PROGRESS.md :: Updated Status snapshot ID to 16V and added Prompt 16V Done row (64 tools / 60 declared unchanged)
- loca/__main__.py :: Added existing-text warning and Step 5 (" 123" suffix append) in run_gui_demo()
- loca/agents/gui_backend.py :: Added supported_patterns() single helper, *-title-safe live re-resolution, SetValue 200ms read-back fallback to SetFocus+HasKeyboardFocus+SendInput unicode, and FakeGuiBackend noop/read-only/focus flags
- tests/test_prompt_16s.py :: Updated demo test with value_set_is_noop=True and Step 5 suffix append assertion

### Deleted
- none

## Prompt 16W: Append-only typing, latched Esc stop, no vacuous PASS, foreground in the audit log (2027-01-01)

### Created
- tests/test_prompt_16w.py :: Added 4 tests covering append-only SetValue/keys/replace-refusal, vacuous PASS prevention & read-back diagnostics, request-level Esc latch, foreground audit field, and strict demo picker

### Modified
- docs/DESIGN.md :: Added Prompt 16W design note on append-only typing, Esc latch, read-back order, and foreground audit
- docs/PROGRESS.md :: Updated Status snapshot ID to 16W and added Prompt 16W Done row (64 tools / 60 declared unchanged)
- docs/SAFETY.md :: Added Prompt 16W rules for append-only typing, no vacuous PASS, latched Esc stop, and foreground audit
- loca/__main__.py :: Updated run_gui_demo() with strict RichEdit/Edit picker (never TitleBar), non-empty Notepad refusal, begin_request/end_request latch, press_key right before Step 5, and read-back length diagnostics line
- loca/agents/gui_actions.py :: Added replace=True refusal, begin_request/end_request Esc latch, foreground_process audit field, and vacuous before==after PASS prevention
- loca/agents/gui_backend.py :: Restricted SetValue to confirmed-empty controls, added TextPattern-first read_control_text_with_diag() and read_control_lengths_diag(), and updated FakeGuiBackend
- tests/test_prompt_16a.py :: Updated Esc stop message assertion to match "SKIPPED (stopped by user)"
- tests/test_prompt_16v.py :: Updated demo test to start with empty Notepad (non-empty now refused)

### Deleted
- none


## Prompt 16X: Stable window identity, verified foreground acquisition, fail-fast demo, night-light toggle demo (2027-01-01)

### Created
- tests/test_prompt_16x.py :: Added 10 tests covering HWND/PID window identity, title-free live re-resolution, AttachThreadInput fallback, fail-fast demo, Notepad existing/2-window guards, read-back retries, toggle demo selection/revert/unknown/exception/mouse mode, and HWND/PID audit instrumentation

### Modified
- docs/DESIGN.md :: Added Prompt 16X design note on HWND/PID identity, foreground acquisition, read-back retries, fail-fast demo, and toggle demo
- docs/PROGRESS.md :: Updated Status snapshot ID to 16X and added Prompt 16X Done row (64 tools / 60 declared unchanged)
- docs/SAFETY.md :: Added Prompt 16X rules for stable HWND/PID identity, AttachThreadInput foreground acquisition, fail-fast demo, and toggle revert
- loca/__main__.py :: Updated run_gui_demo() with existing-Notepad refusal, 2-window abort, fail-fast SKIPPED steps, Step 4b retry, HWND/PID output; added run_gui_demo_toggle() and --gui-demo-toggle CLI flag
- loca/agents/gui_actions.py :: Added window identity check, target_hwnd/target_pid/foreground_hwnd fields to GuiActionResult and audit log
- loca/agents/gui_backend.py :: Added hwnd/pid/sibling_index, verify_window_identity(), title-free _resolve_live_uia_node(), bring_to_foreground() with AttachThreadInput fallback, 3x read-back retries, and FakeGuiBackend support
- tests/test_prompt_16s.py :: Set allow_existing_notepad_for_test=True on pre-populated Notepad fake backend
- tests/test_prompt_16t.py :: Set allow_existing_notepad_for_test=True on pre-populated Notepad fake backend
- tests/test_prompt_16v.py :: Set allow_existing_notepad_for_test=True on pre-populated Notepad fake backend
- tests/test_prompt_16w.py :: Set allow_existing_notepad_for_test=True on pre-populated Notepad fake backend

### Deleted
- none


## Prompt 16Y: Real window identity (fail closed), Display-page toggle demo, candidate diagnostics (2027-01-01)

### Created
- tests/test_prompt_16y.py :: Added 8 tests covering top-level HWND/PID walk, fail-closed identity_unknown refusal across all real inputs, gone/PID mismatch, title-free re-resolution, Display-page toggle selection vs navigation card, none/ambiguous/unknown CANDIDATES blocks, --page slug validation, and nightlight-page style tree refusal

### Modified
- docs/DESIGN.md :: Added Prompt 16Y design note on top-level identity walk, fail-closed checks, and Display-page toggle demo with CANDIDATES block
- docs/PROGRESS.md :: Updated Status snapshot ID to 16Y and added Prompt 16Y Done row (64 tools / 60 declared unchanged)
- docs/SAFETY.md :: Added Prompt 16Y rules for fail-closed top-level identity and strict Toggle+state selection
- loca/__main__.py :: Defaulted --gui-demo-toggle to --page display with validate_settings_slug(), strict exact-name Toggle+state selection, and bounded CANDIDATES block (max 15 lines)
- loca/agents/gui_actions.py :: Mapped identity_unknown failures to reason="identity_unknown" and message="target identity unknown"
- loca/agents/gui_backend.py :: Added resolve_top_level_identity(), WindowInfo.identity_unknown, ControlInfo.patterns, captured HWND/PID/signatures/patterns in read_window(), enforced fail-closed verify_window_identity(), and preserved patterns/signatures in FakeGuiBackend
- tests/test_prompt_16a.py :: Added realistic non-zero hwnd=100, pid=1000 to fake WindowInfo fixtures
- tests/test_prompt_16s.py :: Added realistic non-zero hwnd=100, pid=1000 to fake WindowInfo fixtures
- tests/test_prompt_16t.py :: Added realistic non-zero hwnd=100, pid=1000 to fake WindowInfo fixtures
- tests/test_prompt_16u.py :: Added realistic non-zero hwnd=100, pid=1000 to fake WindowInfo fixtures
- tests/test_prompt_16v.py :: Added realistic non-zero hwnd=100, pid=1000 to fake WindowInfo fixtures
- tests/test_prompt_16w.py :: Added realistic non-zero hwnd=100, pid=1000 to fake WindowInfo fixtures

### Deleted
- none


## Prompt 16Z: Complete pattern probing, single state reader, usable dump, keys-path diagnosis (2027-01-01)

### Created
- tests/test_prompt_16z.py :: Added 7 tests covering complete PatternId contract, rich read_control_state numbers/flags without text leakage, toggle demo using read_control_state, 8s state-wait polling/timeout, dump --match/--limit chrome skip, ctrl+a full/partial/empty/missing verification, and keys-path focus/read-sequence/--keys-only

### Modified
- docs/DESIGN.md :: Added Prompt 16Z design note on complete 32-pattern probing, single read_control_state(), 8s toggle wait, dump filters, ctrl+a rule, and keys-path diagnostics
- docs/PROGRESS.md :: Updated Status snapshot ID to 16Z and added Prompt 16Z Done row (64 tools / 60 declared unchanged)
- docs/SAFETY.md :: Added Prompt 16Z rules for complete probing, no text leakage, honest ctrl+a verification, and 1s focus guard
- loca/__main__.py :: Added --keys-only, --match, and --limit CLI flags; updated run_gui_demo_toggle to wait up to 8s using read_control_state() strictly with waited= output
- loca/agents/gui_actions.py :: Added keys_only field on GuiAction, forwarded it in _dispatch(), and included verified ctrl+a selection read-back lengths in result message
- loca/agents/gui_backend.py :: Added all_pattern_names() (all 32 PatternId values) and single read_control_state(); updated _extract_control_info(), dump_app_controls() (--match/--limit, chrome skip, no text), verify_ctrl_a_selected() (non-empty full match), type_text_control() (keys_only, 1s focus poll, 300ms+5x200ms reads), and FakeGuiBackend
- tests/test_prompt_16t.py :: Set non-empty sample text for partial ctrl+a selection test
- tests/test_prompt_16v.py :: Updated unfocused refusal assertion to match "did not take focus"

### Deleted
- none


## Prompt 17A: Single control enumerator, toggle by pattern, append-at-end typing, visual confirmation (2027-01-01)

### Created
- tests/test_prompt_17a.py :: Added 5 tests covering single deep enumerate_controls across read_window/dump, ToggleSwitch selection vs EntityItemButton, dual-read value-append limits, vk/unicode/auto fallback with unmappable refusal, and visual confirmation disagreement exit codes

### Modified
- config/settings.example.toml :: Added gui_text_input_method = "auto" default
- docs/DESIGN.md :: Added Prompt 17A design note on single enumerator, ToggleSwitch preference, value-append limits, vk/unicode methods, and visual confirmation
- docs/PROGRESS.md :: Updated Status snapshot ID to 17A and added Prompt 17A Done row (64 tools / 60 declared unchanged)
- docs/SAFETY.md :: Added Prompt 17A rules for value-append limits, VkKeyScanW unmappable refusal, and visual confirmation
- loca/__main__.py :: Added _prompt_visual_confirmation(), --method flag, all_controls search with ToggleSwitch preference and aid in CANDIDATES, and visual confirm wiring in main()
- loca/agents/gui_actions.py :: Added text_input_method field on GuiAction and forwarded it in _dispatch()
- loca/agents/gui_backend.py :: Added enumerate_controls(max_depth=14, max_nodes=800), build_vk_char_events(), _send_vk_text_win32(), ReadWindowResult.all_controls, routed read_window/dump/_resolve_live_uia_node through enumerate_controls, enabled dual-read value-append (<= 20,000 chars), added auto unicode->vk fallback, and updated FakeGuiBackend
- loca/utils/config.py :: Added gui_text_input_method ("auto" | "unicode" | "vk") config field and validation
- tests/test_prompt_16w.py :: Updated non-empty control test to reflect Prompt 17A verified value-append contract

### Deleted
- none


## Prompt 17B: Toggle demo uses dump's window finder, readiness polling, diagnostics (2027-01-01)

### Created
- tests/test_prompt_17b.py :: Added 6 tests covering shared find_app_windows/snapshot_from_enumeration parity, picking populated window among two Settings windows, 4 empty polls + 2 consecutive stable polls, 15s timeout diagnostics with WINDOW MISMATCH, invoke-only/ambiguous failure blocks, and per-poll re-enumeration

### Modified
- docs/DESIGN.md :: Added Prompt 17B design note on shared window finder, 300ms/15s readiness polling with 2-poll stability, and <=20-line DIAGNOSTICS block
- docs/PROGRESS.md :: Updated Status snapshot ID to 17B and added Prompt 17B Done row (64 tools / 60 declared unchanged)
- loca/__main__.py :: Routed run_gui_demo_toggle() through find_app_windows(max_results=3) and snapshot_from_enumeration() with single 300ms/15s stability polling loop and <=20-line DIAGNOSTICS block including dump-path check and WINDOW MISMATCH
- loca/agents/gui_backend.py :: Added find_app_windows() and snapshot_from_enumeration() shared by dump_app_controls() and run_gui_demo_toggle(), plus FakeGuiBackend parity
- tests/test_prompt_16z.py :: Updated delayed-poll test to mock snapshot_from_enumeration() and expect 2 consecutive stable polls / 15s timeout

### Deleted
- none


## Prompt 17C: Fast observation (lazy pattern probing, targeted readiness), demo order, report integrity (2027-01-01)

### Created
- tests/test_prompt_17c.py :: Added 4 tests covering 800-node light enumeration zero-probe and lazy probing call counts, light readiness polling with 2-read agreement & 15s timeout, exact Steps 1-5 order with post-revert 60s confirm & timeout exit preservation, and timing line + audit ms/enum_ms fields

### Modified
- docs/DESIGN.md :: Added Prompt 17C design note on light enumeration, lazy probing, 2-read toggle readiness, demo step order, and timing instrumentation
- docs/PROGRESS.md :: Updated Status snapshot ID to 17C and added Prompt 17C Done row (64 tools / 60 declared unchanged)
- loca/__main__.py :: Added _format_timing_line() and updated run_gui_demo_toggle() to use light enumeration + lazy probing, 2 reads 200ms apart, always print Step 3, ask 60s visual confirm AFTER Step 5, and emit timing line; added timing line to run_gui_demo() and run_gui_dump_control()
- loca/agents/gui_actions.py :: Added ms and enum_ms timing fields to GuiActionResult and JSONL audit entries (never raises)
- loca/agents/gui_backend.py :: Added probe_patterns() returning (names, call_count), enumerate_controls(light=True), lazy probing in read_window(), dump_app_controls(), and snapshot_from_enumeration(light=True, match_name=...), and timing counters on FakeGuiBackend
- tests/test_prompt_16z.py :: Updated delayed-poll test for 17C 2-read agreement (calls==2, waited=0.50s)
- tests/test_prompt_17b.py :: Updated poll count assertions for 17C 2-read agreement replacing node-count stability (polls==5, counts==[0,1,2])

### Deleted
- none


## Prompt 17D: Real-dump fixtures, Settings page catalog with verification, ai_usage tool, timing fix (2027-01-01)

### Created
- loca/core/settings_pages.py :: Settings catalog loader and rapidfuzz resolver (exact slug -> exact title/synonym -> fuzzy score >= 85 with >= 8 pt margin; never guesses)
- loca/data/settings_pages.json :: 45 Windows Settings pages with titles and synonyms (source="memory")
- tests/fixtures/ui/display_night_light.json :: Real Display-page Night light UIA fixture (no text values)
- tests/fixtures/ui/explorer_folder_context_menu.json :: Real Explorer folder context-menu UIA fixture (16 items)
- tests/fixtures/ui/notepad_empty.json :: Real empty Notepad UIA fixture (RichEditD2DPT)
- tests/test_prompt_17d.py :: Added 7 tests covering catalog validity, resolver margin/ambiguity, post-launch verification, ai_usage read-only/shortlist/counts, fixture-driven demos & gate matrix, dump --save confinement, and timing omission

### Modified
- docs/CAPABILITIES.md :: Added open_settings_page (catalog + verification) and ai_usage rows
- docs/DESIGN.md :: Added Prompt 17D design note on real-dump fixtures, Settings catalog/verification, ai_usage, and timing fix
- docs/PROGRESS.md :: Updated Status counts to 65 tools / 61 declared, snapshot ID 17D, and Prompt 17D Done row
- loca/__main__.py :: Wired QuotaGuard/screen consent/backend into SystemWindowsAgent, added --save PATH for --gui-dump-control, and omitted unmeasured phases in Notepad timing line
- loca/agents/gui_backend.py :: Added FakeGuiBackend.from_fixture(), preserved metadata in FakeGuiBackend.toggle_control(), and added dump_app_controls(save_path=...) confined to tests/fixtures/ui/
- loca/agents/system_windows.py :: Upgraded open_settings_page() with catalog resolution and optional 6s heading verification; added SAFE read-only ai_usage() tool
- loca/core/shortlist.py :: Added keyword boost for ai_usage on quota/token/usage/budget/limit queries
- tests/test_accuracy_9v.py :: Updated expected declaration count from 60 to 61
- tests/test_audio_display.py :: Added loca/core/settings_pages.py to rapidfuzz import allowlist
- tests/test_console.py :: Updated Registered Tools assertion from 64 to 65
- tests/test_crash_9u.py :: Updated ALL_REGISTERED_TOOL_NAMES count assertion from 64 to 65
- tests/test_prompt_15b.py :: Updated open_settings_page message assertion for new verification wording
- tests/test_prompt_15c.py :: Updated declaration count to 61 and open_settings_page example assertion
- tests/test_prompt_16a.py :: Updated expected full declaration count from 60 to 61
- tests/test_repair_9w.py :: Updated expected declaration count from 60 to 61
- tests/test_screen_agent.py :: Updated registry count to 65 and declaration count to 61
- tests/test_system_windows.py :: Updated SystemWindowsAgent tool count to 14 and added SAFE ai_usage assertion

### Deleted
- none


## Prompt 17E: Verification reason codes and Settings heading diagnostic (2027-01-02)

### Created
- tests/test_prompt_17e.py :: Added 12 tests covering all verification reason codes, zero exception-message leak, verified/mismatch handling, --settings-verify-demo gates/output/no-input, and --save confinement and fixture format

### Modified
- data/brain_usage.json :: Touched during full pytest run (not edited by agent, not committed to git; flagged in report)
- docs/DESIGN.md :: Added Prompt 17E design note on verification reason codes and --settings-verify-demo
- docs/PROGRESS.md :: Updated Status snapshot ID to 17E and added Prompt 17E Done row (65 tools / 61 declared unchanged)
- loca/__main__.py :: Added read-only run_settings_verify_demo() and --settings-verify-demo CLI dispatch
- loca/agents/gui_backend.py :: Added read-only get_top_heading_candidates(top_px=220, limit=10) on GuiBackend and FakeGuiBackend, and skipped is_password controls
- loca/agents/system_windows.py :: Added explicit reason codes and DEBUG traceback logging (no message leak) to _verify_settings_heading() and _open_settings_page()

### Deleted
- none


## Prompt 17F: Settings verification reads the page-title leaf (2027-01-02)

### Created
- tests/fixtures/ui/settings_title_accounts.json :: Real-row Settings Accounts/Your info title-band fixture (USERNAME/ACCOUNT_TYPE placeholders)
- tests/fixtures/ui/settings_title_dateandtime.json :: Real-row Settings Date & time title-band fixture with sidebar noise
- tests/fixtures/ui/settings_title_nightlight.json :: Real-row Settings Night light breadcrumb title-band fixture
- tests/fixtures/ui/settings_title_personalization.json :: Real-row Settings Personalization hub title-band fixture with PUA glyphs
- tests/test_prompt_17f.py :: Added 9 tests covering title-band extraction, 2-poll sequence verification, ancestor rejection, mismatch, unstable, empty/glyph band, stop flag, shared-function contract, and catalog landing field

### Modified
- docs/DESIGN.md :: Added Prompt 17F design note on DPI-independent title band, leaf-only verification, and 2-poll confirmation
- docs/PROGRESS.md :: Updated Status snapshot ID to 17F and added Prompt 17F Done row (65 tools / 61 declared unchanged)
- loca/__main__.py :: Updated run_settings_verify_demo() to call the shared verify_settings_page_heading() and print band/heights/breadcrumb/leaf/decision per poll
- loca/agents/gui_backend.py :: Added extract_settings_title_band(), top-level json/Path imports, and FakeGuiBackend.from_fixture_sequence()
- loca/agents/system_windows.py :: Added single shared verify_settings_page_heading() (300ms delay, 500ms/6s 2-poll confirm, unstable reason, StopFlag check), wired SystemWindowsAgent._verify_settings_heading() to it, and handled stopped status in open_settings_page
- loca/core/settings_pages.py :: Added optional landing field to SettingsPageEntry/ResolveResult and accepted_leaf_names() helper
- loca/data/settings_pages.json :: Added landing=["Your info"] to yourinfo (Accounts) entry only
- tests/test_prompt_17e.py :: Updated demo output assertions for 17F band/breadcrumb/leaf format and 2-poll confirmation

### Deleted
- none


## Prompt 17G: Title-row rule, faster polling, honest timeout reasons (2027-01-02)

### Created
- tests/fixtures/ui/settings_title_bluetooth_landing.json :: Real-row Bluetooth landing title-row fixture (Bluetooth & devices > Devices)
- tests/fixtures/ui/settings_title_datetime.json :: Real-row Date & time title-row fixture containing CLOCK_TEXT (h=66, top=144)
- tests/fixtures/ui/settings_title_display.json :: Real-row Display title-row fixture with body card 'Night light' (h=24)
- tests/fixtures/ui/settings_title_loading.json :: Real-row loading fixture (only Find a setting + chrome)
- tests/test_prompt_17g.py :: Added 8 tests covering title-row selection, body-text rejection, loading/slow/extension sequences, unconfirmed_timeout vs unstable vs heading_not_found, Bluetooth landing, HWND/PID cache, --overwrite protection, and threshold margins

### Modified
- docs/DESIGN.md :: Added Prompt 17G design note on median-height title-row rule (T=1.75 inferred from 5 pages), light-mode want_probe fix, caching, and honest timeout reasons
- docs/PROGRESS.md :: Updated Status snapshot ID to 17G and added Prompt 17G Done row (65 tools / 61 declared unchanged)
- loca/__main__.py :: Added --overwrite flag for --settings-verify-demo --save, per-poll phase timings/median_h/threshold/large_texts output, and saved all large texts + title row
- loca/agents/gui_backend.py :: Added TITLE_ROW_HEIGHT_RATIO=1.75, extract_settings_title_row(), wrapped extract_settings_title_band(), fixed light-mode want_probe bug, and added is_window_handle_alive() + find_window_calls counter
- loca/agents/system_windows.py :: Updated verify_settings_page_heading() with title-row/loading state, HWND/PID cache, 10s budget + 3s confirmation extension, post-sleep deadline check, unconfirmed_timeout vs unstable, and rich per-poll diagnostics
- loca/data/settings_pages.json :: Added landing=["Devices"] to bluetooth entry
- tests/test_prompt_17b.py :: Passed light=False explicitly where ToggleSwitch pattern probing is intended without match_name
- tests/test_prompt_17d.py :: Added realistic h=24 body text controls alongside h=47 title controls for median-height rule
- tests/test_prompt_17e.py :: Added realistic h=24 body text controls alongside h=47 title controls for median-height rule
- tests/test_prompt_17f.py :: Added realistic h=24 body text controls and updated catalog landing assertion to include bluetooth

### Deleted
- none


## Prompt 17H: Settings verification TypeError fix, cheap confirming poll (2027-01-02)

### Created
- tests/test_prompt_17h.py :: Added 6 tests covering real-typed stub poll-2 fix, all 5 fixture sequences, backend signature/return-type contract, cheap confirming re-read + stale fallback, pruning read counts, and demo traceback / SECRET isolation

### Modified
- docs/DESIGN.md :: Added Prompt 17H design note on is_window_handle_alive TypeError fix, real-typed stub, pruning, cheap confirming re-read, and dev traceback logging
- docs/PROGRESS.md :: Updated Status snapshot ID to 17H and added Prompt 17H Done row (65 tools / 61 declared unchanged)
- loca/__main__.py :: Added error_log_path, ERROR TRACEBACK printing + data/last_verify_error.txt write, reads=<n> demo output, and preserved last_fixture on fast re-reads
- loca/agents/gui_backend.py :: Fixed is_window_handle_alive() calling verify_window_identity(win_info) instead of (hwnd, pid); fixed current_snapshot_id attribute; added prune_top_ratio/read_counter to enumerate_controls(), and reread_title_row_elements() on GuiBackend and FakeGuiBackend
- loca/agents/system_windows.py :: Added _format_safe_traceback(), error_callback, WARNING-level logging (no tool console/model leak), cheap confirming re-read via reread_title_row_elements() with full-poll fallback, and prune_top_ratio=0.35

### Deleted
- none


## Prompt 18A: Model-driven GUI task loop (dry run first) (2027-01-02)

### Created
- loca/core/gui_loop.py :: General model-driven observe-decide-act-verify GUI loop (zero app/setting names), strict JSON action schema ignoring unknown fields, compact <untrusted_screen_data> observations (<=25 controls / 12 toggles), postcondition verification, QuotaGuard.can_fit waiting, interactive undo, and metadata-only data/agent_log.jsonl
- tests/test_prompt_18a.py :: Added 9 tests covering schema validation, reactive fixture toggle in 1 call, unverified toggle retries, click postconditions, gate/consents/dry-run/injection, limits/stop/quota/token estimate, undo/privacy log, no app/setting names scan, and CLI --agent-demo default dry run

### Modified
- docs/DESIGN.md :: Added Prompt 18A design note on the GUI loop, postconditions, injection containment, quota behaviour, dry run, and undo
- docs/PROGRESS.md :: Updated Status snapshot ID to 18A and added Prompt 18A Done row (65 tools / 61 declared unchanged)
- docs/SAFETY.md :: Added Prompt 18A section detailing what the model can and cannot propose/do, dry-run default, and privacy log
- loca/__main__.py :: Added run_agent_demo() and --agent-demo, --act, --max-steps CLI flags (using GROQ_API_KEY env var via os)
- loca/core/quota.py :: Added read-only can_fit(estimated_tokens) helper

### Deleted
- none


## Prompt 18B: Agent demo config fix, entry-point smoke tests, --print-prompt (2027-01-02)

### Created
- data/last_agent_error.txt :: Created during initial test_entrypoints run when _read_line_with_timeout raised NameError (gitignored, not committed)
- tests/test_entrypoints.py :: Added 6 entry-point smoke tests using real load_config() from config/settings.example.toml through main(), covering dry run, --act, --print-prompt, consent refusal, unavailable provider, SECRET isolation, and shared-factory check

### Modified
- data/agent_log.jsonl :: Appended by test_entrypoints main() smoke test (gitignored, not committed)
- data/gui_log.jsonl :: Appended by test_entrypoints main() --act smoke test (gitignored, not committed)
- docs/DESIGN.md :: Added Prompt 18B design note on shared build_provider_and_quota() factory, entry-point smoke tests, and --print-prompt
- docs/PROGRESS.md :: Updated Status snapshot ID to 18B and added Prompt 18B Done row (65 tools / 61 declared unchanged)
- loca/__main__.py :: Wired build_app() and run_agent_demo() to build_provider_and_quota(); added _read_line_with_timeout(), fixed ensure_gui_consent_cli() call signature/return, added --print-prompt flag, and safe error handling writing data/last_agent_error.txt
- loca/core/quota.py :: Added shared build_provider_and_quota(settings) factory reading provider/model/limits/key from brain.providers and provider_keys

### Deleted
- none


## Prompt 18C: Agent loop privacy policy, effect report, honest status (2027-01-02)

### Created
- loca/core/app_policy.py :: Single source of truth for can_list, can_title, is_browser, and can_read_for_agent reusing config lists (browsers and non-title-allowed apps unreadable)
- tests/test_prompt_18c.py :: Added 7 tests covering browser leak prevention, Call-1 window-list-only & token budgets, auto-observe 2-call verified/NOT VERIFIED status, effect report, dry-run safe navigation, two-state click undo with gate decline check, and use_screen browser refusal

### Modified
- data/agent_log.jsonl :: Appended by test_entrypoints main() smoke test (gitignored, not committed)
- data/gui_log.jsonl :: Appended by test_entrypoints main() --act smoke test (gitignored, not committed)
- docs/DESIGN.md :: Added Prompt 18C design note on readable-app policy, auto-observe, effect report, and honest status wording
- docs/PRIVACY.md :: Documented browsers/non-title-allowed apps are never sent and only control names of allowed apps may be sent
- docs/PROGRESS.md :: Updated Status snapshot ID to 18C and added Prompt 18C Done row (65 tools / 61 declared unchanged)
- docs/SAFETY.md :: Added Prompt 18C section listing what is never sent to the model
- loca/__main__.py :: Updated --print-prompt to Call-1 window-list-only and printed Model says / LOCA observed lines
- loca/agents/screen_agent.py :: Guarded _pick_target_window() with app_policy.can_read_for_agent() so browsers are never selected
- loca/core/gui_loop.py :: Enforced app_policy, Call-1 no controls/HEADING, auto-observe after open_settings_page/actions, describe_effect(), honest finished (verified)/(NOT VERIFIED) status, <=450-token prompt, dry-run safe navigation, and two-state label-flip click undo
- tests/test_entrypoints.py :: Updated scripted reply sequence for Call-1 observe action
- tests/test_prompt_18a.py :: Updated scripted sequences, build_observation selected_window_index, confirm_fn, and finished (verified) status assertions for 18C

### Deleted
- none


## Prompt 18D: Click reply repair, finish evidence, Explorer class policy, agent stats (2027-01-02)

### Created
- tests/test_prompt_18d.py :: Added 8 tests covering lenient reply shapes, 2 repair attempts & key/type-only diagnostics, finish evidence verification, sequential step numbering & single finish print, CabinetWClass-only Explorer policy, --agent-stats, --verbose truncation/privacy, and token budgets/main entrypoint

### Modified
- data/agent_log.jsonl :: Appended by test_entrypoints main() smoke test (gitignored, not committed)
- data/gui_log.jsonl :: Appended by test_entrypoints main() --act smoke test (gitignored, not committed)
- docs/DESIGN.md :: Added Prompt 18D design note on reply repair, finish evidence, class-based Explorer policy, and --agent-stats
- docs/PRIVACY.md :: Documented Explorer shell windows are locked and raw replies/rejection values are never stored
- docs/PROGRESS.md :: Updated Status snapshot ID to 18D and added Prompt 18D Done row (65 tools / 61 declared unchanged)
- docs/SAFETY.md :: Added Prompt 18D note on Explorer shell windows, key/type-only diagnostics, and --verbose privacy
- loca/__main__.py :: Added run_agent_stats(), --agent-stats, --verbose, and single final-block printing
- loca/agents/gui_backend.py :: Added read-only get_window_class(hwnd) (GetClassNameW on GuiBackend, fake lookup on FakeGuiBackend)
- loca/core/app_policy.py :: Restricted explorer.exe readability and titles strictly to CabinetWClass
- loca/core/gui_loop.py :: Added concrete JSON examples (<=520t), shape-lenient parser + string forms + numeric-string IDs, 2 repair attempts, describe_reply_shape(), finish evidence verification, sequential step numbering, --verbose 300-char console output, and status field in agent_log
- tests/test_prompt_18a.py :: Updated missing-expect toggle and repair_limit assertions for 18D
- tests/test_prompt_18c.py :: Updated explicit-finish status and single-final-print assertions for 18D

### Deleted
- none


## Prompt 18E: Element identity, evidence tiers, safe undo, human verdicts (2027-01-02)

### Created
- tests/test_prompt_18e.py :: Added 6 tests covering card-navigation final-ignored then toggle verified (state), evidence tiers & weak finish.evidence, new-window warning & Hyperlink refusal/safe undo, enriched ASK prompt & Hyperlink warning, grouped observations & instruction budget (<=600t), and schema_version=2 human verdicts & FALSE-VERIFIED/MISSED stats

### Modified
- data/agent_log.jsonl :: Appended by test_entrypoints main() smoke test (gitignored, not committed)
- data/gui_log.jsonl :: Appended by test_entrypoints main() --act smoke test (gitignored, not committed)
- docs/DESIGN.md :: Added Prompt 18E design note on element identity, evidence tiers, final-as-request, grouped observations, safe undo, and schema_version=2 verdicts
- docs/PRIVACY.md :: Documented only verdict labels (yes/no/skip) and opened process names (no titles) are stored
- docs/PROGRESS.md :: Updated Status snapshot ID to 18E and added Prompt 18E Done row (65 tools / 61 declared unchanged)
- docs/SAFETY.md :: Added Prompt 18E note on Hyperlink refusal in undo, enriched ASK prompts, new-window warnings, and safe identity-only undo
- loca/__main__.py :: Added human verdict prompt (yes/no/skip) after --act runs and upgraded run_agent_stats() with acted, unlabelled, v2 means, Verdicts, By tier, FALSE-VERIFIED, and MISSED
- loca/agents/gui_actions.py :: Added heading/is_undo kwargs to execute(), refused Hyperlink inside undo (hyperlink_refused_in_undo), enriched ASK prompts with control type/process/heading, and prompted with warning for Hyperlink in Settings
- loca/agents/gui_backend.py :: Added optional runtime_id/fingerprint fields to ControlInfo, read_runtime_id(), control_fingerprint(), find_control_by_identity(), and preserved identity in FakeGuiBackend.toggle_control()
- loca/core/gui_loop.py :: Rewrote post-action checks, effect reporting, and undo to resolve strictly by identity; added navigation/new-window detection, evidence tiers, final-as-request, grouped observations, Hyperlink-refusing undo, schema_version=2 log entries, and append_verdict_to_log()
- tests/test_prompt_18a.py :: Updated status tiers, final-ignored behavior, and identity-based element_gone assertions for 18E
- tests/test_prompt_18c.py :: Updated status tiers, final-ignored behavior, and effect report assertions for 18E
- tests/test_prompt_18d.py :: Updated status tiers and evidence assertions for 18E

### Deleted
- none


## Prompt 18F: Role identity, capability checks, confirmation with state (2027-01-02)

### Created
- tests/test_prompt_18f.py :: Added 9 tests covering two-state button label flip (2 calls, not navigation), navigation card + subpage button, switch polarity confirmation with current/expected state, RoleKey edge cases & no snapshot-id lookup, capability checks before ASK, declined-action memory, alias hint on real fixture, schema_version=3 log & stats matrix, and history compaction + token warning

### Modified
- data/agent_log.jsonl :: Appended by test_entrypoints main() smoke test (gitignored, not committed)
- data/gui_log.jsonl :: Appended by test_entrypoints main() --act smoke test (gitignored, not committed)
- docs/DESIGN.md :: Added Prompt 18F design note on RoleKey identity, navigation redefinition, printed tier evidence, capability checks, declined-action memory, alias hints, schema_version=3, and stats matrix
- docs/PROGRESS.md :: Updated Status snapshot ID to 18F and added Prompt 18F Done row (65 tools / 61 declared unchanged)
- docs/SAFETY.md :: Added Prompt 18F note on confirmation showing current/expected state, capability safety, and what verified can/cannot prove
- loca/__main__.py :: Upgraded run_agent_stats() to separate v1/v2/v3, print tier x verdict matrix, and report FALSE-VERIFIED/MISSED with v3 counts
- loca/agents/gui_actions.py :: Added optional confirm_extra kwarg to execute() to carry current/expected state description for toggle confirmations
- loca/agents/gui_backend.py :: Added role_key field on ControlInfo, build_role_key() (excludes rect/name/state), assign_role_keys_from_parents(), find_controls_by_role(), updated control_fingerprint()/find_control_by_identity() to RuntimeId-first with RoleKey fallback, and preserved role_key in FakeGuiBackend
- loca/core/gui_loop.py :: Added resolve_after_control(), _is_clickable(), capability checks before ASK, declined-action memory, toggle confirmation state text, switch alias hint, redefined navigation, printed tier evidence, compact 4-step history + token warning (>4000), and schema_version=3 logging
- tests/test_prompt_18e.py :: Updated 3 assertions for 18F control gone tier, RoleKey replaced-control distinction, and schema_version=3

### Deleted
- none


## Prompt 18G: Real Groq limits, provider headers, per-model budgets, agent preflight (2027-01-02)

### Created
- tests/test_prompt_18g.py :: Added 7 tests covering release() on unsent calls & 429 counting once, 7-header whitelist & clamp-down-only tracking, 429 exhaustion & fallback retry, per-model buckets/overrides & fallback disabled, agent preflight before GUI backend & schema_version=4 model stats split, per-model ai_usage output, and 8/90/7500/190000 defaults

### Modified
- config/settings.example.toml :: Added Groq Free plan limits comment (2027-01-02) and commented-out optional fallback models list
- data/agent_log.jsonl :: Appended by test_entrypoints main() smoke test (gitignored, not committed)
- data/gui_log.jsonl :: Appended by test_entrypoints main() --act smoke test (gitignored, not committed)
- docs/DESIGN.md :: Documented Prompt 18G counting rule, header truth, per-model budgets/fallback, preflight, and schema_version=4
- docs/PRIVACY.md :: Documented no new data sent and only 7 whitelisted rate-limit headers read in memory
- docs/PROGRESS.md :: Updated Status snapshot ID to 18G and added Prompt 18G Done row (65 tools / 61 declared unchanged)
- loca/__main__.py :: Updated run_agent_stats() to separate v1/v2/v3/v4 and split tasks and FALSE-VERIFIED/MISSED by model
- loca/agents/system_windows.py :: Updated ai_usage tool output to show per-model minute/day usage and optional Groq provider remaining line
- loca/core/gui_loop.py :: Added check_agent_preflight() before Step 1, select_model() fallback with once-per-switch notice & 429 retry, release() on unsent calls, and schema_version=4 model logging
- loca/core/llm_client.py :: Added RATE_LIMIT_HEADERS, extract_rate_limit_headers(), _post_endpoint_json_meta(), _send_chat_payload_meta(), and trailing BrainResult fields (rate_limit_headers, http_status, was_sent, model_used)
- loca/core/quota.py :: Updated default max_calls_per_day to 90, added parse_reset_duration_seconds(), per-(provider, model) buckets, release(), record_provider_headers() (clamp down only + 429 exhaustion), select_model(), check_agent_preflight(), and get_all_model_statuses()
- loca/utils/config.py :: Updated ProviderConfig max_calls_per_day default to 90, added models/model_limits fields and BrainConfig allow_model_fallback/agent_allow_fallback
- tests/test_prompt_15b.py :: Updated old max_calls_per_day == 150 assertions to 90
- tests/test_prompt_18e.py :: Updated schema_version == 3 assertion to 4
- tests/test_prompt_18f.py :: Updated schema_version == 3 assertion to 4 and v3=1/v4=1 schema line

### Deleted
- none
