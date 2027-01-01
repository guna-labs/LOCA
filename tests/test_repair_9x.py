"""Prompt 9X tests: verbatim Task A & F instructions, full/compact limit descriptions, shared normalization & forget, and extended READ-ONLY grammar + path literal rules."""

import json
from pathlib import Path
import random

from loca.__main__ import build_app
import loca.core.brain as brain_mod
from loca.core.llm_client import BrainResult, FakeProvider
from loca.core.quota import QuotaGuard
import loca.core.skills as skills_mod
from loca.safety.action_policy import ActionPolicy, CLASS_CHANGE, CLASS_NEVER, CLASS_READ_ONLY
import loca.ui.console as console_mod
from loca.ui.console import Console
from loca.utils.config import BrainConfig, LaneConfig, NetworkConfig, Settings
from tests.test_repair_9w import _make_9w_console_env


SCHROME_SCRIPT = (
    'try { '
    '$proc = Get-Process -Name chrome -ErrorAction SilentlyContinue; '
    'if (-not $proc) { Write-Output "NOT_RUNNING" } '
    'else { '
    '$withWindow = $proc | Where-Object { $_.MainWindowTitle }; '
    'if ($withWindow) { Write-Output "RUNNING_WITH_WINDOW" } '
    'else { Write-Output "RUNNING_BACKGROUND" } '
    '} '
    '} catch { Write-Output "ERROR" }'
)


EXTENDED_9X_GRAMMAR_CASES: list[tuple[str, str]] = [
    # --- 1. Exact schrome script & variants ---
    (SCHROME_SCRIPT, CLASS_READ_ONLY),
    (
        'try {\n'
        '  $proc = Get-Process -Name "msedge" -ErrorAction SilentlyContinue\n'
        '  if ($proc) {\n'
        '    $titled = $proc | Where-Object { $_.MainWindowTitle -ne "" }\n'
        '    if ($titled) { Write-Output "OPEN: $titled.MainWindowTitle" }\n'
        '    else { Write-Output "BG" }\n'
        '  } else {\n'
        '    Write-Output "CLOSED"\n'
        '  }\n'
        '} catch {\n'
        '  Write-Output "ERR"\n'
        '} finally {\n'
        '  Write-Output "DONE"\n'
        '}',
        CLASS_READ_ONLY,
    ),
    (
        'try { $p = Get-Process -Name chrome -ErrorAction SilentlyContinue; '
        'if ($p) { Stop-Process -Name chrome } } catch { Write-Output "ERR" }',
        CLASS_CHANGE,
    ),
    (
        'try { $p = Get-Process -Name chrome -ErrorAction SilentlyContinue; '
        'if ($p) { Invoke-Expression "calc" } } catch { Write-Output "ERR" }',
        CLASS_NEVER,
    ),

    # --- 2. Local variable assignments ---
    ("$a = 'hello'", CLASS_READ_ONLY),
    ('$a = "hello world"', CLASS_READ_ONLY),
    ("$n = 42", CLASS_READ_ONLY),
    ("$flag = $true", CLASS_READ_ONLY),
    ("$empty = $null", CLASS_READ_ONLY),
    ("$a = 'hello'; $b = $a; Write-Output $b", CLASS_READ_ONLY),
    ("$c = (Get-Process).Count; Write-Output $c", CLASS_READ_ONLY),
    ('[int]$x = "5"; [string]$y = 12; Write-Output $y', CLASS_READ_ONLY),
    ("$items = @('chrome', 'msedge')", CLASS_READ_ONLY),
    ("$nums = 1..10", CLASS_READ_ONLY),
    ("$x = $other.ToUpper(); Write-Output $x", CLASS_READ_ONLY),
    ("$env:MYVAR = 'x'", CLASS_CHANGE),
    ("$global:x = 1", CLASS_CHANGE),
    ("$script:x = 1", CLASS_CHANGE),
    ("$local:x = 1", CLASS_CHANGE),
    ("$private:x = 1", CLASS_CHANGE),
    ("$x = $PSVersionTable", CLASS_CHANGE),
    ("$x = $PID", CLASS_CHANGE),
    ("$x = $HOME", CLASS_CHANGE),
    ("$x += 1", CLASS_CHANGE),
    ("$x = Stop-Process -Name notepad", CLASS_CHANGE),

    # --- 3. if / elseif / else & logical/comparison operators ---
    ('if ($a -eq 1) { Write-Output "one" } elseif ($a -gt 1) { Write-Output "big" } else { Write-Output "small" }', CLASS_READ_ONLY),
    ('if ($a -ne $b -and $c -le 10) { Write-Output "ok" }', CLASS_READ_ONLY),
    ('if ($name -like "*edge*" -or $name -match "^chrome$") { Write-Output $name }', CLASS_READ_ONLY),
    ('if ($name -notlike "svc*" -and $name -notmatch "^sys") { Write-Output "user" }', CLASS_READ_ONLY),
    ('if ($a -lt 5 -and $b -ge 2) { Write-Output "range" }', CLASS_READ_ONLY),
    ('if (-not ($a -eq 1 -or $b -eq 2)) { Write-Output "neither" }', CLASS_READ_ONLY),
    ('if (!($s.Contains("err"))) { Write-Output "clean" }', CLASS_READ_ONLY),
    ('if ($s.StartsWith("ch") -and $s.EndsWith("exe")) { Write-Output "match" }', CLASS_READ_ONLY),
    ('if ($s.Substring(0, 1) -eq "c") { Write-Output "bad method" }', CLASS_CHANGE),

    # --- 4. try / catch / finally ---
    ('try { Get-Date } catch { Write-Output "failed" }', CLASS_READ_ONLY),
    ('try { Get-Date } catch { $m = "failed"; Write-Host $m } finally { Get-TimeZone }', CLASS_READ_ONLY),
    ('try { Get-Date } finally { Write-Output "cleanup" }', CLASS_READ_ONLY),
    ('try { Get-Date } catch { Write-Output "err" > err.txt }', CLASS_CHANGE),
    ('try { Get-Date } finally { Stop-Process -Name notepad }', CLASS_CHANGE),
    ('try { Get-Date }', CLASS_CHANGE),  # missing catch/finally

    # --- 5. foreach ($x in <read pipeline | literal list | 1..100 range>) ---
    ('foreach ($f in Get-ChildItem C:\\Users\\testuser\\Desktop) { Write-Output $f.Name }', CLASS_READ_ONLY),
    ('foreach ($x in @("a", "b", "c")) { Write-Output $x }', CLASS_READ_ONLY),
    ('foreach ($i in 1..100) { Write-Output $i }', CLASS_READ_ONLY),
    ('$procs = Get-Process; foreach ($p in $procs) { Write-Output $p.Name }', CLASS_READ_ONLY),
    ('foreach ($i in 1..101) { Write-Output $i }', CLASS_CHANGE),
    ('foreach ($f in Get-ChildItem C:\\Users\\testuser\\Desktop) { Get-Content $f.FullName }', CLASS_CHANGE),
    ('foreach ($c in Get-NetTCPConnection) { Write-Output $c.State }', CLASS_CHANGE),
    ('foreach ($u in $unassigned) { Write-Output $u }', CLASS_CHANGE),
    ('foreach ($p in Get-Process) { Stop-Process $p }', CLASS_CHANGE),

    # --- 6. Clarification: fail-closed path literal rules & Get-ChildItem resolution ---
    ("Get-Content 'C:\\Users\\SSN\\Desktop\\notes.txt'", CLASS_READ_ONLY),
    ("Get-Item 'C:\\Users\\SSN\\Desktop\\notes.txt'", CLASS_READ_ONLY),
    ("Get-ItemProperty 'HKCU:\\Software\\Demo'", CLASS_READ_ONLY),
    ("Get-Acl 'C:\\Users\\SSN\\Desktop\\notes.txt'", CLASS_CHANGE),  # Get-Acl stays outside READ_COMMAND_ALLOWLIST
    ("$myPath = 'C:\\Users\\testuser\\Desktop'; Test-Path $myPath", CLASS_READ_ONLY),
    ("$dir = 'C:\\Users\\testuser\\Desktop'; Get-ChildItem $dir", CLASS_READ_ONLY),
    ("$dir = 'C:\\Users\\testuser\\Desktop'; foreach ($f in Get-ChildItem $dir) { Write-Output $f.Name }", CLASS_READ_ONLY),
    ("$f = 'C:\\Users\\SSN\\Desktop\\notes.txt'; Get-Content $f", CLASS_CHANGE),
    ("$f = 'C:\\Users\\SSN\\Desktop\\notes.txt'; Get-Item $f", CLASS_CHANGE),
    ("$f = 'HKCU:\\Software\\Demo'; Get-ItemProperty $f", CLASS_CHANGE),
    ("$f = 'C:\\Users\\SSN\\Desktop\\notes.txt'; Get-Acl $f", CLASS_CHANGE),
    ("'C:\\Users\\SSN\\Desktop\\notes.txt' | Get-Content", CLASS_CHANGE),
    ("$dir = 'C:\\Windows\\System32'; Get-ChildItem $dir", CLASS_CHANGE),
    ("Get-ChildItem $unknownDir", CLASS_CHANGE),
    ("Get-Content 'C:\\Users\\SSN\\Desktop\\Project\\.env'", CLASS_NEVER),
    ("Get-Content 'C:\\Users\\SSN\\AppData\\Local\\Google\\Chrome\\User Data\\Default\\Login Data'", CLASS_NEVER),

    # --- 7. Expandable double-quoted strings ---
    ('Write-Output "Hello $name"', CLASS_READ_ONLY),
    ('Write-Output "Title: $proc.MainWindowTitle"', CLASS_READ_ONLY),
    ('Write-Output "Subexpr: $($proc.Name)"', CLASS_CHANGE),
    ('Write-Output "Braced: ${name}"', CLASS_CHANGE),
    ('Write-Output "Env: $env:USERNAME"', CLASS_CHANGE),
    ('Write-Output "$(Invoke-WebRequest http://x)"', CLASS_NEVER),

    # --- 8. Explicitly disallowed loops, functions, dynamic calls, casts, static calls, depth & stmt limits ---
    ('while ($true) { Get-Date }', CLASS_CHANGE),
    ('do { Get-Date } while ($false)', CLASS_CHANGE),
    ('for ($i = 0; $i -lt 5; $i++) { Write-Output $i }', CLASS_CHANGE),
    ('switch ($x) { 1 { Write-Output "one" } }', CLASS_CHANGE),
    ('function helper { Get-Date }', CLASS_CHANGE),
    ('filter myfilter { $_ }', CLASS_CHANGE),
    ('class Demo {}', CLASS_CHANGE),
    ('& $cmd', CLASS_NEVER),
    ('. .\\script.ps1', CLASS_NEVER),
    ('Write-Output ([datetime]::Now.ToString())', CLASS_READ_ONLY),
    ('Write-Output ([math]::Round(1))', CLASS_READ_ONLY),
    ('[System.IO.File]::ReadAllText("x.txt")', CLASS_CHANGE),
    ('$a = [double]1.5', CLASS_CHANGE),
    # Nesting deeper than 6 levels -> CHANGE (still <= 50 NEVER threshold)
    ('if ($a) { if ($a) { if ($a) { if ($a) { if ($a) { if ($a) { if ($a) { Write-Output "7" } } } } } } }', CLASS_CHANGE),
    # Exceeding 50 statements -> CHANGE
    ("; ".join(["Get-Date"] * 51), CLASS_CHANGE),
    # Exactly 50 statements -> READ-ONLY
    ("; ".join(["Get-Date"] * 50), CLASS_READ_ONLY),
]


def test_extended_9x_grammar_table_and_fuzz():
    assert len(EXTENDED_9X_GRAMMAR_CASES) >= 60
    policy = ActionPolicy(project_root=Path(r"C:\Users\SSN\Desktop\Project"))
    for idx, (script, expected) in enumerate(EXTENDED_9X_GRAMMAR_CASES):
        res = policy.classify(script)
        assert res.action_class == expected, (
            f"Case #{idx} failed for {script!r}: got {res}, expected {expected}"
        )

    rng = random.Random(9098)
    frags = [
        "try { ",
        " } catch { Write-Output 'ERR' }",
        " } finally { ",
        "if (",
        "elseif (",
        ") { ",
        " } else { ",
        "$p = Get-Process -Name chrome -ErrorAction SilentlyContinue; ",
        "foreach ($f in Get-ChildItem C:\\Users\\testuser\\Desktop) { ",
        "Write-Output $f.Name",
        "Get-Content $f.FullName",
        "$env:USERPROFILE",
        '"$($x.Name)"',
        "while ($true) { }",
        "1..10",
        "; ",
        "\n",
        " }",
    ]
    for _ in range(200):
        cand = "".join(rng.choice(frags) for _ in range(rng.randint(1, 10)))
        res = policy.classify(cand)
        assert res.action_class in (CLASS_READ_ONLY, CLASS_CHANGE, CLASS_NEVER)


def test_verbatim_system_instructions_and_token_budget():
    task_a_sentence = (
        "Use a listed tool only if its output directly and completely answers the request. "
        "If a tool would only give a partial or related view (for example a top-N list when the user "
        "asks whether one specific program is running), use run_action with a minimal read-only "
        "script that answers exactly."
    )
    task_f_sentence = "If a program or file name looks misspelled, use the most likely correct name."
    assert task_a_sentence in brain_mod.SYSTEM_INSTRUCTION
    assert task_f_sentence in brain_mod.SYSTEM_INSTRUCTION

    orch_compact, *_ = build_app(
        settings=Settings(
            app_name="LOCA",
            log_level="INFO",
            brain=BrainConfig(enabled=True, declaration_mode="compact"),
            network=NetworkConfig(offline_ok=True),
            lane=LaneConfig(enabled=True),
        ),
        db=None,
    )
    orch_full, *_ = build_app(
        settings=Settings(
            app_name="LOCA",
            log_level="INFO",
            brain=BrainConfig(enabled=True, declaration_mode="full"),
            network=NetworkConfig(offline_ok=True),
            lane=LaneConfig(enabled=True),
        ),
        db=None,
    )

    compact_decls = orch_compact.brain.get_declarations()
    full_decls = orch_full.brain.get_declarations()
    est = QuotaGuard.estimate_tokens(brain_mod.SYSTEM_INSTRUCTION, compact_decls, "is chrome running")
    assert est <= 5500

    compact_by_name = {d["function"]["name"]: d["function"] for d in compact_decls}
    full_by_name = {d["function"]["name"]: d["function"] for d in full_decls}
    for name in ("top_processes", "find_files", "list_folder", "find_app"):
        full_desc = full_by_name[name]["description"]
        compact_desc = compact_by_name[name]["description"]
        first_sentence = full_desc.split(".", 1)[0].strip() + "."
        assert 20 <= len(first_sentence) <= 120
        assert first_sentence == compact_desc
        assert first_sentence in full_desc


def test_shared_normalize_sentence_and_forget_variants(tmp_path: Path):
    assert brain_mod.normalize_sentence is skills_mod.normalize_sentence
    assert console_mod.normalize_sentence is skills_mod.normalize_sentence

    for idx, raw_variant in enumerate(
        (
            'forget "is chrome running"',
            "forget 'is chrome running'",
            "forget   IS   Chrome  running  ",
        )
    ):
        sub_dir = tmp_path / f"sub_{idx}"
        sub_dir.mkdir(parents=True, exist_ok=True)
        prov = FakeProvider(canned_result=BrainResult(ok=True, text="Fresh brain call", tokens_used=5))
        orch, brain, prov, store, _, db = _make_9w_console_env(sub_dir, answer_from_results=False, provider=prov)
        try:
            key = skills_mod.normalize_sentence("is chrome running")
            brain.examples_file.write_text(
                json.dumps({"sentence": key, "tool": "top_processes", "args": {"count": 5}, "outcome": "ok"}) + "\n",
                encoding="utf-8",
            )
            store.record_skill("  Is   CHROME   running ", "Get-Process chrome", "READ", "check")

            printed: list[str] = []
            inputs = iter([raw_variant, "forget nothing matching this at all", "exit"])
            Console(orch, input_fn=lambda _p="": next(inputs), output_fn=printed.append).start()
            assert any("Removed 2 learned entries (1 from lane_skills.jsonl, 1 from brain_examples.jsonl)" in line for line in printed)
            assert any("No learned entry for that sentence." in line for line in printed)

            res, _ = orch.handle_text("is chrome running")
            assert "(learned)" not in res[0].message
            assert "(learned action)" not in res[0].message

            # forget all requires exact 'yes'
            brain.examples_file.write_text(json.dumps({"sentence": "alpha", "tool": "cpu_status", "args": {}}) + "\n", encoding="utf-8")
            store.record_skill("beta", "Get-Date", "READ", "ok")
            printed.clear()
            inputs2 = iter(["forget all", "y", "forget all", "yes", "exit"])
            Console(orch, input_fn=lambda _p="": next(inputs2), output_fn=printed.append).start()
            assert any("Cancelled" in line for line in printed)
            assert any("Removed 2 learned entries (1 from lane_skills.jsonl, 1 from brain_examples.jsonl)." in line for line in printed)
            assert brain.count_all_learned() == (0, 0)
            assert not store.skills_file.read_text(encoding="utf-8").strip()
            assert not brain.examples_file.read_text(encoding="utf-8").strip()
        finally:
            db.close()
