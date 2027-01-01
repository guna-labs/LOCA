# Building and Testing a Clean LOCA Release

## Build a Release Archive

Run the allowlist release builder from the project root:

```powershell
.venv\Scripts\python.exe scripts\make_release.py
```

The script writes the verified zip to:

```text
C:\Users\SSN\Desktop\loca-releases\loca_release_<UTC timestamp>.zip
```

Included strictly by allowlist: `loca/` (no `__pycache__`), `tests/`, `docs/` (including `docs/reference/`), `scripts/`, `eval/eval_set.json`, `README.md`, `requirements*.txt`, `config/settings.example.toml`, and `.env.example`.

Never included: `.env`, `.venv`, `data/`, `logs/`, `backups/`, `.git`, `*.db`, `*.sqlite`, `*.log`, `*.jsonl`, `*.pyc`, or eval run outputs.

After creating the zip, `make_release.py` inspects every entry name and scans every text member in-process for secret patterns (`gsk_...`, non-placeholder `GROQ_API_KEY=...`, generic long `api_key=...`). If any hit is found, the zip is deleted immediately, only the file name and pattern name are printed, and the script exits non-zero.

## Clean Install Test (`pending user run`)

Perform this manual check on a clean folder to verify the release archive stands on its own:

1. Create a new empty directory (for example `C:\temp\loca_clean_test`).
2. Extract the release zip into that directory.
3. Open PowerShell inside the extracted directory and create a virtual environment:
   ```powershell
   py -3.11 -m venv .venv
   ```
4. Install pinned dependencies:
   ```powershell
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
5. Copy the example environment and configuration files:
   ```powershell
   Copy-Item .env.example .env
   Copy-Item config\settings.example.toml config\settings.toml
   ```
6. Open `.env` in a text editor and paste your real Groq API key (optional — LOCA runs offline rules without it).
7. Run the automated test suite:
   ```powershell
   .venv\Scripts\python.exe -m pytest -q
   ```
8. Verify startup and launch LOCA:
   ```powershell
   .venv\Scripts\python.exe -m loca --check
   .venv\Scripts\python.exe -m loca
   ```
