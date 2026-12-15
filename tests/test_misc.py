import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dwmu.game import parse_vdf  # noqa: E402
from dwmu.lua_analyzer import _callback_spans, tokenize  # noqa: E402
from dwmu.ue4ss import VERSION_RE, read_mods_txt, set_mod_enabled, triage_log  # noqa: E402


def test_vdf():
    d = parse_vdf('"libraryfolders"\n{\n "0"\n {\n  "path" "C:\\\\Program Files (x86)\\\\Steam"\n  "apps" { "1374490" "123" }\n }\n "1" { "path" "D:\\\\SteamLibrary" }\n}')
    assert d["libraryfolders"]["0"]["path"] == "C:\\Program Files (x86)\\Steam"
    assert d["libraryfolders"]["1"]["path"] == "D:\\SteamLibrary"
    assert d["libraryfolders"]["0"]["apps"]["1374490"] == "123"


def test_version_line():
    m = VERSION_RE.search("[12:00:00] UE4SS - v4.0.0 - Git SHA #69732ea")
    assert m and m.group(1) == "4" and m.group(5) == "69732ea"
    m = VERSION_RE.search("UE4SS - v3.0.1-394-gf6d5f942 - Git SHA #f6d5f942")
    assert m and m.group(4) == "-394-gf6d5f942"


def test_mods_txt_roundtrip(tmp_path):
    (tmp_path / "mods.txt").write_text("CheatManagerEnablerMod : 0\nFoo : 1\n; comment\nKeybinds : 1\n")
    set_mod_enabled(tmp_path, "DWMU_Dumper", True)
    set_mod_enabled(tmp_path, "Foo", False)
    txt = (tmp_path / "mods.txt").read_text().splitlines()
    assert txt.index("DWMU_Dumper : 1") < txt.index("Keybinds : 1")
    assert read_mods_txt(tmp_path) == {"CheatManagerEnablerMod": False, "Foo": False, "DWMU_Dumper": True, "Keybinds": True}


def test_log_triage(tmp_path):
    log = tmp_path / "UE4SS.log"
    log.write_text(
        "[12:00:01] Starting Lua mod 'QuickDepositToChests'\n"
        "[12:00:01] [Lua] Error: ...\\Mods\\QuickDepositToChests\\Scripts\\main.lua:3: module 'UEHelpers' not found\n"
        "[12:00:02] [AgilityAddsStamina] Failed to find function GetMaxStamina\n"
        "[12:00:03] Error: something general\n")
    t = triage_log(log)
    assert t.started == ["QuickDepositToChests"]
    assert "QuickDepositToChests" in t.errors and "AgilityAddsStamina" in t.errors
    assert t.general


def test_callback_spans_handle_nested_blocks():
    src = 'NotifyOnNewObject("/Script/X.Y", function(o) if o then for i=1,2 do print(i) end end local f = function() end o:GetFullName() end)\nprint("after")'
    toks = tokenize(src)
    (s, e), = _callback_spans(toks, "NotifyOnNewObject")
    body = [t.text for t in toks[s:e]]
    assert "GetFullName" in body and "after" not in body


def test_cli_help_and_lua(tmp_path):
    mod = tmp_path / "M" / "Scripts"
    mod.mkdir(parents=True)
    (mod / "main.lua").write_text('NotifyOnNewObject("/Script/A.B", function(o) print(o:GetFullName()) end)')
    r = subprocess.run([sys.executable, "-m", "dwmu", "--help"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0 and "fetch-old" in r.stdout
    r = subprocess.run([sys.executable, "-m", "dwmu", "--workspace", str(tmp_path / "ws"), "--game-dir", str(tmp_path / "nogame"),
                        "lua", str(tmp_path / "M")], cwd=ROOT, capture_output=True, text=True)
    assert "GetFullName() inside a NotifyOnNewObject" in r.stdout, r.stdout + r.stderr


def test_console_switch_keeps_other_settings_and_hard_links(tmp_path):
    import os
    from dwmu.game import load_game
    from dwmu.ue4ss import console_state, detect, set_console
    from test_two_folders import make_install
    g = load_game(make_install(tmp_path / "game", exe_age=100))
    ue = detect(g)
    ini = ue.base / "UE4SS-settings.ini"
    staged = tmp_path / "staging_copy.ini"
    staged.write_bytes(b"[General]\r\nEnableHotReloadSystem = 1\r\n\r\n[Debug]\r\n; comment\r\nConsoleEnabled = 0\r\n"
                       b"GuiConsoleEnabled = 0\r\nGraphicsAPI = opengl\r\n\r\n[Threads]\r\nSigScannerNumThreads = 8\r\n")
    os.link(staged, ini)                                     # as Vortex deploys it
    set_console(ue, True)
    txt = ini.read_bytes().decode()
    assert "ConsoleEnabled = 1\r\n" in txt and "GuiConsoleEnabled = 1\r\n" in txt and "GuiConsoleVisible = 1\r\n" in txt
    assert txt.index("GuiConsoleVisible") < txt.index("[Threads]") and "EnableHotReloadSystem = 1" in txt
    assert os.stat(ini).st_ino == os.stat(staged).st_ino and staged.read_bytes() == ini.read_bytes()
    assert console_state(ue)["GraphicsAPI"] == "opengl"
    set_console(ue, False, dx11=True)
    st = console_state(ue)
    assert st == {"ConsoleEnabled": "0", "GuiConsoleEnabled": "0", "GuiConsoleVisible": "0", "GraphicsAPI": "dx11"}


def test_lookup_finds_functions(tmp_path):
    import json
    from dwmu.jmap import lookup
    j = tmp_path / "x.jmap"
    j.write_text(json.dumps({"objects": {
        "/Game/W/BP_WaterVolume_Base.BP_WaterVolume_Base_C": {"type": "BlueprintGeneratedClass"},
        "/Game/W/BP_WaterVolume_Base.BP_WaterVolume_Base_C:TryAddItemDataToPlayerInventory":
            {"type": "Function", "properties": [{"name": "Quantity", "type": "Int"}]},
        "/Game/W/BP_Other.BP_Other_C:TryAddItemDataToPlayerInventoryHelper": {"type": "Function"}}}))
    hits = lookup(j, "tryadditemdatatoplayerinventory")
    assert hits[0][0].endswith(":TryAddItemDataToPlayerInventory") and len(hits) == 2
