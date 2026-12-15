"""Patching mods inside Vortex's staging folder."""
import json
import os
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from dwmu.game import load_game  # noqa: E402
from dwmu.tools import ToolError  # noqa: E402
from dwmu.updater import apply, restore, update  # noqa: E402
from dwmu.vortex import scan_staging  # noqa: E402
from fixtures import loot_table  # noqa: E402
from test_end_to_end import LOOT, container, read_container  # noqa: E402
from test_real_world import ctx_for, setup  # noqa: E402

LT = "LootTweak-266-1-0-1-1700000000"
DF = "DoorFix-300-1-0-1700000001"
HOOK = 'RegisterHook("/Script/Dominion.DomPlayerCharacter:GetMaxStamina", function(self) end)\n'


def staging_setup(tmp: Path):
    old, new = setup(tmp)
    staging = tmp / "Vortex" / "runescapedragonwilds" / "mods"
    container(staging / LT / "AAC-LootTweak" / "LootTweak_P.utoc", {LOOT: loot_table({"Wolf": {"Drop": 6, "XP": 10}})})
    scripts = staging / DF / "DoorFix" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "main.lua").write_text(HOOK)
    (staging / "UE4SS-1-4-0-1700000002" / "ue4ss").mkdir(parents=True)
    (staging / "UE4SS-1-4-0-1700000002" / "ue4ss" / "UE4SS.dll").write_bytes(b"dll")
    container(staging / "LootTweak 266 1.0.1 - dwmu 2026-12-12" / "LootTweak_P.utoc", {LOOT: loot_table({"Wolf": {"Drop": 6, "XP": 15}})})
    fresh = f"Fresh-500-2-0-{int(time.time()) + 86400}"
    container(staging / fresh / "Fresh_P.utoc", {LOOT: loot_table({"Wolf": {"Drop": 9, "XP": 15}})})
    (staging / "__vortex_staging_folder").write_text("")
    # LootTweak is enabled: Vortex hard-linked its file into the game
    mods = new / "RSDragonwilds/Content/Paks/~mods"
    (mods / "AAC-LootTweak").mkdir(parents=True)
    os.link(staging / LT / "AAC-LootTweak/LootTweak_P.utoc", mods / "AAC-LootTweak/LootTweak_P.utoc")
    (mods / "vortex.deployment.json").write_text(json.dumps({
        "version": 1, "deploymentMethod": "hardlink_activator", "stagingPath": str(staging),
        "files": [{"relPath": "AAC-LootTweak/LootTweak_P.utoc", "source": LT, "time": 1}]}))
    return old, new, staging, fresh


def rows(utoc: Path) -> dict:
    return {r["Name"]: {f["Name"]: f["Value"] for f in r["Value"]}
            for r in read_container(utoc)[LOOT]["Exports"][0]["Table"]["Data"]}


def test_scan_staging(tmp_path):
    _old, _new, staging, fresh = staging_setup(tmp_path)
    by = {m.name: m for m in scan_staging(staging)}
    assert set(by) == {LT, DF, "UE4SS-1-4-0-1700000002", "LootTweak 266 1.0.1 - dwmu 2026-12-12", fresh}
    assert by[LT].paks[0].staged_rel == "AAC-LootTweak" and by[LT].paks[0].key == f"{LT}/AAC-LootTweak/LootTweak_P"
    assert by[DF].lua == [staging / DF / "DoorFix"]
    assert "UE4SS itself" in by["UE4SS-1-4-0-1700000002"].skip
    assert "made by dwmu" in by["LootTweak 266 1.0.1 - dwmu 2026-12-12"].skip
    assert by[LT].uploaded == 1700000000


def test_patch_apply_rerun_restore(tmp_path):
    old, new, staging, fresh = staging_setup(tmp_path)
    ctx = ctx_for(tmp_path, new)
    out = update(ctx, old_game=load_game(old), vortex_staging=staging)
    md = (out / "report.md").read_text()
    assert f"Vortex staging folder {staging}" in md
    assert "**UE4SS-1-4-0-1700000002**: skipped: UE4SS itself" in md
    assert "dwmu 2026-12-12**: skipped: made by dwmu" in md
    assert f"**{fresh}**: skipped: uploaded to Nexus on" in md
    assert f"**{LT}**: patched: 3 file(s) ready to write (enabled in Vortex" in md
    assert f"**{DF}**: patched: 1 file(s) ready to write" in md
    assert f"{LT} / LootTweak_P: rebuilt" in md
    assert "Mods that are already enabled get patched too" in md
    assert not (out / "vortex").exists()                       # no zips needed: Vortex already has the mods

    staged = staging / LT / "AAC-LootTweak" / "LootTweak_P.utoc"
    deployed = new / "RSDragonwilds/Content/Paks/~mods/AAC-LootTweak/LootTweak_P.utoc"
    original = staged.read_text()
    apply(ctx, out)
    # written in place: the game copy Vortex linked is the same file and changed with it
    assert os.stat(staged).st_ino == os.stat(deployed).st_ino
    assert deployed.read_text() == staged.read_text() != original
    assert rows(staged)["Wolf"] == {"Drop": 6, "XP": 15}
    assert (staging / LT / "AAC-LootTweak" / "LootTweak_P.pak").exists()       # new file from the rebuild
    assert "GetBaseMaxStamina" in (staging / DF / "DoorFix/Scripts/main.lua").read_text()
    state = json.loads((ctx.ws.root / "vortex_patched.json").read_text())
    assert set(state) == {LT, DF} and state[LT]["build"] == ctx.game.build_id

    md2 = (update(ctx, old_game=load_game(old), vortex_staging=staging) / "report.md").read_text()
    assert f"**{LT}**: already patched by dwmu for this game version" in md2
    assert f"**{DF}**: already patched by dwmu" in md2

    restore(ctx)
    assert staged.read_text() == original and os.stat(staged).st_ino == os.stat(deployed).st_ino
    assert not (staging / LT / "AAC-LootTweak" / "LootTweak_P.pak").exists()
    assert (staging / DF / "DoorFix/Scripts/main.lua").read_text() == HOOK
    assert json.loads((ctx.ws.root / "vortex_patched.json").read_text()) == {}


def test_only_and_missing_staging(tmp_path):
    old, new, staging, fresh = staging_setup(tmp_path)
    ctx = ctx_for(tmp_path, new)
    md = (update(ctx, old_game=load_game(old), vortex_staging=staging, only=["fresh"]) / "report.md").read_text()
    assert f"{fresh} / Fresh_P" in md and LT not in md         # --only matches part of the Vortex name and overrides the date check
    with pytest.raises(ToolError, match="staging folder was not found"):
        update(ctx, old_game=load_game(old), mods_from="vortex")


# ---------------------------------------------------------------- 0.5.1 fixes
from dwmu import vortex as VX  # noqa: E402
from dwmu.jmap import JMapIndex  # noqa: E402
from dwmu.lua_analyzer import analyze_mod  # noqa: E402
from test_lua import NEW  # noqa: E402

RS = "RuneSchema 570 1.0.1 2026-12-09T22-36Z ijAkHHp2J"
UE3 = "UE4SS Steam (latest) 4 3.0.1-gf6d5f942 2026-09-16T16-30Z xEKUeeFss"
UE4 = "UE4SS V4.0.0 STEAM 935 1 2026-11-23T02-55Z 60StiiJeB"


def test_folder_times():
    import calendar
    assert VX.folder_time(RS) == calendar.timegm((2026, 12, 9, 22, 36, 0))
    assert VX.folder_time("Better Collect Water-256-1-1779595988") == 1779595988.0
    assert VX.folder_time("vortex_collection_FEOFG45Xp") is None


def test_two_ue4ss_copies_in_vortex(tmp_path):
    st = tmp_path / "mods"
    for name, files in ((UE3, ["dwmapi.dll", "UE4SS.dll", "Mods/mods.txt"]),
                        (UE4, ["dwmapi.dll", "ue4ss/UE4SS.dll", "ue4ss/Mods/mods.txt"])):
        for f in files:
            (st / name / f).parent.mkdir(parents=True, exist_ok=True)
            (st / name / f).write_text("x")
    mods = VX.scan_staging(st)
    by = {m.name: m for m in mods}
    assert (by[UE3].ue4ss, by[UE3].ue4ss_version) == ("v3", "3.0.1")
    assert (by[UE4].ue4ss, by[UE4].ue4ss_version) == ("v4", "4.0.0")
    [(lvl, msg)] = VX.ue4ss_check(mods, deployed={UE3})
    assert lvl == "fail" and f"old UE4SS '{UE3}' (UE4SS 3.0.1) is enabled" in msg and f"keep only '{UE4}' enabled" in msg
    [(lvl, msg)] = VX.ue4ss_check(mods, deployed={UE4})          # what Chris has now: fine
    assert lvl == "ok" and "disabled, which is right" in msg
    [(lvl, msg)] = VX.ue4ss_check(mods, deployed=set())          # everything purged: can't tell, so a reminder
    assert lvl == "warn" and f"enable only '{UE4}'" in msg
    assert VX.ue4ss_check([by[UE4]], set()) == []
    assert VX.ue4ss_check([by[UE3]], set())[0][0] == "fail"


def test_framework_and_late_mods_are_skipped_and_earlier_patches_flagged(tmp_path):
    old, new, staging, _fresh = staging_setup(tmp_path)
    rsdir = staging / RS / "RSDragonwilds/Binaries/Win64/ue4ss/Mods/RuneSchema"
    (rsdir / "dlls").mkdir(parents=True)
    (rsdir / "dlls/main.dll").write_bytes(b"dll")
    container(rsdir / "dlls/plugins/Net/paks/Net/Networking_P.utoc", {LOOT: loot_table({"Wolf": {"Drop": 6, "XP": 15}})})
    late = time.strftime("%Y-%m-%dT%H-%MZ", time.gmtime(time.time() + 86400))
    container(staging / f"Prayer HUD 992 1.0.0 {late} 60StiiaMU" / "PrayerHUD_P.utoc", {LOOT: loot_table({"Wolf": {"Drop": 1, "XP": 15}})})
    ctx = ctx_for(tmp_path, new)
    # what 0.5.0 did: it wrote into RuneSchema's staging folder
    net = rsdir / "dlls/plugins/Net/paks/Net/Networking_P.utoc"
    from dwmu.util import sha1_file
    VX.save_state(ctx.ws.root, {RS: {"build": ctx.game.build_id, "files": {net.relative_to(staging / RS).as_posix(): sha1_file(net)}}})
    out = update(ctx, old_game=load_game(old), vortex_staging=staging)
    md = (out / "report.md").read_text()
    assert f"**{RS}**: skipped: a framework (RuneSchema)" in md
    assert f"**Prayer HUD 992 1.0.0 {late} 60StiiaMU**: skipped: uploaded to Nexus on" in md
    assert "Networking_P" not in md.split("## Pak mods", 1)[-1] and "PrayerHUD_P" not in md.split("## Pak mods", 1)[-1]
    assert f'dwmu restore --only "{RS}"' in md


def test_restore_only(tmp_path):
    old, new, staging, _fresh = staging_setup(tmp_path)
    ctx = ctx_for(tmp_path, new)
    out = update(ctx, old_game=load_game(old), vortex_staging=staging)
    staged = staging / LT / "AAC-LootTweak" / "LootTweak_P.utoc"
    apply(ctx, out)
    patched = staged.read_text()
    restore(ctx, only=["doorfix"])
    assert (staging / DF / "DoorFix/Scripts/main.lua").read_text() == HOOK
    assert staged.read_text() == patched                             # LootTweak keeps its patch
    assert set(json.loads((ctx.ws.root / "vortex_patched.json").read_text())) == {LT}
    with pytest.raises(ToolError, match="No backup holds"):
        restore(ctx, only=["nothing-like-this"])


def test_enums_and_runtime_cdo_names_are_not_errors(tmp_path):
    mod = tmp_path / "FasterTeleport"
    (mod / "Scripts").mkdir(parents=True)
    (mod / "Scripts/main.lua").write_text(
        'local e = StaticFindObject("/Script/Dominion.ETeleportationType.ETeleportationType")\n'
        'local cdo = StaticFindObject("/Script/Dominion.Default__" .. name)\n')
    r = analyze_mod(mod, JMapIndex.from_raw(NEW), None, None)
    assert r.errors == 0, [f.message for f in r.findings]


def test_doctor_sees_ue4ss_did_not_start(tmp_path, monkeypatch, capsys):
    from dwmu.cli import _session_check
    from test_two_folders import make_install
    root = make_install(tmp_path / "game", exe_age=100)
    g = load_game(root)
    (g.binaries / "ue4ss/UE4SS.log").write_text("[2026-12-12 15:40:15.5686958] UE4SS - v4.0.0 - Git SHA #30afe5ff\n")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    logs = g.saved / "Logs"
    logs.mkdir(parents=True)
    (logs / "RSDragonwilds.log").write_text(
        "Log file open, 12/12/26 19:30:00\n"
        "LogPakFile: Display: Mounted IoStore container \"../../../RSDragonwilds/Content/Paks/~mods/AAA-X/X_P.utoc\"\n"
        "LogPakFile: Warning: Failed to mount ../../../RSDragonwilds/Content/Paks/~mods/AAB-Y/Y_P.pak\n")
    assert _session_check(g) == 2
    out = capsys.readouterr().out
    assert "UE4SS did not load in that session" in out and "1 mod containers mounted" in out and "X_P.utoc" in out
    assert "Failed to mount" in out


def _pack(o) -> bytes:
    """Minimal msgpack writer for test manifests."""
    import struct as st
    if o is None:
        return b"\xc0"
    if isinstance(o, bool):
        return b"\xc3" if o else b"\xc2"
    if isinstance(o, int):
        return bytes([o]) if 0 <= o < 128 else b"\xcf" + o.to_bytes(8, "big")
    if isinstance(o, float):
        return b"\xcb" + st.pack(">d", o)
    if isinstance(o, str):
        e = o.encode()
        return (bytes([0xA0 | len(e)]) if len(e) < 32 else b"\xd9" + bytes([len(e)]) if len(e) < 256 else b"\xda" + len(e).to_bytes(2, "big")) + e
    if isinstance(o, list):
        return b"\xdc" + len(o).to_bytes(2, "big") + b"".join(_pack(x) for x in o)
    if isinstance(o, dict):
        return b"\xde" + len(o).to_bytes(2, "big") + b"".join(_pack(k) + _pack(v) for k, v in o.items())
    raise TypeError(o)


def test_vortex_deployment_records(tmp_path, monkeypatch):
    from test_two_folders import make_install
    new = load_game(make_install(tmp_path / "C_Games", exe_age=100))
    old = load_game(make_install(tmp_path / "Downloads", exe_age=50_000))
    appdata = tmp_path / "AppData"
    vdir = appdata / "Vortex" / "runescapedragonwilds"
    (vdir / "mods").mkdir(parents=True)
    monkeypatch.setenv("APPDATA", str(appdata))
    now_ms = int(time.time() * 1000)
    # pak mods: Vortex deploys them into the OLD copy
    (old.paks / "~mods/AAA-Fish").mkdir(parents=True)
    (old.paks / "~mods/AAA-Fish/Fish_P.utoc").write_text("x")
    (vdir / "vortex.deployment.dragonwilds-pak.msgpack").write_bytes(_pack({
        "version": 1, "deploymentMethod": "hardlink_activator", "deploymentTime": now_ms,
        "targetPath": str(old.paks / "~mods"), "files": [{"relPath": "AAA-Fish/Fish_P.utoc", "source": "Fish", "time": 1}]}))
    # UE4SS mods: record says deployed into the new game, but the files are gone
    (vdir / "vortex.deployment.ue4ss-mods.msgpack").write_bytes(_pack({
        "version": 1, "deploymentTime": now_ms, "targetPath": str(new.binaries / "ue4ss/Mods"),
        "files": [{"relPath": "ModMenu/Scripts/main.lua", "source": "Mod Menu 2.0.3", "time": 1},
                  {"relPath": "BPModLoaderMod/Scripts/main.lua", "source": "UE4SS V4.0.0", "time": 1}]}))
    (new.binaries / "ue4ss/Mods/BPModLoaderMod/Scripts").mkdir(parents=True)
    (new.binaries / "ue4ss/Mods/BPModLoaderMod/Scripts/main.lua").write_text("x")
    # default type: fine
    (new.root / "readme.txt").write_text("x")
    (vdir / "vortex.deployment.msgpack").write_bytes(_pack({
        "version": 1, "deploymentTime": float(now_ms), "targetPath": str(new.root),
        "files": [{"relPath": "readme.txt", "source": "Docs"}]}))
    recs = VX.read_records(VX.record_folders(new, None, vdir / "mods"))
    assert {r.kind for r in recs} == {"", "dragonwilds-pak", "ue4ss-mods"}
    rep = dict((m.split(" ", 3)[3] if False else m, lvl) for lvl, m in VX.deployment_report(recs, new, old))
    msgs = list(rep)
    pak = next(m for m in msgs if "'dragonwilds-pak' mods" in m)
    assert rep[pak] == "fail" and "your old game copy" in pak and "Manually Set Location" in pak
    lua = next(m for m in msgs if "'ue4ss-mods' mods" in m)
    assert rep[lua] == "fail" and "1 is missing (from: Mod Menu 2.0.3)" in lua and "Purge Mods, then Deploy Mods" in lua
    dflt = next(m for m in msgs if "default-type" in m)
    assert rep[dflt] == "ok" and "all present" in dflt


def test_msgpack_reader_types():
    data = {"a": [1, -3, 300, 2 ** 40, 1.5, None, True, False, "x" * 40, "y" * 300, b"\x01\x02"], "m": {"k": "v"}}
    enc = (b"\x82" + b"\xa1a" + b"\x9b" + b"\x01" + b"\xfd" + b"\xcd\x01\x2c" + b"\xcf" + (2 ** 40).to_bytes(8, "big")
           + b"\xcb" + __import__("struct").pack(">d", 1.5) + b"\xc0\xc3\xc2" + b"\xd9\x28" + b"x" * 40
           + b"\xda\x01\x2c" + b"y" * 300 + b"\xc4\x02\x01\x02" + b"\xa1m" + b"\x81\xa1k\xa1v")
    assert VX._msgpack(enc) == data
    assert VX._msgpack(b"\x92\xd6\xff\x00\x00\x00\x01\x05") == [None, 5]       # timestamp ext is skipped


def test_dumper_is_turned_off_once_dumps_exist(tmp_path):
    old, new = setup(tmp_path)
    mods = new / "RSDragonwilds/Binaries/Win64/ue4ss/Mods"
    (mods / "DWMU_Dumper/Scripts").mkdir(parents=True)
    (mods / "DWMU_Dumper/enabled.txt").write_text("")
    (mods / "mods.txt").write_text("DWMU_Dumper : 1\nKeybinds : 1\n")
    update(ctx_for(tmp_path, new), old_game=load_game(old))
    assert not (mods / "DWMU_Dumper/enabled.txt").exists()
    assert "DWMU_Dumper : 0" in (mods / "mods.txt").read_text()


def test_mod_patched_for_previous_build_is_updated_again_from_a_snapshot(tmp_path):
    from dwmu.report import Report
    from dwmu.updater import _select_staged
    from dwmu.util import sha1_file
    _old, new, staging, _fresh = staging_setup(tmp_path)
    ctx = ctx_for(tmp_path, new)
    f = staging / LT / "AAC-LootTweak/LootTweak_P.utoc"
    VX.save_state(ctx.ws.root, {LT: {"build": "exe-111", "files": {"AAC-LootTweak/LootTweak_P.utoc": sha1_file(f)}}})
    rep = Report("t")
    assert LT not in {m.name for m in _select_staged(ctx, rep, staging, VX.VortexState(), None, None)}
    assert any("run `dwmu snapshot`" in t for n, t in rep.staged if n == LT)
    (ctx.ws.build_dir("exe-111") / "snapshot.json").write_text("{}")
    assert LT in {m.name for m in _select_staged(ctx, Report("t"), staging, VX.VortexState(), None, None)}


def test_restore_skips_mods_vortex_has_replaced(tmp_path):
    import shutil
    old, new, staging, _fresh = staging_setup(tmp_path)
    ctx = ctx_for(tmp_path, new)
    apply(ctx, update(ctx, old_game=load_game(old), vortex_staging=staging))
    shutil.rmtree(staging / LT)                       # the author's update replaced this mod in Vortex
    restore(ctx)
    assert not (staging / LT).exists()                # no stray folder for Vortex to trip over
    assert (staging / DF / "DoorFix/Scripts/main.lua").read_text() == HOOK


def test_dumper_is_turned_off_even_while_vortex_has_ue4ss_undeployed(tmp_path):
    from dwmu.ue4ss import detect, dumper_enabled
    old, new = setup(tmp_path)
    win = new / "RSDragonwilds/Binaries/Win64"
    mods = win / "ue4ss/Mods"
    (mods / "DWMU_Dumper/Scripts").mkdir(parents=True)
    (mods / "DWMU_Dumper/enabled.txt").write_text("")
    (win / "ue4ss/UE4SS.dll").unlink()                       # Vortex purged UE4SS; dwmu's dumper stays behind
    (win / "dwmapi.dll").unlink()
    ctx = ctx_for(tmp_path, new)
    assert ctx.ue.layout == "none" and dumper_enabled(ctx.ue)
    update(ctx, old_game=load_game(old))
    assert not (mods / "DWMU_Dumper/enabled.txt").exists() and not dumper_enabled(detect(ctx.game))
