"""Cases seen on a real Dragonwilds 1.0 -> 1.1 run."""
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from dwmu.game import Workspace, load_game  # noqa: E402
from dwmu.jmap import JMapIndex  # noqa: E402
from dwmu.lua_analyzer import analyze_mod  # noqa: E402
from dwmu.tools import Tools  # noqa: E402
from dwmu.ue4ss import detect  # noqa: E402
from dwmu.updater import Ctx, apply, update  # noqa: E402
from fixtures import fprop, iprop, loot_table, normal_export, spell_asset  # noqa: E402
from test_end_to_end import LOOT, SPELL, container, install_tools, read_container  # noqa: E402
from test_lua import NEW, OLD  # noqa: E402
from test_two_folders import make_install  # noqa: E402

ICON = "RSDragonwilds/Content/Art/UI/Skills/T_Icon_Splinter"


def texture(tag):
    exp = normal_export("T_Icon_Splinter", 0, [iprop("SizeX", 64)])
    exp["Extras"] = tag                       # pixel data lives in the export's Extras
    return {"NameMap": ["T_Icon_Splinter", "Texture2D"], "Imports": [], "Exports": [exp]}


def setup(tmp: Path):
    old = make_install(tmp / "RSDW_1.0", exe_age=50_000)
    new = make_install(tmp / "RSDW_1.1", exe_age=100)
    for root, spell, loot, icon in (
            (old, spell_asset(), loot_table({"Wolf": {"Drop": 1, "XP": 10}}), texture("old-icon")),
            (new, spell_asset(damage=25, extra=[fprop("CastTime", 1.5)]),
             loot_table({"Wolf": {"Drop": 1, "XP": 15}, "Bear": {"Drop": 2, "XP": 40}}), texture("new-icon"))):
        container(root / "RSDragonwilds/Content/Paks/pakchunk0-Windows.utoc", {SPELL: spell, LOOT: loot, ICON: icon})
        ue = root / "RSDragonwilds/Binaries/Win64/ue4ss"
        (ue / "Mappings.usmap").write_bytes(b"usmap-" + root.name.encode())
        (ue / "x.jmap").write_text(json.dumps(OLD if root == old else NEW))
    (new / "RSDragonwilds/Binaries/Win64/ue4ss/UE4SS.log").write_text("UE4SS - v4.0.0 - Git SHA #30afe5ff\n")
    return old, new


def ctx_for(tmp, new):
    ws = Workspace(tmp / "ws")
    install_tools(ws)
    g = load_game(new)
    return Ctx(ws, g, Tools(ws.tools), detect(g))


def test_shortened_paths_are_matched_by_package_id(tmp_path):
    old, new = setup(tmp_path)
    opaks = old / "RSDragonwilds/Content/Paks/~mods"
    # packed the way several real mods were: "Content/..." and "Art/..." with no project folder
    container(opaks / "Runecrafting/BetterLoot_P.utoc",
              {"Content/Gameplay/Loot/DT_Loot": loot_table({"Wolf": {"Drop": 5, "XP": 10}}),
               "Art/UI/Skills/T_Icon_Splinter": texture("mod-icon"),
               "Mods/BetterLoot/DA_Extra": {"NameMap": ["DA_Extra"], "Imports": [], "Exports": [normal_export("DA_Extra", 0, [])]}},
              names={"Content/Gameplay/Loot/DT_Loot": "/Game/Gameplay/Loot/DT_Loot",
                     "Art/UI/Skills/T_Icon_Splinter": "/Game/Art/UI/Skills/T_Icon_Splinter",
                     "Mods/BetterLoot/DA_Extra": "/Game/Mods/BetterLoot/DA_Extra"})
    ctx = ctx_for(tmp_path, new)
    out = update(ctx, old_game=load_game(old))
    md = (out / "report.md").read_text()
    assert "BetterLoot_P: rebuilt" in md, md
    assert "three-way" in md                                   # DT_Loot recognised as a game asset and merged
    built = read_container(out / "paks/~mods/Runecrafting/BetterLoot_P.utoc")
    # every package now sits under its real path, so retoc names it correctly
    assert set(built) == {LOOT, ICON, "RSDragonwilds/Content/Mods/BetterLoot/DA_Extra"}
    rows = {r["Name"]: {f["Name"]: f["Value"] for f in r["Value"]} for r in built[LOOT]["Exports"][0]["Table"]["Data"]}
    assert rows == {"Wolf": {"Drop": 5, "XP": 15}, "Bear": {"Drop": 2, "XP": 40}}
    assert built[ICON]["Exports"][0]["Extras"] == "mod-icon"   # the mod's icon, not the game's
    assert "replaces binary content" in md


def test_unresolvable_package_blocks_the_mod(tmp_path):
    old, new = setup(tmp_path)
    container(old / "RSDragonwilds/Content/Paks/~mods/Weird_P.utoc",
              {"Odd/Thing": {"NameMap": [], "Imports": [], "Exports": []}}, names={"Odd/Thing": "/SomePlugin/Elsewhere/Thing"})
    out = update(ctx_for(tmp_path, new), old_game=load_game(old))
    md = (out / "report.md").read_text()
    assert "Weird_P: needs-author" in md and "real path" in md
    assert not (out / "paks/~mods/Weird_P.utoc").exists()


def test_two_mods_on_one_asset_and_write_error_details(tmp_path):
    old, new = setup(tmp_path)
    opaks = old / "RSDragonwilds/Content/Paks/~mods"
    container(opaks / "A_Loot_P.utoc", {LOOT: loot_table({"Wolf": {"Drop": 7, "XP": 10}})})
    bad = spell_asset(cooldown=1.0, extra=[iprop("OldField", 1)])   # a property 1.1 no longer has
    container(opaks / "B_Spell_P.utoc", {SPELL: bad, LOOT: loot_table({"Wolf": {"Drop": 9, "XP": 10}})})
    out = update(ctx_for(tmp_path, new), old_game=load_game(old))
    md = (out / "report.md").read_text()
    assert "A_Loot_P and B_Spell_P all replace RSDragonwilds/Content/Gameplay/Loot/DT_Loot" in md
    assert "B_Spell_P: needs-author" in md
    assert 'No valid property \\"OldField\\"' in md or 'No valid property "OldField"' in md
    assert "A_Loot_P: rebuilt" in md                            # one bad asset doesn't sink other mods


def test_mods_already_in_new_folder_are_not_replaced(tmp_path):
    old, new = setup(tmp_path)
    oue = old / "RSDragonwilds/Binaries/Win64/ue4ss/Mods"
    nue = new / "RSDragonwilds/Binaries/Win64/ue4ss/Mods"
    for root, ver in ((oue, "old"), (nue, "new")):
        (root / "ReticleCustomize/Scripts").mkdir(parents=True)
        (root / "ReticleCustomize/Scripts/main.lua").write_text(f"-- {ver}\nprint('x')\n")
    (nue / "PrayerHUD/Scripts").mkdir(parents=True)
    (nue / "PrayerHUD/Scripts/main.lua").write_text("print('hud')")
    (oue / "RelicCore/Scripts").mkdir(parents=True)
    (oue / "RelicCore/Scripts/main.lua").write_text("print('rc')")
    (oue / "RelicCore/dlls").mkdir()
    (oue / "RelicCore/dlls/main.dll").write_bytes(b"MZ")
    # a pak mod re-downloaded for 1.1 is already in the new folder (newer than the 1.1 exe)
    container(old / "RSDragonwilds/Content/Paks/~mods/Fish/RelaxingFishing_P.utoc", {LOOT: loot_table({"Wolf": {"Drop": 2, "XP": 10}})})
    container(new / "RSDragonwilds/Content/Paks/~mods/AAA-RelaxingFishing 2.0/RelaxingFishing_P.utoc", {LOOT: loot_table({"Wolf": {"Drop": 3, "XP": 15}})})
    ctx = ctx_for(tmp_path, new)
    out = update(ctx, old_game=load_game(old))
    md = (out / "report.md").read_text()
    assert not (out / "ue4ss_mods/ReticleCustomize").exists()      # new folder's copy is kept
    assert "already installed in the new game folder" in md
    assert "PrayerHUD" in md                                       # new-only mods are checked too
    assert "RelicCore: has a C++ part" in md and not (out / "ue4ss_mods/RelicCore").exists()
    assert "RelaxingFishing_P: a copy installed after the update is already in the new game folder" in md
    assert not (out / "paks/~mods/Fish/RelaxingFishing_P.utoc").exists()


def test_apply_moves_stale_duplicate_out(tmp_path):
    old, new = setup(tmp_path)
    container(old / "RSDragonwilds/Content/Paks/~mods/Loot/LootMod_P.utoc", {LOOT: loot_table({"Wolf": {"Drop": 4, "XP": 10}})})
    stale = new / "RSDragonwilds/Content/Paks/~mods/AAA-LootMod 1.0/LootMod_P.utoc"
    container(stale, {LOOT: loot_table({"Wolf": {"Drop": 4, "XP": 10}})})
    t = time.time() - 40_000
    os.utime(stale, (t, t))                                        # older than the 1.1 exe: a stale 1.0 copy
    ctx = ctx_for(tmp_path, new)
    out = update(ctx, old_game=load_game(old))
    apply(ctx, out)
    assert (new / "RSDragonwilds/Content/Paks/~mods/Loot/LootMod_P.utoc").exists()
    assert not stale.exists()
    assert list((ctx.ws.root / "backups").rglob("LootMod_P.utoc"))


def test_lua_false_positives_are_gone(tmp_path):
    mod = tmp_path / "M"
    (mod / "Scripts").mkdir(parents=True)
    (mod / "Scripts/main.lua").write_text('\n'.join([
        'local K = StaticFindObject("/Script/Engine.Default__Actor")',          # CDO of an existing class
        'local p = "/Script/UMG." .. name',                                      # prefix completed at runtime
        'local t = string.format("/Game/Art/T_Rune_%s.T_Rune_%s", a, a)',         # template
        'local i = "/Game/Items/ITEM_Bread.ITEM_Bread"',                          # asset that exists
        'local w = "/Game/UI/WBP_Slider.WBP_Slider_C:WidgetTree.InputSlider"',    # sub-object of an existing asset
        'local f = "/Fishing/Curves/Curve_Trout.Curve_Trout"',                    # plugin content that exists
        'local gone = "/Game/Items/ITEM_Old.ITEM_Old"',                           # removed asset
        'local moved = "/Game/Spells/USD_Whetstone"',                             # moved asset
        'local x = StaticFindObject("/Script/Engine.Default__NoSuchLibrary")',   # CDO of a missing class
    ]))
    pk = {"/game/items/item_bread", "/game/ui/wbp_slider", "/fishing/curves/curve_trout", "/game/consumables/usd_whetstone"}
    r = analyze_mod(mod, JMapIndex.from_raw(NEW), None, None, pk)
    msgs = [f"{f.severity}: {f.message}" for f in r.findings]
    assert len(msgs) == 3, msgs
    assert any(m.startswith("warning: /Game/Items/ITEM_Old is not in the current game files") for m in msgs)
    assert any("USD_Whetstone" in m and "now lives at /game/consumables/usd_whetstone" in m for m in msgs)
    assert any(m.startswith("error: class /Script/Engine.NoSuchLibrary") for m in msgs)
