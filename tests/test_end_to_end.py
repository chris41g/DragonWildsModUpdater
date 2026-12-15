"""Full pipeline on a fake game install with stand-in retoc/UAssetGUI:
snapshot (mods working) -> game update -> update -> apply."""
import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from dwmu.game import Workspace, load_game  # noqa: E402
from dwmu.tools import Tools  # noqa: E402
from dwmu.ue4ss import detect  # noqa: E402
from dwmu.updater import Ctx, apply, snapshot, update  # noqa: E402
from fixtures import fprop, iprop, loot_table, normal_export, spell_asset  # noqa: E402
from test_lua import MOD_MAIN, NEW, OLD  # noqa: E402

SPELL = "RSDragonwilds/Content/Gameplay/Spells/BP_Spell"
LOOT = "RSDragonwilds/Content/Gameplay/Loot/DT_Loot"
NEWTHING = "RSDragonwilds/Content/Mods/MyMod/DA_NewThing"


def container(path: Path, pkgs: dict, names: dict | None = None):
    """pkgs: {container path: asset}; names: {container path: package name} for shortened paths."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    for k, v in pkgs.items():
        data[k] = {"asset": v}
        if names and k in names:
            data[k]["name"] = names[k]
    path.write_text(json.dumps({"packages": data}))


def read_container(path: Path) -> dict:
    return {k: v["asset"] for k, v in json.loads(path.read_text())["packages"].items()}


def manifest(root: Path, build: str) -> Path:
    m = root / "appmanifest_1374490.acf"
    m.write_text('"AppState"\n{\n "appid" "1374490"\n "installdir" "RSDragonwilds"\n'
                 f' "buildid" "{build}"\n "LastUpdated" "{int(time.time())}"\n}}\n')
    return m


def install_tools(ws: Workspace):
    for name in ("retoc", "UAssetGUI"):
        d = ws.tools / name
        d.mkdir(parents=True, exist_ok=True)
        shutil.copy2(HERE / "stubs" / name, d / name)
        os.chmod(d / name, os.stat(d / name).st_mode | stat.S_IEXEC)
    shutil.copy2(HERE.parent / "dwmu" / "cityhash.py", ws.tools / "retoc" / "cityhash.py")


def props(asset, i=0):
    return {p["Name"]: p for p in asset["Exports"][i]["Data"]}


def test_pipeline(tmp_path):
    steam = tmp_path / "steamapps"
    root = steam / "common" / "RSDragonwilds"
    proj = root / "RSDragonwilds"
    win = proj / "Binaries" / "Win64"
    paks = proj / "Content" / "Paks"
    ue = win / "ue4ss"
    (ue / "Mods" / "shared" / "UEHelpers").mkdir(parents=True)
    (ue / "Mods" / "shared" / "UEHelpers" / "UEHelpers.lua").write_text("return {}")
    (ue / "UE4SS.dll").write_text("")
    (win / "dwmapi.dll").write_text("")
    (ue / "UE4SS.log").write_text("[x] UE4SS - v4.0.0 - Git SHA #abc1234\n[x] Starting Lua mod 'StaminaMod'\n")
    (ue / "Mods" / "mods.txt").write_text("StaminaMod : 1\nKeybinds : 1\n")
    (ue / "Mods" / "StaminaMod" / "Scripts").mkdir(parents=True)
    (ue / "Mods" / "StaminaMod" / "Scripts" / "main.lua").write_text(MOD_MAIN)
    exe = win / "RSDragonwilds-Win64-Shipping.exe"
    exe.write_text("v1")
    os.utime(exe, (time.time() - 1000, time.time() - 1000))

    # ---- build 100: game + a working mod
    container(paks / "global.utoc", {})
    container(paks / "pakchunk0-Windows.utoc", {SPELL: spell_asset(), LOOT: loot_table({"Wolf": {"Drop": 1, "XP": 10}})})
    mod_spell = spell_asset(cooldown=5.0, icon_first=True)
    mod_loot = loot_table({"Wolf": {"Drop": 3, "XP": 10}})
    new_thing = {"NameMap": ["DA_NewThing", "Power"], "Imports": [], "Exports": [normal_export("DA_NewThing", 0, [iprop("Power", 9)])],
                 "_needs_mapping": "RSDW_100"}       # cooked for build 100: only readable with its mappings
    container(paks / "~mods" / "zMyMod_P.utoc", {SPELL: mod_spell, LOOT: mod_loot, NEWTHING: new_thing})
    (paks / "~mods" / "zMyMod_P.ucas").write_text("")
    (paks / "~mods" / "zMyMod_P.pak").write_text("")
    (ue / "RSDragonwilds-5.6-abc1234.jmap").write_text(json.dumps(OLD))
    (ue / "Mappings.usmap").write_bytes(b"usmap-100")

    ws = Workspace(tmp_path / "ws")
    install_tools(ws)
    g = load_game(root, manifest(steam, "100"))
    assert g.build_id == "100"
    ctx = Ctx(ws, g, Tools(ws.tools), detect(g))
    assert ctx.ue.version == (4, 0, 0) and ctx.ue.layout == "v4"
    snapshot(ctx)
    snap = json.loads((ws.root / "builds" / "100" / "snapshot.json").read_text())
    assert sorted(p for p, _ in snap["mods"]["zMyMod_P"]["packages"]) == sorted([SPELL, LOOT, NEWTHING])
    assert (ws.root / "builds" / "100" / "base_json" / (SPELL + ".json")).exists()

    # ---- game update to build 200 (the mod in ~mods is unchanged and now outdated)
    container(paks / "pakchunk0-Windows.utoc", {
        SPELL: spell_asset(damage=25, extra=[fprop("CastTime", 1.5)]),
        LOOT: loot_table({"Wolf": {"Drop": 1, "XP": 15}, "Bear": {"Drop": 2, "XP": 40}}),
    })
    exe.write_text("v2")
    now = time.time()
    os.utime(exe, (now - 10, now - 10))
    (ue / "RSDragonwilds-5.6-abc1234.jmap").write_text(json.dumps(NEW))
    (ue / "Mappings.usmap").write_bytes(b"usmap-200")
    os.utime(ue / "RSDragonwilds-5.6-abc1234.jmap", (now, now))
    os.utime(ue / "Mappings.usmap", (now, now))

    g2 = load_game(root, manifest(steam, "200"))
    ctx2 = Ctx(ws, g2, Tools(ws.tools), detect(g2))
    out = update(ctx2, emit_runeschema=True)

    md = (out / "report.md").read_text()
    assert "zMyMod_P: rebuilt" in md, md
    built = read_container(out / "paks" / "~mods" / "zMyMod_P.utoc")
    sp = props(built[SPELL])
    assert sp["Cooldown"]["Value"] == 5.0          # mod's change survives
    assert sp["Damage"]["Value"] == 25             # update's change kept
    assert sp["CastTime"]["Value"] == 1.5          # update's new property kept
    assert built[SPELL]["_written_with"] == "RSDW_200"
    rows = {r["Name"]: {f["Name"]: f["Value"] for f in r["Value"]} for r in built[LOOT]["Exports"][0]["Table"]["Data"]}
    assert rows == {"Wolf": {"Drop": 3, "XP": 15}, "Bear": {"Drop": 2, "XP": 40}}
    assert built[NEWTHING]["_written_with"] == "RSDW_200"   # migrated with old -> new mappings
    assert (out / "paks" / "~mods" / "zMyMod_P.ucas").exists() and (out / "paks" / "~mods" / "zMyMod_P.pak").exists()
    # Lua mod: fixed copy with renamed hook
    fixed = (out / "ue4ss_mods" / "StaminaMod" / "Scripts" / "main.lua").read_text()
    assert "GetBaseMaxStamina" in fixed
    # RuneSchema export of the value edits
    rs = out / "runeschema" / "zMyMod"
    raw = json.loads("\n".join((rs / "raw" / "00-from-pak.jsonc").read_text().splitlines()[1:]))
    assert {"$Patch": "DT_Loot:Wolf", "$Target": {"Drop": 3}} in raw
    bps = json.loads("\n".join((rs / "blueprints" / "00-from-pak.jsonc").read_text().splitlines()[1:]))
    assert {"$Patch": "BP_Spell_C", "$Target": {"Cooldown": 5.0}} in bps
    assert (out / "report.html").exists()
    assert not (root / "dwmu_stage").exists()      # staging cleaned up

    # ---- apply
    apply(ctx2, out)
    installed = read_container(paks / "~mods" / "zMyMod_P.utoc")
    assert props(installed[SPELL])["Damage"]["Value"] == 25
    backups = list((ws.root / "backups").rglob("zMyMod_P.utoc"))
    assert backups and props(read_container(backups[0])[SPELL])["Damage"]["Value"] == 20
    assert "GetBaseMaxStamina" in (ue / "Mods" / "StaminaMod" / "Scripts" / "main.lua").read_text()


def test_unchanged_base_is_ok_as_is(tmp_path):
    steam = tmp_path / "steamapps"
    root = steam / "common" / "RSDragonwilds"
    proj = root / "RSDragonwilds"
    win = proj / "Binaries" / "Win64"
    paks = proj / "Content" / "Paks"
    (win / "ue4ss" / "Mods").mkdir(parents=True)
    (win / "ue4ss" / "UE4SS.dll").write_text("")
    (win / "dwmapi.dll").write_text("")
    exe = win / "RSDragonwilds-Win64-Shipping.exe"
    exe.write_text("v1")
    os.utime(exe, (time.time() - 1000, time.time() - 1000))
    container(paks / "global.utoc", {})
    container(paks / "pakchunk0-Windows.utoc", {SPELL: spell_asset(), LOOT: loot_table({"Wolf": {"Drop": 1}})})
    container(paks / "~mods" / "zLoot_P.utoc", {LOOT: loot_table({"Wolf": {"Drop": 4}})})
    (win / "ue4ss" / "Mappings.usmap").write_bytes(b"a")
    ws = Workspace(tmp_path / "ws")
    install_tools(ws)
    ctx = Ctx(ws, load_game(root, manifest(steam, "1")), Tools(ws.tools), detect(load_game(root)))
    snapshot(ctx)
    # update touches only the spell asset
    container(paks / "pakchunk0-Windows.utoc", {SPELL: spell_asset(damage=99), LOOT: loot_table({"Wolf": {"Drop": 1}})})
    os.utime(exe, (time.time() - 10, time.time() - 10))
    (win / "ue4ss" / "Mappings.usmap").write_bytes(b"b")
    g2 = load_game(root, manifest(steam, "2"))
    out = update(Ctx(ws, g2, Tools(ws.tools), detect(g2)))
    assert "zLoot_P: ok-as-is" in (out / "report.md").read_text()
