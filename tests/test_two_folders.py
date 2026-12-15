"""Manual 1.0 / 1.1 game folders (no Steam, no snapshot): --old-game-dir flow."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

from dwmu.game import Workspace, load_game  # noqa: E402
from dwmu.tools import ToolError, Tools  # noqa: E402
from dwmu.ue4ss import detect, read_mods_txt  # noqa: E402
from dwmu.updater import Ctx, apply, update  # noqa: E402
from fixtures import fprop, iprop, loot_table, normal_export, spell_asset  # noqa: E402
from test_end_to_end import LOOT, NEWTHING, SPELL, container, install_tools, props, read_container  # noqa: E402
from test_lua import MOD_MAIN, NEW, OLD  # noqa: E402


def make_install(base: Path, exe_age: float, with_ue4ss: bool = True) -> Path:
    root = base
    win = root / "RSDragonwilds" / "Binaries" / "Win64"
    win.mkdir(parents=True)
    exe = win / "RSDragonwilds-Win64-Shipping.exe"
    exe.write_text(str(exe_age))
    t = time.time() - exe_age
    os.utime(exe, (t, t))
    (root / "RSDragonwilds" / "Content" / "Paks").mkdir(parents=True)
    container(root / "RSDragonwilds" / "Content" / "Paks" / "global.utoc", {})
    if with_ue4ss:
        ue = win / "ue4ss"
        (ue / "Mods" / "shared" / "UEHelpers").mkdir(parents=True)
        (ue / "Mods" / "shared" / "UEHelpers" / "UEHelpers.lua").write_text("return {}")
        (ue / "UE4SS.dll").write_text("")
        (win / "dwmapi.dll").write_text("")
        (ue / "Mods" / "mods.txt").write_text("Keybinds : 1\n")
    return root


def build_folders(tmp: Path, old_dumps: bool = True):
    # 1.0 copy: game, working mods, UE4SS 3 with an old Mappings.usmap + jmap lying around
    old = make_install(tmp / "RSDW_1.0", exe_age=50_000)
    opaks = old / "RSDragonwilds" / "Content" / "Paks"
    container(opaks / "pakchunk0-Windows.utoc", {SPELL: spell_asset(), LOOT: loot_table({"Wolf": {"Drop": 1, "XP": 10}})})
    new_thing = {"NameMap": ["DA_NewThing", "Power"], "Imports": [], "Exports": [normal_export("DA_NewThing", 0, [iprop("Power", 9)])],
                 "_needs_mapping": None}
    container(opaks / "~mods" / "Spells" / "zMyMod_P.utoc",
              {SPELL: spell_asset(cooldown=5.0, icon_first=True), LOOT: loot_table({"Wolf": {"Drop": 3, "XP": 10}}), NEWTHING: new_thing})
    (opaks / "~mods" / "Spells" / "zMyMod_P.ucas").write_text("")
    oue = old / "RSDragonwilds" / "Binaries" / "Win64" / "ue4ss"
    (oue / "UE4SS.log").write_text("UE4SS - v3.0.1 - Git SHA #f6d5f942\n")
    (oue / "Mods" / "StaminaMod" / "Scripts").mkdir(parents=True)
    (oue / "Mods" / "StaminaMod" / "Scripts" / "main.lua").write_text(MOD_MAIN)
    (oue / "Mods" / "CleanMod" / "Scripts").mkdir(parents=True)
    (oue / "Mods" / "CleanMod" / "Scripts" / "main.lua").write_text('RegisterHook("/Script/Engine.Actor:K2_DestroyActor", function() end)')
    (oue / "Mods" / "BrokenMod" / "Scripts").mkdir(parents=True)
    (oue / "Mods" / "BrokenMod" / "Scripts" / "main.lua").write_text('RegisterHook("/Script/Dominion.Gone:Away", function() end)')
    (oue / "Mods" / "RuneSchema" / "mods" / "MyItems").mkdir(parents=True)
    (oue / "Mods" / "RuneSchema" / "Scripts").mkdir(parents=True)
    (oue / "Mods" / "RuneSchema" / "Scripts" / "main.lua").write_text("")
    (oue / "Mods" / "ConsoleEnablerMod" / "Scripts").mkdir(parents=True)
    (oue / "Mods" / "ConsoleEnablerMod" / "Scripts" / "main.lua").write_text("")
    if old_dumps:
        # copied folder: the dump files are OLDER than the exe; old folders accept that
        (oue / "Mappings.usmap").write_bytes(b"usmap-1.0")
        (oue / "RSDragonwilds-5.6-f6d5f942.jmap").write_text(json.dumps(OLD))
        t = time.time() - 60_000
        os.utime(oue / "Mappings.usmap", (t, t))
        os.utime(oue / "RSDragonwilds-5.6-f6d5f942.jmap", (t, t))

    # 1.1: updated game, UE4SS 4 + fresh dumps, no mods yet
    new = make_install(tmp / "RSDW_1.1", exe_age=100)
    npaks = new / "RSDragonwilds" / "Content" / "Paks"
    container(npaks / "pakchunk0-Windows.utoc", {SPELL: spell_asset(damage=25, extra=[fprop("CastTime", 1.5)]),
                                                 LOOT: loot_table({"Wolf": {"Drop": 1, "XP": 15}, "Bear": {"Drop": 2, "XP": 40}})})
    nue = new / "RSDragonwilds" / "Binaries" / "Win64" / "ue4ss"
    (nue / "UE4SS.log").write_text("UE4SS - v4.0.0 - Git SHA #69732ea\n")
    (nue / "Mappings.usmap").write_bytes(b"usmap-1.1")
    (nue / "RSDragonwilds-5.6-69732ea.jmap").write_text(json.dumps(NEW))
    return old, new


def test_old_folder_flow(tmp_path):
    old, new = build_folders(tmp_path)
    ws = Workspace(tmp_path / "ws")
    install_tools(ws)
    g_new, g_old = load_game(new), load_game(old)
    assert g_new.build_id != g_old.build_id
    ctx = Ctx(ws, g_new, Tools(ws.tools), detect(g_new))
    out = update(ctx, old_game=g_old, emit_runeschema=True)
    md = (out / "report.md").read_text()
    assert "zMyMod_P: rebuilt" in md, md
    assert "three-way" in md
    built = read_container(out / "paks" / "~mods" / "Spells" / "zMyMod_P.utoc")   # keeps its subfolder
    sp = props(built[SPELL])
    assert (sp["Cooldown"]["Value"], sp["Damage"]["Value"], sp["CastTime"]["Value"]) == (5.0, 25, 1.5)
    rows = {r["Name"]: {f["Name"]: f["Value"] for f in r["Value"]} for r in built[LOOT]["Exports"][0]["Table"]["Data"]}
    assert rows == {"Wolf": {"Drop": 3, "XP": 15}, "Bear": {"Drop": 2, "XP": 40}}
    # Lua: fixed copy, clean copy, broken one left out, frameworks/bundled skipped
    assert "GetBaseMaxStamina" in (out / "ue4ss_mods" / "StaminaMod" / "Scripts" / "main.lua").read_text()
    assert (out / "ue4ss_mods" / "CleanMod" / "Scripts" / "main.lua").exists()
    assert not (out / "ue4ss_mods" / "BrokenMod").exists()
    assert not (out / "ue4ss_mods" / "RuneSchema").exists() and not (out / "ue4ss_mods" / "ConsoleEnablerMod").exists()
    assert "BrokenMod: 1 problem(s) without an automatic fix" in md
    assert "RuneSchema content mods" in md and "MyItems" in md
    assert "Old game folder" in md
    # nothing was written into the old folder
    assert not (old / "dwmu_stage").exists()

    apply(ctx, out)
    npaks = new / "RSDragonwilds" / "Content" / "Paks"
    assert props(read_container(npaks / "~mods" / "Spells" / "zMyMod_P.utoc")[SPELL])["Damage"]["Value"] == 25
    mods_txt = read_mods_txt(new / "RSDragonwilds" / "Binaries" / "Win64" / "ue4ss" / "Mods")
    assert mods_txt.get("StaminaMod") and mods_txt.get("CleanMod")


def test_same_build_is_rejected(tmp_path):
    old, new = build_folders(tmp_path)
    ws = Workspace(tmp_path / "ws")
    install_tools(ws)
    g = load_game(new)
    with pytest.raises(ToolError, match="same build"):
        update(Ctx(ws, g, Tools(ws.tools), detect(g)), old_game=load_game(new))


def test_missing_old_mappings_uses_marauder(tmp_path, monkeypatch):
    import dwmu.updater as U
    old, new = build_folders(tmp_path, old_dumps=False)
    ws = Workspace(tmp_path / "ws")
    install_tools(ws)
    g_new = load_game(new)
    ctx = Ctx(ws, g_new, Tools(ws.tools), detect(g_new))
    monkeypatch.setattr(U, "marauder_cmd", lambda: None)
    with pytest.raises(ToolError, match="No mappings for the old build"):
        update(ctx, old_game=load_game(old))
    # now give dwmu a marauder (stand-in that writes a .usmap where -o says)
    m = tmp_path / "marauder.py"
    m.write_text("import sys, pathlib\na = sys.argv[1:]\nassert a[0] == 'generate'\n"
                 "pathlib.Path(a[a.index('-o') + 1]).write_bytes(b'usmap-from-marauder')\n")
    monkeypatch.setattr(U, "marauder_cmd", lambda: [sys.executable, str(m)])
    out = update(ctx, old_game=load_game(old))
    assert "zMyMod_P: rebuilt" in (out / "report.md").read_text()
    assert (ws.root / "builds" / load_game(old).build_id / "mappings.usmap").read_bytes() == b"usmap-from-marauder"


def test_paths_command_saves_and_is_used(tmp_path):
    old, new = build_folders(tmp_path)
    ws = tmp_path / "ws"
    r = subprocess.run([sys.executable, "-m", "dwmu", "paths", "--workspace", str(ws), "--game-dir", str(new),
                        "--old-game-dir", str(old / "RSDragonwilds")], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    cfg = json.loads((ws / "config.json").read_text())
    assert cfg["game_dir"] == str(new) and cfg["old_game_dir"] == str(old / "RSDragonwilds")
    assert "old game (1.0)" in r.stdout and "1 pak mods" in r.stdout
    # options also work before the command name; doctor picks up the saved old folder
    r = subprocess.run([sys.executable, "-m", "dwmu", "--workspace", str(ws), "doctor"], cwd=ROOT, capture_output=True, text=True)
    assert "old game folder:" in r.stdout and "pak mods in old folder: 1" in r.stdout, r.stdout
    r = subprocess.run([sys.executable, "-m", "dwmu", "paths", "--workspace", str(ws), "--old-game-dir", str(tmp_path / "nope")],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 2 and "old-game-dir" in r.stdout


def test_old_usmap_copied_from_new_build_is_rejected(tmp_path):
    old, new = build_folders(tmp_path)
    oue = old / "RSDragonwilds" / "Binaries" / "Win64" / "ue4ss"
    (oue / "Mappings.usmap").write_bytes(b"usmap-1.1")          # same bytes as the 1.1 dump
    ws = Workspace(tmp_path / "ws")
    install_tools(ws)
    g = load_game(new)
    with pytest.raises(ToolError, match="byte-identical"):
        update(Ctx(ws, g, Tools(ws.tools), detect(g)), old_game=load_game(old))
    r = subprocess.run([sys.executable, "-m", "dwmu", "--workspace", str(ws.root), "--game-dir", str(new),
                        "--old-game-dir", str(old), "doctor"], cwd=ROOT, capture_output=True, text=True)
    assert "byte-identical to the NEW build" in r.stdout, r.stdout
