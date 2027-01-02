# LOCA Privacy Notice

This document describes what LOCA sends to the cloud AI provider, when it sends it, what stays local, and what redaction actually exists in the code (`loca/core/llm_client.py`, `loca/core/brain.py`, `loca/core/answers.py`, `loca/agents/screen_agent.py`).

## Cloud Provider
- **Who:** Groq Cloud (`https://api.groq.com/openai/v1/chat/completions`, hardcoded host allowlist in `loca/core/llm_client.py`).
- **Auth:** `GROQ_API_KEY` from `.env` is sent strictly inside the HTTP `Authorization: Bearer` header. It is never placed in any prompt or message body and is scrubbed from error strings via `redact_key`.

## What Is Sent and When
1. **First-call intent routing (`GroqProvider.propose`, when `[brain].enabled = true` and offline rules/learned cache miss):**
   - **Sent:** your typed sentence, the system instruction, the model-visible tool declarations, and at most one previous clarifying question/answer exchange (120 s TTL).
   - **Redaction:** **NONE** on the typed sentence. Do not type passwords, tokens, or private secrets into commands.
2. **Second-call answer from results (`GroqProvider.answer_text`, ONLY when `[brain].answer_from_results = true` — default OFF):**
   - **Sent:** your original sentence, a fixed untrusted-data instruction, and a capped copy of qualifying system-info tool results (`answer_tools`) or share-safe `READ-ONLY` lane scripts. No tool declarations are sent.
   - **Redaction:** `redact_for_answer` in `loca/core/answers.py` replaces profile paths/usernames with `<user>`, replaces MAC addresses, emails, `>= 32`-character tokens, and lines mentioning `password`/`secret`/`token`/`key`/`credential`/`api_key` with `[removed]`, caps length, and refuses to send if more than half of non-whitespace text was removed.
3. **Screen reading (`use_screen`, ONLY when `[brain].screen_control_enabled = true` — default OFF — AND explicit consent is granted):**
   - **Sent:** a goal string (with state-claim words neutralized) plus compact text observations of visible non-blocked windows: process name, window class, title (only for `screen_title_apps`, else `(hidden)`), control type, truncated name, and toggle/check/select state.
   - **Redaction:** Password fields (`IsPassword`) and edit/document text values are never read; blocked apps (`screen_blocked_apps`) are skipped; non-allowed window titles are replaced with `(hidden)`. **There is NO regex redaction on allowed window titles or control names.**

## What Is Never Sent
- `.env` or `GROQ_API_KEY` in any prompt body.
- Your SQLite history (`data/loca.db`), logs (`logs/loca.log`), or `config/settings.toml`.
- Screenshots, audio, keystrokes, or blocked-app window contents.
- Browser tab titles, bookmarks, page text, or control names from browsers (`chrome.exe`, `msedge.exe`, `firefox.exe`, `brave.exe`, `opera.exe`, `vivaldi.exe`) or any app outside `screen_title_apps` (Settings, File Explorer, Notepad, Calculator). Only control names of those four allowed apps may be sent when screen reading / `--agent-demo` is enabled and consented.
- Explorer shell windows (`Shell_TrayWnd`, `Progman`, `WorkerW`, unknown class) — only `CabinetWClass` is readable. Raw model replies (`--verbose`) and rejection field values are never stored in `data/agent_log.jsonl` or shown in `--agent-stats`.
- Data flow is unchanged in Prompt 18E: `data/agent_log.jsonl` (`schema_version=2`) adds only status tiers, opened process names (no titles), and human verdicts (`yes`/`no`/`skip`) — never goal text or raw replies.
- File contents, unless a qualifying tool/read-only action explicitly returns text inside its result while `answer_from_results = true`.

## What Is Stored Locally
- `data/loca.db` — command history, tool names, masked arguments, outcomes.
- `logs/loca.log` — rotating diagnostic logs (tracebacks stay here).
- `data/brain_usage.json` — daily token and call counts.
- `data/brain_examples.jsonl` — learned phrase-to-tool mappings.
- `data/lane_skills.jsonl` and `data/lane_log.jsonl` — learned scripts and redacted action-lane logs.
- `data/consent.json` — versioned screen-reading consent (`screen`) and one-time cloud notice flag (`cloud_notice_version`).

## Controls
- Run `privacy` in LOCA anytime for the short summary.
- Run `revoke screen consent` in LOCA anytime to remove your screen-reading consent.
- Clear learned data with `forget last`, `forget all`, or `forget <exact sentence>`.

- **Rate-Limit Headers (Prompt 18G):** No new user data is sent to the cloud. After each Groq response (success or error), LOCA reads ONLY the 7 whitelisted rate-limit headers (`x-ratelimit-{limit,remaining,reset}-{requests,tokens}`, `retry-after`) in memory as numbers/durations; no other header (such as `Set-Cookie` or `Authorization`) is read, stored, or logged.
