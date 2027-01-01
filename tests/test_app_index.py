"""Unit tests for Start menu application indexing, resolution, and protection checks.

Covers parse_start_apps, normalize, resolve thresholds, and whole-word protection.
Built in Prompt 6.
"""

import json
import pytest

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


def test_normalize():
    assert normalize("Visual Studio Code") == "visual studio code"
    assert normalize("Google Chrome!!!") == "google chrome"
    assert normalize("  Adobe   Photoshop  Express... ") == "adobe photoshop express"
    assert normalize("7-Zip File Manager") == "7 zip file manager"
    assert normalize("Notepad++") == "notepad++"
    assert normalize("C++") == "c++"
    assert normalize("C#") == "c#"
    assert normalize("AT&T") == "at&t"
    assert normalize("") == ""


def test_parse_start_apps_array_and_single_object():
    # Array
    arr_json = json.dumps([
        {"Name": "Calculator", "AppID": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"},
        {"Name": "Notepad", "AppID": "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\notepad.exe"},
    ])
    entries = parse_start_apps(arr_json)
    assert len(entries) == 2
    assert entries[0] == ("Calculator", "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App")
    assert entries[1] == ("Notepad", "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\notepad.exe")

    # Single object
    obj_json = json.dumps({"Name": "Settings", "AppID": "windows.immersivecontrolpanel_cw5n1h2txyewy!microsoft.windows.immersivecontrolpanel"})
    entries_single = parse_start_apps(obj_json)
    assert len(entries_single) == 1
    assert entries_single[0][0] == "Settings"


def test_parse_start_apps_skips_invalid_and_duplicates():
    raw_data = [
        {"Name": "", "AppID": "ValidAppID"},  # Empty name
        {"Name": "   ", "AppID": "ValidAppID2"},  # Whitespace name
        {"Name": "NoAppID", "AppID": ""},  # Empty AppID
        {"Name": "ControlCharApp", "AppID": "App\x00Bad"},  # Control char
        {"Name": "TooLongApp", "AppID": "A" * 261},  # AppID > 260
        {"Name": "SemiApp", "AppID": "Bad;AppID"},  # Semicolon
        {"Name": "QuoteApp", "AppID": 'Bad"AppID'},  # Quote
        {"Name": "PipeApp", "AppID": "Bad|AppID"},  # Pipe
        {"Name": "AmpApp", "AppID": "Bad&AppID"},  # Ampersand
        {"Name": "AngleApp", "AppID": "Bad<AppID>"},  # Angle brackets
        {"Name": "CaretApp", "AppID": "Bad^AppID"},  # Caret
        {"Name": "PercentApp", "AppID": "Bad%AppID"},  # Percent
        {"Name": "BacktickApp", "AppID": "Bad`AppID"},  # Backtick
        # Valid entry duplicated
        {"Name": "Chrome", "AppID": "Chrome.AppID"},
        {"Name": "Chrome", "AppID": "Chrome.AppID"},
        # Non-ASCII name
        {"Name": "Intel® Command Center", "AppID": "Intel.Graphics_8wekyb3d8bbwe!App"},
    ]
    entries = parse_start_apps(json.dumps(raw_data))
    assert len(entries) == 2
    assert entries[0] == ("Chrome", "Chrome.AppID")
    assert entries[1] == ("Intel® Command Center", "Intel.Graphics_8wekyb3d8bbwe!App")


def test_parse_start_apps_invalid_json():
    with pytest.raises(ValueError) as exc:
        parse_start_apps("Not Valid JSON {{{")
    assert "Failed to parse application list JSON" in str(exc.value)

    with pytest.raises(ValueError) as exc:
        parse_start_apps("12345")
    assert "must be an array or object" in str(exc.value)


def test_resolve_query_validation():
    index = [("Notepad", "notepad.exe")]
    # Empty query
    with pytest.raises(ValueError):
        resolve("", index)
    # Exceeds 60 chars
    with pytest.raises(ValueError):
        resolve("a" * 61, index)
    # Forbidden characters (e.g. ;, ", !)
    with pytest.raises(ValueError):
        resolve("notepad; calc", index)
    with pytest.raises(ValueError):
        resolve("notepad!", index)


def test_resolve_exact_match_and_duplicates():
    index = [
        ("Google Chrome", "Chrome.AUMID"),
        ("Firefox", "Firefox.AUMID"),
        ("Calendar", "Calendar.AUMID.1"),
        ("Calendar", "PackageFamily!CalendarApp"),
        ("Notepad", "Notepad.AUMID"),
        ("Notepad++", "NotepadPlusPlus.AUMID"),
    ]
    # Exact normalized match
    res = resolve("google chrome", index)
    assert isinstance(res, Match)
    assert res.entry[0] == "Google Chrome"
    assert res.score == 100.0

    # Case insensitive exact match
    res2 = resolve("FIREFOX", index)
    assert isinstance(res2, Match)
    assert res2.entry[0] == "Firefox"

    # Notepad vs Notepad++ exact matches
    res_np = resolve("notepad", index)
    assert isinstance(res_np, Match)
    assert res_np.entry[0] == "Notepad"

    res_npp = resolve("notepad++", index)
    assert isinstance(res_npp, Match)
    assert res_npp.entry[0] == "Notepad++"

    # Duplicate names in index -> Match opening the first in stable order (package-family first)
    res_dup = resolve("calendar", index)
    assert isinstance(res_dup, Match)
    assert res_dup.entry == ("Calendar", "PackageFamily!CalendarApp")
    assert res_dup.note == "(2 entries are named Calendar; opened the first)"

    # Duplicate names where one is protected -> returns protected entry
    index_prot_dup = [
        ("Developer Prompt", "DevPrompt.exe"),
        ("Developer Prompt", "C:\\Windows\\System32\\cmd.exe"),
    ]
    res_prot_dup = resolve("developer prompt", index_prot_dup)
    assert isinstance(res_prot_dup, Match)
    assert res_prot_dup.entry[1] == "C:\\Windows\\System32\\cmd.exe"


def test_resolve_fuzzy_match_and_ambiguity():
    index = [
        ("Visual Studio Code", "VSCode.AUMID"),
        ("Visual Studio 2022", "VS2022.AUMID"),
        ("Calculator", "Calc.AUMID"),
        ("Calendar", "Cal.AUMID"),
        ("WhatsApp", "WhatsApp.AUMID"),
    ]

    # Clearly better match: "whatsapp"
    res_wa = resolve("whatsapp", index)
    assert isinstance(res_wa, Match)
    assert res_wa.entry[0] == "WhatsApp"

    # "calculator" vs "calendar" on query "calc"
    # "calc" token matches calculator better
    res_calc = resolve("calculator", index)
    assert isinstance(res_calc, Match)
    assert res_calc.entry[0] == "Calculator"

    # Close matches -> Ambiguous when multiple score >= 80
    index_close = [
        ("Microsoft Word 2016", "Word2016"),
        ("Microsoft Word 2019", "Word2019"),
    ]
    res_close = resolve("microsoft word", index_close)
    assert isinstance(res_close, Ambiguous)
    assert len(res_close.candidates) >= 2

    # Score < 70 -> NotFound with empty list
    res_not_found = resolve("xyzzy", index)
    assert isinstance(res_not_found, NotFound)
    assert res_not_found.nearest == []


def test_is_protected_whole_word():
    # Whole-word match on query
    assert is_protected("cmd") is True
    assert is_protected("powershell") is True
    assert is_protected("command prompt") is True
    assert is_protected("anaconda prompt") is True
    assert is_protected("developer command prompt for vs") is True
    assert is_protected("git bash") is True
    assert is_protected("git cmd") is True
    assert is_protected("anaconda powershell prompt") is True

    # Substrings that are NOT whole words must NOT match
    assert is_protected("cmdr") is False
    assert is_protected("prompts") is False
    assert is_protected("promptly") is False
    assert is_protected("powershells") is False

    # Protection matching on entry name
    assert is_protected("open terminal", entry=("Windows Terminal", "Microsoft.WindowsTerminal_8wekyb3d8bbwe!App")) is True
    assert is_protected("open my editor", entry=("Registry Editor", "regedit.exe")) is True

    # Protection matching on AppID
    assert is_protected("my app", entry=("My App", "C:\\Windows\\System32\\cmd.exe")) is True


def test_resolve_one_app_refusal_and_exact_match_with_and():
    index = [
        ("Google Chrome", "Chrome.AUMID"),
        ("Notepad", "Notepad.AUMID"),
        ("Tom and Jerry", "TomAndJerry.AUMID"),
    ]

    # Non-exact query containing "and" or "then" returns OneAppRefusal
    res_and = resolve("chrome and notepad", index)
    assert isinstance(res_and, OneAppRefusal)
    assert res_and.message == "I open one app at a time. Say: open <app>."

    res_then = resolve("chrome then notepad", index)
    assert isinstance(res_then, OneAppRefusal)
    assert res_then.message == "I open one app at a time. Say: open <app>."

    # Exact match for app name containing "and" still succeeds
    res_exact = resolve("tom and jerry", index)
    assert isinstance(res_exact, Match)
    assert res_exact.entry[0] == "Tom and Jerry"


def test_search_apps_ranking_and_short_query_threshold():
    index = [
        ("Intel Graphics Command Center", "Intel.Graphics"),
        ("IntelliJ IDEA", "JetBrains.IntelliJ"),
        ("Notepad", "Notepad.AUMID"),
        ("Notepad++", "NotepadPlusPlus.AUMID"),
        ("Sticky Notes", "StickyNotes.AUMID"),
        ("Git Release Notes", "Git.Notes"),
        ("Node.js", "NodeJS.AUMID"),
        ("Node.js command prompt", "NodeJS.Prompt"),
        ("Windows PowerShell", "PowerShell.AUMID"),
    ]

    # Query "note": len <= 4
    # IntelliJ IDEA (score ~67.5) and Intel Graphics (~67.5) are < 80.0 and do not contain "note"
    # So they must be excluded.
    results = search_apps("note", index)
    # Tier 2 (word-start): Notepad, Notepad++
    # Tier 1 (substring): Sticky Notes, Git Release Notes
    assert len(results) >= 4
    assert any("Notepad" == r for r in results)
    assert any("Notepad++" == r for r in results)
    assert not any("IntelliJ" in r for r in results)
    assert not any("Intel Graphics" in r for r in results)

    # Protected marker
    res_node = search_apps("node", index)
    assert any("Node.js command prompt (protected)" == r for r in res_node)

