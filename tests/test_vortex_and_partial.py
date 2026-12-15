import json
import os
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from dwmu.assetjson import AssetDoc, prop_key  # noqa: E402
from dwmu.game import load_game  # noqa: E402
from dwmu.merge import apply_ops, diff_assets, display_value, canon  # noqa: E402
from dwmu.updater import apply, update  # noqa: E402
from dwmu.vortex import detect, display_name  # noqa: E402
from fixtures import fprop, func_export, loot_table, spell_asset, sprop  # noqa: E402
from test_end_to_end import LOOT, SPELL, container, read_container  # noqa: E402
from test_real_world import ctx_for, setup  # noqa: E402

VDIR = "AAC-LootTweak 266 1.0.1 2026-10-19T19-26Z QZJ7IITjM"


def vortex_setup(tmp: Path):
    old, new = setup(tmp)
    container(old / "RSDragonwilds/Content/Paks/~mods" / VDIR / "LootTweak_P.utoc", {LOOT: loot_table({"Wolf": {"Drop": 6, "XP": 10}})})
    # Vortex deployed the old version into the 1.1 game with a hard link from its staging folder
    staging = tmp / "VortexStaging" / "LootTweak-266-1-0-1-1760901234"
    container(staging / "LootTweak_P.utoc", {LOOT: loot_table({"Wolf": {"Drop": 6, "XP": 10}})})
    mods = new / "RSDragonwilds/Content/Paks/~mods"
    (mods / VDIR).mkdir(parents=True)
    os.link(staging / "LootTweak_P.utoc", mods / VDIR / "LootTweak_P.utoc")
    t = os.path.getmtime(new / "RSDragonwilds/Binaries/Win64/RSDragonwilds-Win64-Shipping.exe") - 1000
    os.utime(mods / VDIR / "LootTweak_P.utoc", (t, t))     # deployed before the update: an old copy
    manifest = {"version": 1, "deploymentMethod": "hardlink_activator", "stagingPath": str(tmp / "VortexStaging"),
                "files": [{"relPath": f"{VDIR}/LootTweak_P.utoc", "source": "LootTweak-266-1-0-1-1760901234", "time": 1}]}
    (mods / "vortex.deployment.json").write_text(json.dumps(manifest))
    return old, new, staging


def test_vortex_files_are_left_alone_and_zips_are_made(tmp_path):
    old, new, staging = vortex_setup(tmp_path)
    ctx = ctx_for(tmp_path, new)
    assert detect(ctx.game, ctx.ue).active
    out = update(ctx, old_game=load_game(old))
    md = (out / "report.md").read_text()
    assert "Vortex manages this game" in md and "disable (don't remove yet) the old versions of: LootTweak 266 1.0.1" in md
    z = out / "vortex" / [p.name for p in (out / "vortex").iterdir() if p.name.startswith("LootTweak 266 1.0.1")][0]
    with zipfile.ZipFile(z) as zf:
        assert sorted(zf.namelist()) == ["LootTweak_P.pak", "LootTweak_P.ucas", "LootTweak_P.utoc"]   # flat, as Vortex wants
    deployed = new / "RSDragonwilds/Content/Paks/~mods" / VDIR / "LootTweak_P.utoc"
    before = deployed.read_text()
    apply(ctx, out)                                                  # must not touch Vortex's file
    assert deployed.read_text() == before and (staging / "LootTweak_P.utoc").read_text() == before
    assert (new / "RSDragonwilds/Content/Paks/~mods/vortex.deployment.json").exists()
    apply(ctx, out, force=True)                                      # forced: replaced without writing through the hard link
    assert (staging / "LootTweak_P.utoc").read_text() == before      # Vortex's staging copy is intact
    rows = {r["Name"]: {f["Name"]: f["Value"] for f in r["Value"]}
            for r in read_container(deployed)[LOOT]["Exports"][0]["Table"]["Data"]}
    assert rows["Wolf"] == {"Drop": 6, "XP": 15}


def test_lua_zip_has_wrapper_folder(tmp_path):
    old, new = setup(tmp_path)
    m = old / "RSDragonwilds/Binaries/Win64/ue4ss/Mods/DoorFix/Scripts"
    m.mkdir(parents=True)
    (m / "main.lua").write_text("print('x')")
    out = update(ctx_for(tmp_path, new), old_game=load_game(old))
    z = next((out / "vortex").glob("DoorFix - *.zip"))
    with zipfile.ZipFile(z) as zf:
        assert zf.namelist() == ["DoorFix/Scripts/main.lua"]


def test_partial_build(tmp_path):
    old, new = setup(tmp_path)
    o_bp = spell_asset()
    o_bp["Exports"].append(func_export("Cast", 0, [{"$type": "UAssetAPI.Kismet.Bytecode.Expressions.EX_Return, UAssetAPI"}]))
    for root, bp in ((old, o_bp), (new, o_bp)):
        container(root / "RSDragonwilds/Content/Paks/pakchunk0-Windows.utoc",
                  {SPELL: dict(bp, NameMap=bp["NameMap"] + ([] if root == old else ["CastTime"])) if root == old else
                   spell_asset(damage=25), LOOT: loot_table({"Wolf": {"Drop": 1, "XP": 10 if root == old else 15}})})
    m_bp = spell_asset(cooldown=2.0)
    m_bp["Exports"].append(func_export("Cast", 0, [{"$type": "UAssetAPI.Kismet.Bytecode.Expressions.EX_CallMath, UAssetAPI", "X": 1}]))
    container(old / "RSDragonwilds/Content/Paks/~mods/Mending_P.utoc", {SPELL: m_bp, LOOT: loot_table({"Wolf": {"Drop": 4, "XP": 10}})})
    ctx = ctx_for(tmp_path, new)
    out = update(ctx, old_game=load_game(old))
    assert "Mending_P: needs-author" in (out / "report.md").read_text()
    out = update(ctx, old_game=load_game(old), partial=True)
    md = (out / "report.md").read_text()
    assert "Mending_P: rebuilt-partial" in md and "BP_Spell" in md
    built = read_container(out / "paks/~mods/Mending_P.utoc")
    assert set(built) == {LOOT}                                      # the blocked Blueprint is left to the game


def _struct(stype, fields):
    return sprop("Triggers", stype, fields)


def test_struct_type_change_carries_field_edits():
    o = spell_asset(extra=[_struct("ExpireTriggers", [fprop("Delay", 1.0), fprop("Grace", 0.5)])])
    m = spell_asset(extra=[_struct("ExpireTriggers", [fprop("Delay", 3.0), fprop("Grace", 0.5)])])
    n = spell_asset(extra=[_struct("ExpireTriggersV2", [fprop("Delay", 1.0), fprop("Grace", 0.25), fprop("Mode", 1.0)])])
    od, md_, nd = AssetDoc(o), AssetDoc(m), AssetDoc(n)
    res = diff_assets(od, md_, nd)
    out = apply_ops(nd, md_, res)
    trig = {prop_key(p): p for p in out.exports[0]["Data"]}["Triggers"]
    assert trig["StructType"] == "ExpireTriggersV2"
    assert {f["Name"]: f["Value"] for f in trig["Value"]} == {"Delay": 3.0, "Grace": 0.25, "Mode": 1.0}
    assert res.ops[0].extra["type_changed"] == "ExpireTriggers -> ExpireTriggersV2"


def test_whole_struct_swap_refused_when_type_changed():
    o = spell_asset()
    m = spell_asset(extra=[_struct("ExpireTriggers", [fprop("Delay", 3.0)])])      # mod added a struct
    n = spell_asset(extra=[_struct("ExpireTriggersV2", [fprop("Delay", 1.0)])])    # update added it with a new type
    od, md_, nd = AssetDoc(o), AssetDoc(m), AssetDoc(n)
    res = diff_assets(od, md_, nd)
    apply_ops(nd, md_, res)
    assert res.ops and "StructType" in res.ops[0].skipped


def test_readable_values_and_vortex_names():
    d = AssetDoc(spell_asset(rng=(2.0, 9.0)))
    rng = canon([p for p in d.exports[0]["Data"] if p["Name"] == "Range"][0], d)
    assert display_value(rng) == "{Min: 2.0, Max: 9.0}"
    assert display_name("~mods/AAC-FastFishingRespawns 266 1.0.1 2026-10-19T19-26Z QZJ7IITjM", "x") == "FastFishingRespawns 266 1.0.1"
    assert display_name("~mods", "Foo_P") == "Foo_P"
