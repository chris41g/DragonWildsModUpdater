"""dwmu - Dragonwilds Mod Updater.

    dwmu paths --old-game-dir D:\\RSDW_1.0 --game-dir D:\\RSDW_1.1   save your two game folders
    dwmu setup                 find the game, download retoc/UAssetGUI, install the dumper mod
    dwmu doctor                check UE4SS, mods and logs; say what is wrong
    dwmu dump                  (re)enable the dumper mod; then play once to dump reflection data
    dwmu update [--apply]      check/fix Lua mods, rebuild pak mods, write a report (mods come from Vortex's
                               staging folder when Vortex is used, else from the old game folder)
    dwmu apply <output dir>    write what `update` produced into Vortex's staging folder, or the game folder
    dwmu restore [backup]      put back the Vortex staging files the last apply replaced
    dwmu console on|off        turn the UE4SS console window on or off
    dwmu snapshot              record the current build while your mods work (alternative to keeping a copy)
    dwmu lua <mod folder>      check one Lua mod
    dwmu fetch-old             download the previous build you own (if you didn't keep a copy)
    dwmu selftest              verify UAssetGUI round-trips a game asset byte-for-byte

Folder and file options work before or after the command, and `dwmu paths` remembers them:
    --game-dir      the updated game (1.1)          --old-game-dir  the version your mods were made for (1.0)
    --vortex-staging  Vortex's staging folder (auto-detected from Vortex)
    --usmap/--jmap  dumps for the updated game      --old-usmap/--old-jmap  dumps for the old version
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import time
from pathlib import Path

from . import paks as P
from . import uasset as UA
from . import vortex as VX
from .game import Game, Workspace, discover_game, load_game
from .jmap import JMapIndex, newest_dump
from .lua_analyzer import analyze_mod
from .tools import ToolError, Tools, marauder_cmd, warn_missing_optional
from .ue4ss import (console_state, detect, disable_dumper, dumper_enabled, install_dumper, list_mods, read_mods_txt,
                    set_console, triage_log)
from .updater import Ctx, apply, collect_dumps, fetch_old, restore, same_as_new_build, snapshot, update
from .util import err, head, log, ok, warn

APP_ROOT = Path(__file__).resolve().parent.parent
DUMPER_SRC = APP_ROOT / "dumper_mod" / "DWMU_Dumper"
PATH_KEYS = ("game_dir", "old_game_dir", "vortex_staging", "usmap", "jmap", "old_usmap", "old_jmap")


def _workspace(args) -> Workspace:
    root = Path(args.workspace) if getattr(args, "workspace", None) else APP_ROOT / "workspace"
    root.mkdir(parents=True, exist_ok=True)
    return Workspace(root)


def _opt(args, cfg: dict, key: str) -> str | None:
    return getattr(args, key, None) or cfg.get(key)


def _load(path: str, what: str) -> Game:
    try:
        return load_game(path)
    except FileNotFoundError as e:
        raise ToolError(f"{what}: {e}") from e


def _game(ws: Workspace, args, required: bool = True) -> Game | None:
    cfg = ws.load_config()
    if getattr(args, "game_dir", None):
        return _load(args.game_dir, "--game-dir")
    if cfg.get("game_dir"):
        return _load(cfg["game_dir"], "saved game folder (change it with `dwmu paths --game-dir ...`)")
    g = discover_game()
    if g:
        return g
    if required:
        raise ToolError("Could not find RuneScape: Dragonwilds. Set it with:  dwmu paths --game-dir \"<folder>\"")
    return None


def _old_game(ws: Workspace, args) -> Game | None:
    p = _opt(args, ws.load_config(), "old_game_dir")
    return _load(p, "old game folder") if p else None


def _ctx(args) -> Ctx:
    ws = _workspace(args)
    g = _game(ws, args)
    return Ctx(ws, g, Tools(ws.tools), detect(g))


def _path_or_none(v: str | None) -> Path | None:
    return Path(v) if v else None


def _staging(ctx: Ctx, args, cfg: dict) -> Path | None:
    """Vortex's staging folder: the saved/given one, else the one Vortex's manifest or %APPDATA% points to."""
    v = _opt(args, cfg, "vortex_staging")
    if v:
        p = Path(v).expanduser()
        if not p.is_dir():
            raise ToolError(f"Vortex staging folder not found: {p}  (change it with `dwmu paths --vortex-staging ...`)")
        return p
    return VX.find_staging(VX.detect(ctx.game, ctx.ue))


# ------------------------------------------------------------------ commands
def cmd_paths(args) -> int:
    ws = _workspace(args)
    cfg = ws.load_config()
    changed = False
    for key in PATH_KEYS:
        v = getattr(args, key, None)
        if v:
            p = Path(v).expanduser()
            if key.endswith("game_dir"):
                g = _load(str(p), f"--{key.replace('_', '-')}")
                v = str(g.root)
            elif key == "vortex_staging":
                if not p.is_dir():
                    raise ToolError(f"{p} is not a folder")
                v = str(p.resolve())
            elif not p.is_file():
                raise ToolError(f"{p} does not exist")
            cfg[key] = v if key.endswith("game_dir") or key == "vortex_staging" else str(p.resolve())
            changed = True
    if args.clear_old:
        for key in ("old_game_dir", "old_usmap", "old_jmap"):
            cfg.pop(key, None)
        changed = True
    if args.clear:
        for key in PATH_KEYS:
            cfg.pop(key, None)
        changed = True
    if changed:
        ws.save_config(cfg)
    head("Saved folders and files" + (" (updated)" if changed else ""))
    for key in PATH_KEYS:
        v = cfg.get(key)
        label = {"game_dir": "new game (1.1)", "old_game_dir": "old game (1.0)", "vortex_staging": "Vortex staging",
                 "usmap": "new .usmap",
                 "jmap": "new .jmap", "old_usmap": "old .usmap", "old_jmap": "old .jmap"}[key]
        if not v:
            auto = {"game_dir": ", auto-detect from Steam", "vortex_staging": ", auto-detect from Vortex"}.get(key, "")
            log(f"  {label:16} (not set{auto})")
            continue
        if key == "vortex_staging":
            if Path(v).is_dir():
                staged = VX.scan_staging(Path(v))
                ok(f"{label:16} {v}  ({sum(1 for m in staged if not m.skip)} mods to patch from)")
            else:
                err(f"{label:16} {v}  (folder not found)")
            continue
        if key.endswith("game_dir"):
            try:
                g = load_game(v)
                ue = detect(g)
                ok(f"{label:16} {g.root}  build {g.build_id}, UE4SS {ue.version_str or ue.layout}, "
                   f"{len(P.find_pak_mods(g.paks))} pak mods, {sum(1 for m in list_mods(ue) if m.kind != 'empty')} UE4SS mods")
                dumps = [d for d in (newest_dump([ue.base, g.binaries], '.usmap'), newest_dump([ue.base, g.binaries], '.jmap')) if d]
                if dumps:
                    log(f"  {'':16} dumps found: {', '.join(str(d) for d in dumps)}")
            except FileNotFoundError as e:
                err(f"{label:16} {v}  ({e})")
        else:
            (ok if Path(v).is_file() else err)(f"{label:16} {v}")
    return 0


def cmd_setup(args) -> int:
    ws = _workspace(args)
    head("Finding the game")
    g = _game(ws, args)
    ok(f"{g.project}  (build {g.build_id}, {g.platform})")
    old = _old_game(ws, args)
    if old:
        ok(f"old game folder: {old.project}  (build {old.build_id})")
    tools = Tools(ws.tools)
    head("Tools")
    for name in ("retoc", "UAssetGUI"):
        try:
            p = tools.install(name, force=args.force)
            ok(f"{name}: {p}")
        except Exception as e:
            err(f"{name}: {e}")
    if args.with_depotdownloader:
        try:
            ok(f"DepotDownloader: {tools.install('DepotDownloader', force=args.force)}")
        except Exception as e:
            err(f"DepotDownloader: {e}")
    if os.name == "nt" and not shutil.which("dotnet"):
        warn("UAssetGUI needs the .NET 8 Desktop Runtime. If `dwmu selftest` fails, install it from "
             "https://dotnet.microsoft.com/download/dotnet/8.0")
    warn_missing_optional(tools)
    ue = detect(g)
    head("UE4SS")
    if ue.layout == "none":
        err("UE4SS is not installed in the new game folder. Install UE4SS 4.0+ ('UE4SS for RSDragonwilds' on Nexus), "
            "start the game once, then run setup again.")
        return 1
    ok(f"Dumper mod installed: {install_dumper(ue, DUMPER_SRC)}")
    log("\nNext: start the game, load into a world, wait ~20 s for '[DWMU_Dumper] DONE' in the UE4SS console, quit.")
    log("Then run:  dwmu doctor")
    return 0


def cmd_doctor(args) -> int:
    ctx = _ctx(args)
    g, ue = ctx.game, ctx.ue
    bad = 0
    head("Game")
    ok(f"{g.project}")
    ok(f"build {g.build_id}" + (f", last updated {time.strftime('%Y-%m-%d %H:%M', time.localtime(g.last_updated))}" if g.last_updated else ""))
    head("UE4SS")
    if ue.layout == "none":
        err("not installed")
        bad += 1
    else:
        if ue.version:
            (ok if ue.version[0] >= 4 else err)(
                f"version {ue.version_str} (SHA {ue.sha})" + ("" if ue.version[0] >= 4 else
                                                                " - game 1.1 'Luminance' mods and RuneSchema 1.0 need UE4SS 4.0+"))
            bad += ue.version[0] < 4
        else:
            warn("no UE4SS.log yet: start the game once with UE4SS installed")
        ok(f"layout: {ue.layout} ({ue.base}), proxy: {ue.proxy}")
    for p in ue.problems:
        err(p)
        bad += 1
    if ue.mods_dir and ue.shared_dir and not (ue.shared_dir / "UEHelpers").exists() and not list(ue.shared_dir.glob("UEHelpers*")):
        err("ue4ss/Mods/shared/UEHelpers is missing; most Lua mods require it. Reinstall UE4SS.")
        bad += 1
    exe_time = g.exe.stat().st_mtime if g.exe else 0
    head("Mods")
    txt = read_mods_txt(ue.mods_dir) if ue.mods_dir else {}
    for m in list_mods(ue):
        if m.name == "Keybinds":
            continue
        note = "" if m.enabled else " (disabled)"
        if m.kind == "empty":
            err(f"{m.name}: folder has no Scripts/main.lua or dlls/main.dll{note}")
            bad += 1
        else:
            ok(f"{m.name}: {m.kind}{note}")
    for name, on in txt.items():
        if on and ue.mods_dir and not (ue.mods_dir / name).exists():
            warn(f"mods.txt enables '{name}' but there is no such folder")
    for pm in P.find_pak_mods(g.paks):
        stale = exe_time and max(f.stat().st_mtime for f in pm.files) < exe_time
        (warn if stale else ok)(f"pak: {pm.rel_folder}/{pm.name}" + (" - older than the current game build, likely broken" if stale else ""))
    rs = ue.mods_dir / "RuneSchema" if ue.mods_dir else None
    if rs and rs.exists():
        ok(f"RuneSchema present ({rs})")
    vx = VX.detect(g, ue)
    if vx.active:
        ok(f"Vortex manages this game: {len(vx.managed)} deployed files ({', '.join(str(m.parent.name) for m in vx.manifests)}). "
           "Disable mods in Vortex rather than moving their files.")
    try:
        sdir = _staging(ctx, args, ctx.ws.load_config())
    except ToolError as e:
        err(str(e))
        bad += 1
        sdir = None
    recs = VX.read_records(VX.record_folders(g, ue, sdir))
    if sdir:
        staged = VX.scan_staging(sdir)
        live = VX.deployed_mods(vx) | VX.recorded_sources(recs)
        usable = [m for m in staged if not m.skip]
        ok(f"Vortex staging folder: {sdir}  ({len(usable)} mods dwmu can patch, "
           f"{sum(1 for m in usable if m.name in live)} of them enabled)")
        for lvl, msg in VX.ue4ss_check(staged, live):
            {"ok": ok, "warn": warn}.get(lvl, err)(msg)
            bad += lvl == "fail"
    if recs:
        for lvl, msg in VX.deployment_report(recs, g, _old_game(ctx.ws, args)):
            {"ok": ok, "warn": warn}.get(lvl, err)(msg)
            bad += lvl == "fail"
    elif sdir:
        warn("No Vortex deployment record found for this game folder: Vortex has never deployed here, or it deploys "
             "somewhere else. Check the game's location in Vortex (Games page).")
    head("UE4SS.log")
    bad += _session_check(g)
    tri = triage_log(ue.log_file) if ue.log_file else None
    if tri:
        if tri.started:
            ok(f"{len(tri.started)} mods started: {', '.join(tri.started[:20])}{' ...' if len(tri.started) > 20 else ''}")
        for who, lines in tri.errors.items():
            err(f"{who}:")
            for line in lines:
                log(f"         {line}")
            bad += 1
        for line in tri.general[:10]:
            warn(line)
    else:
        warn("no log")
    crashes = g.saved / "Crashes"
    if crashes.is_dir():
        recent = sorted((d for d in crashes.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime)[-3:]
        if recent:
            head("Recent crashes")
            for d in recent:
                warn(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(d.stat().st_mtime))}  {d}")
    head("Update data")
    cfg = ctx.ws.load_config()
    usmap, jmap = collect_dumps(ctx, usmap=_path_or_none(_opt(args, cfg, "usmap")), jmap=_path_or_none(_opt(args, cfg, "jmap")))
    (ok if usmap else warn)(f"new build mappings: {usmap or 'missing - run the game once with DWMU_Dumper (or --usmap)'}")
    (ok if jmap else warn)(f"new build reflection dump: {jmap or 'missing - run the game once with DWMU_Dumper (or --jmap)'}")
    if usmap and jmap and dumper_enabled(ue):
        if disable_dumper(ue):
            warn("DWMU_Dumper was still on; turned it off. This version's dumps are saved, and it freezes the game "
                 "for several seconds after every spawn (including when you join someone).")
    old = _old_game(ctx.ws, args)
    if old:
        oue = detect(old)
        ou = _opt(args, cfg, "old_usmap") or newest_dump([oue.base, old.binaries], ".usmap")
        oj = _opt(args, cfg, "old_jmap") or newest_dump([oue.base, old.binaries], ".jmap")
        same = old.build_id == g.build_id
        (err if same else ok)(f"old game folder: {old.root} (build {old.build_id})" + (" - SAME build as the new folder" if same else ""))
        bad += same
        if ou and same_as_new_build(ctx, Path(ou), "mappings.usmap"):
            err(f"old build mappings: {ou} is byte-identical to the NEW build's mappings - it was dumped from 1.1, not the "
                "old version. Move it out of the old folder and use --old-usmap with a real old dump, or pip install marauder.")
            bad += 1
        else:
            (ok if ou else warn)(f"old build mappings: {ou or ('none; marauder will build them' if marauder_cmd() else 'missing - pass --old-usmap or pip install marauder')}")
        if oj and same_as_new_build(ctx, Path(oj), "reflection.jmap"):
            warn(f"old build reflection dump: {oj} is identical to the new build's; it will be ignored")
        else:
            (ok if oj else warn)(f"old build reflection dump: {oj or 'none (optional: enables Lua rename suggestions)'}")
        (ok if P.find_pak_mods(old.paks) else warn)(f"pak mods in old folder: {len(P.find_pak_mods(old.paks))}")
    else:
        snaps = ctx.ws.snapshots()
        (ok if snaps else warn)(f"old build: {', '.join(p.name for p in snaps) or 'none - set it with `dwmu paths --old-game-dir <1.0 folder>`'}")
    for name in ("retoc", "UAssetGUI"):
        p = ctx.tools.path(name)
        (ok if p else err)(f"{name}: {p or 'missing - run `dwmu setup`'}")
    log("")
    ue_bad = ue.layout == "none" or bool(ue.problems) or (ue.version is not None and ue.version[0] < 4)
    if not bad:
        log("Looks good.")
    elif ue_bad:
        log(f"{bad} problem(s) above. Fix the UE4SS ones first; they make every mod look broken.")
    else:
        log(f"{bad} problem(s) above. UE4SS itself is fine; these are individual mods (they don't block `dwmu update`).")
    return 1 if bad else 0


_UE4SS_T = re.compile(r"^\[(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})")
_GAME_T = re.compile(r"Log file open,\s+(\d{1,2})/(\d{1,2})/(\d{2,4})\s+(\d{1,2}):(\d{2}):(\d{2})")
_BAD_WORDS = re.compile(r"fail|error|corrupt|invalid|unable|mismatch|could ?n[o']t", re.I)


def _first_line_time(path: Path, rx: re.Pattern, mdy: bool) -> float | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for _ in range(5):
                m = rx.search(fh.readline())
                if m:
                    a, b, c, h, mi, sec = (int(x) for x in m.groups())
                    y, mo, d = ((c + 2000 if c < 100 else c), a, b) if mdy else (a, b, c)
                    return time.mktime((y, mo, d, h, mi, sec, 0, 0, -1))
    except OSError:
        pass
    return None


def _session_check(g: Game) -> int:
    """Did UE4SS start in the last game session? Also: what the game log says about ~mods. Returns problems found."""
    fmt = lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t))  # noqa: E731
    bad = 0
    logs = [p for p in (g.binaries / "ue4ss" / "UE4SS.log", g.binaries / "UE4SS.log") if p.exists()]
    game_log = g.saved / "Logs" / "RSDragonwilds.log"
    newest = max(logs, key=lambda p: p.stat().st_mtime) if logs else None
    if newest:
        log(f"  {newest}  (last written {fmt(newest.stat().st_mtime)})")
        if newest.parent == g.binaries:
            err("The newest UE4SS.log is Win64\\UE4SS.log, which only an old UE4SS (3.x layout) writes. Game 1.1 needs "
                "UE4SS 4.0: in Vortex, enable only the 4.0 copy and Deploy.")
            bad += 1
    if game_log.exists():
        gst = game_log.stat()
        g_start = _first_line_time(game_log, _GAME_T, mdy=True) or getattr(gst, "st_birthtime", None)
        u_start = _first_line_time(newest, _UE4SS_T, mdy=False) if newest else None
        if g_start and (u_start is None or g_start - u_start > 90):
            err(f"The game was last started {fmt(g_start)}, but " +
                (f"UE4SS last started {fmt(u_start)}" if u_start else "there is no UE4SS log") +
                ": UE4SS did not load in that session, so no Lua mod ran. Check which UE4SS is enabled in Vortex "
                "(only the 4.0 one) and that it is deployed.")
            bad += 1
        try:
            lines = game_log.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        modlines = [ln for ln in lines if "~mods" in ln.lower() or "logicmods" in ln.lower()]
        probs = [ln.strip() for ln in modlines if _BAD_WORDS.search(ln)]
        mounted = {m.group(0) for ln in modlines if "mount" in ln.lower() and not _BAD_WORDS.search(ln)
                   for m in [re.search(r"[^/\\\s'\"]+\.(?:utoc|pak)", ln, re.I)] if m}
        if modlines:
            (ok if not probs else warn)(f"game log ({fmt(gst.st_mtime)}): {len(mounted)} mod containers mounted from ~mods/LogicMods"
                                        + (f": {', '.join(sorted(mounted)[:12])}{' ...' if len(mounted) > 12 else ''}" if mounted else ""))
            for ln in probs[:10]:
                err(ln[:240])
            bad += bool(probs)
        else:
            log(f"  game log ({fmt(gst.st_mtime)}) doesn't mention ~mods; it may not log pak mounts")
    return bad


def cmd_dump(args) -> int:
    ctx = _ctx(args)
    if ctx.ue.layout == "none":
        err("UE4SS is not installed")
        return 1
    install_dumper(ctx.ue, DUMPER_SRC)
    ok(f"DWMU_Dumper enabled in {ctx.game.root}.")
    log("Start the game, load into a world and wait ~20 s (or press Ctrl+F10). When the UE4SS console says\n"
        "'[DWMU_Dumper] DONE', quit the game. Then run `dwmu update`.")
    return 0


def cmd_snapshot(args) -> int:
    ctx = _ctx(args)
    cfg = ctx.ws.load_config()
    snapshot(ctx, usmap=_path_or_none(_opt(args, cfg, "usmap")), jmap=_path_or_none(_opt(args, cfg, "jmap")))
    return 0


def cmd_update(args) -> int:
    ctx = _ctx(args)
    cfg = ctx.ws.load_config()
    staging = _staging(ctx, args, cfg) if args.mods_from in ("auto", "vortex") else None
    out = update(ctx, from_build=args.from_build, allow_replace=args.allow_replace, two_way=not args.no_two_way,
           emit_runeschema=args.runeschema, only=args.only, old_game=_old_game(ctx.ws, args),
           usmap=_path_or_none(_opt(args, cfg, "usmap")), jmap=_path_or_none(_opt(args, cfg, "jmap")),
           old_usmap=_path_or_none(_opt(args, cfg, "old_usmap")), old_jmap=_path_or_none(_opt(args, cfg, "old_jmap")),
           mods_from=args.mods_from, partial=args.partial, vortex_staging=staging, keep_old_values=args.keep_old_values)
    if args.apply:
        apply(ctx, out)
    return 0


def cmd_apply(args) -> int:
    apply(_ctx(args), Path(args.output_dir), force=args.force)
    return 0


def cmd_console(args) -> int:
    ctx = _ctx(args)
    if ctx.ue.layout == "none":
        raise ToolError("UE4SS is not installed in the game folder (with Vortex: enable UE4SS 4.0 and Deploy)")
    if args.state in ("on", "off"):
        f = set_console(ctx.ue, args.state == "on", args.dx11)
        ok(f"UE4SS console turned {args.state} in {f}")
    st = console_state(ctx.ue)
    on = all(st.get(k) == "1" for k in ("ConsoleEnabled", "GuiConsoleEnabled", "GuiConsoleVisible"))
    log(f"  console: {'on' if on else 'off'}  ({', '.join(f'{k}={v}' for k, v in st.items()) or 'no [Debug] settings found'})")
    if on:
        log("  Start the game: a console window opens with the live log, plus the UE4SS window (Live View, Dumpers).\n"
            "  Ctrl+O hides or shows the UE4SS window. If that window is blank, run:  dwmu console on --dx11")
    return 0


def cmd_lookup(args) -> int:
    import json as _json
    from .jmap import lookup
    j = Path(args.jmap) if getattr(args, "jmap", None) else None
    if j is None:
        _u, j = collect_dumps(_ctx(args))
    if not j:
        raise ToolError("No reflection dump (.jmap) for this game version yet: run `dwmu dump`, play once, quit.")
    hits = lookup(j, args.text)
    if not hits:
        warn(f"nothing in {j.name} matches '{args.text}'")
        log("  The dump only holds Blueprint classes that were loaded in the game when it ran. To include one: run\n"
            "  `dwmu dump`, start the game, go where that thing is used (e.g. collect water), press Ctrl+F10,\n"
            "  wait for '[DWMU_Dumper] DONE', quit, then run `dwmu update` (it saves the new dump) and look it up again.")
        return 1
    for path, obj in hits:
        head(path)
        body = _json.dumps(obj, indent=1)
        log(body if len(body) <= 4000 else body[:4000] + "\n  ... (cut)")
    return 0


def cmd_restore(args) -> int:
    restore(_ctx(args), _path_or_none(args.backup), args.only)
    return 0


def cmd_lua(args) -> int:
    jm_new = JMapIndex.build(args.jmap) if getattr(args, "jmap", None) else None
    jm_old = JMapIndex.build(args.old_jmap) if getattr(args, "old_jmap", None) else None
    shared = Path(args.shared) if args.shared else None
    if jm_new is None:
        try:
            ctx = _ctx(args)
            _u, j = collect_dumps(ctx)
            jm_new = JMapIndex.build(j) if j else None
            shared = shared or ctx.ue.shared_dir
        except ToolError:
            pass
    rc = 0
    for d in args.mod_dirs:
        r = analyze_mod(Path(d), jm_new, jm_old, shared)
        head(f"{r.name}: {r.errors} errors, {r.warnings} warnings ({r.files_checked} files)")
        for f in r.findings:
            (err if f.severity == "error" else warn if f.severity == "warning" else log)(f"{f.file}:{f.line} {f.message}")
        rc |= 1 if r.errors else 0
    if jm_new is None:
        warn("No reflection dump given (--jmap), so only structure and crash patterns were checked.")
    return rc


def cmd_fetch_old(args) -> int:
    fetch_old(_ctx(args), args.manifest, args.username, args.full)
    return 0


def cmd_selftest(args) -> int:
    ctx = _ctx(args)
    cfg = ctx.ws.load_config()
    usmap, _ = collect_dumps(ctx, usmap=_path_or_none(_opt(args, cfg, "usmap")))
    if not usmap:
        err("no mappings for this build; run `dwmu dump` and play once (or pass --usmap)")
        return 1
    from .updater import _asset_file, extract_base, game_index, mapping_name
    mname = mapping_name(ctx, ctx.game.build_id, usmap)
    idx = game_index(ctx)
    picks = [p for p in idx.by_path if "/DT_" in p][:2] or list(idx.by_path)[:2]
    log(f"  package ID check: {'our CityHash matches this build' if idx.check_hash() else 'CityHash does NOT match (mod-only packages with shortened paths will be guessed and verified after rebuild)'}")
    work = ctx.ws.root / "work" / "selftest"
    shutil.rmtree(work, ignore_errors=True)
    extract_base(ctx, ctx.game, picks, work)
    good = True
    for pkg in picks:
        a = _asset_file(work, pkg)
        if not a:
            err(f"{pkg}: not extracted")
            good = False
            continue
        try:
            same, msg = UA.roundtrip_ok(ctx.tools, a, mname)
        except ToolError as e:
            same, msg = False, str(e)
        (ok if same else err)(f"{pkg}: {msg}")
        good &= same
    log("UAssetGUI round trip works; merges can be trusted." if good else
        "Round trip failed: update UAssetGUI (try its experimental build) before trusting rebuilt paks.")
    return 0 if good else 1


# ---------------------------------------------------------------- argparse
def _common() -> argparse.ArgumentParser:
    c = argparse.ArgumentParser(add_help=False)
    g = c.add_argument_group("folders and files (saved ones from `dwmu paths` are used when omitted)")
    S = argparse.SUPPRESS
    g.add_argument("--workspace", default=S, help="where dwmu keeps tools, build data and output (default: ./workspace)")
    g.add_argument("--game-dir", default=S, help="the updated game folder, e.g. ...\\steamapps\\common\\RSDragonwilds")
    g.add_argument("--old-game-dir", default=S, help="a folder with the version your mods were made for (e.g. a 1.0 copy)")
    g.add_argument("--vortex-staging", default=S,
                   help="Vortex's staging folder, e.g. %%APPDATA%%\\Vortex\\runescapedragonwilds\\mods (auto-detected)")
    g.add_argument("--usmap", default=S, help="Mappings.usmap of the updated game")
    g.add_argument("--jmap", default=S, help=".jmap reflection dump of the updated game")
    g.add_argument("--old-usmap", default=S, help="Mappings.usmap of the old version")
    g.add_argument("--old-jmap", default=S, help=".jmap reflection dump of the old version")
    return c


def build_parser() -> argparse.ArgumentParser:
    common = _common()
    ap = argparse.ArgumentParser(prog="dwmu", description="Dragonwilds Mod Updater", parents=[common],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = ap.add_subparsers(dest="cmd")

    def add(name, help_, fn):
        s = sub.add_parser(name, help=help_, parents=[common])
        s.set_defaults(fn=fn)
        return s

    s = add("paths", "save/show the game folders and dump files to use", cmd_paths)
    s.add_argument("--clear-old", action="store_true", help="forget the old game folder and old dumps")
    s.add_argument("--clear", action="store_true", help="forget all saved folders and files")
    s = add("setup", "find the game, install tools and the dumper mod", cmd_setup)
    s.add_argument("--force", action="store_true", help="re-download tools")
    s.add_argument("--with-depotdownloader", action="store_true")
    add("doctor", "diagnose UE4SS, mods and logs", cmd_doctor)
    add("dump", "enable the dumper mod", cmd_dump)
    add("snapshot", "record the current build while mods work", cmd_snapshot)
    s = add("update", "check/fix mods for the updated game", cmd_update)
    s.add_argument("--from", dest="from_build", help="snapshot build id to compare against (when no old game folder is set)")
    s.add_argument("--mods-from", choices=("auto", "vortex", "old", "new"), default="auto",
                   help="where the mods come from: Vortex's staging folder, the old game folder or the new one "
                        "(auto: Vortex's staging folder if found, else the old folder if it has mods)")
    s.add_argument("--apply", action="store_true", help="install the results right away (same as running `dwmu apply`)")
    s.add_argument("--keep-old-values", action="store_true",
                   help="for mods made for an older game version than your old copy, also apply their non-Blueprint "
                        "differences (they may be leftovers from that version)")
    s.add_argument("--allow-replace", action="store_true", help="force un-mergeable assets in as whole replacements")
    s.add_argument("--no-two-way", action="store_true", help="refuse merges without an old base asset")
    s.add_argument("--runeschema", action="store_true", help="also write RuneSchema patch files (experimental)")
    s.add_argument("--only", nargs="+", help="only these mods (UE4SS folder names or pak names)")
    s.add_argument("--partial", action="store_true",
                   help="still build a mod when some of its assets can't be updated (those keep the game's version)")
    s = add("apply", "write an update's results into Vortex's staging folder (or the game folder)", cmd_apply)
    s.add_argument("output_dir")
    s.add_argument("--force", action="store_true",
                   help="game-folder results only: also overwrite files Vortex deployed (not recommended)")
    s = add("console", "turn the UE4SS console on or off (no argument: show the current setting)", cmd_console)
    s.add_argument("state", nargs="?", choices=("on", "off"))
    s.add_argument("--dx11", action="store_true", help="also set GraphicsAPI = dx11 (fixes a blank UE4SS window)")
    s = add("lookup", "show a class, function or property from the game's reflection dump", cmd_lookup)
    s.add_argument("text", help="part of its name, e.g. TryAddItemDataToPlayerInventory")
    s = add("restore", "put back the Vortex staging files an apply replaced", cmd_restore)
    s.add_argument("backup", nargs="?", help="backup folder (default: the newest)")
    s.add_argument("--only", nargs="+", help="only these Vortex mods (part of the name is enough), e.g. --only RuneSchema")
    s = add("lua", "check Lua mod folders", cmd_lua)
    s.add_argument("mod_dirs", nargs="+")
    s.add_argument("--shared", help="ue4ss/Mods/shared folder")
    s = add("fetch-old", "download a previous build you own (needs DepotDownloader)", cmd_fetch_old)
    s.add_argument("--manifest", required=True, help="manifest id from steamdb.info/depot/1374491/manifests/")
    s.add_argument("--username", required=True, help="your Steam account name")
    s.add_argument("--full", action="store_true", help="download the whole build (then use it as --old-game-dir)")
    add("selftest", "check UAssetGUI round-trips game assets", cmd_selftest)
    return ap


def _ask_folder(prompt: str, current: str | None) -> str | None:
    shown = f" [{current}]" if current else ""
    v = input(f"{prompt}{shown}: ").strip().strip('"')
    return v or current


def interactive_paths() -> int:
    ws = Workspace(APP_ROOT / "workspace")
    cfg = ws.load_config()
    log("Paste each folder (the one containing the RSDragonwilds folder). Press Enter to keep the current value.\n")
    old = _ask_folder("Old game folder - the version your mods were made for (1.0)", cfg.get("old_game_dir"))
    new = _ask_folder("New game folder - the updated game (1.1)", cfg.get("game_dir"))
    guess = cfg.get("vortex_staging") or next((str(p) for p in VX.staging_candidates(None) if p.is_dir()), None)
    vst = _ask_folder("Vortex staging folder (where Vortex keeps your installed mods)", guess)
    argv = ["paths"]
    if new:
        argv += ["--game-dir", new]
    if old:
        argv += ["--old-game-dir", old]
    if vst:
        argv += ["--vortex-staging", vst]
    return main(argv)


def _toggle_console() -> int:
    try:
        ctx = _ctx(argparse.Namespace())
    except ToolError as e:
        err(str(e))
        return 2
    st = console_state(ctx.ue)
    on = all(st.get(k) == "1" for k in ("ConsoleEnabled", "GuiConsoleEnabled", "GuiConsoleVisible"))
    return main(["console", "off" if on else "on"])


def _offer_apply() -> int:
    runs = sorted((APP_ROOT / "workspace" / "output").glob("*/run.json"))
    if not runs:
        return 0
    run = runs[-1].parent

    def has_files(d: Path) -> bool:
        return d.is_dir() and any(f.is_file() for f in d.rglob("*"))

    if has_files(run / "staging"):
        q = "Write the patched mods into Vortex's staging folder now? Close the game first. [y/N]: "
    elif has_files(run / "paks") or has_files(run / "ue4ss_mods"):
        q = "Install the results into the game folder now (what they replace is backed up first)? Close the game first. [y/N]: "
    else:
        return 0
    a = input("\n" + q).strip().lower()
    return main(["apply", str(run)]) if a in ("y", "yes") else 0


MENU = [
    ("Set my 1.0 and 1.1 game folders", None),
    ("Check my setup (doctor)", ["doctor"]),
    ("First-time setup (tools + dumper mod)", ["setup"]),
    ("Check and fix my mods for the new game (update)", ["update"]),
    ("Undo the last write to Vortex's staging folder (restore)", ["restore"]),
    ("Save a snapshot (mods currently work)", ["snapshot"]),
    ("Verify UAssetGUI (selftest)", ["selftest"]),
    ("Turn the UE4SS console on or off", "console"),
]


def interactive() -> int:
    log("Dragonwilds Mod Updater\n")
    for i, (label, _) in enumerate(MENU, 1):
        log(f"  {i}. {label}")
    log("  q. Quit\n")
    choice = input("Choose: ").strip().lower()
    if not choice.isdigit() or not (1 <= int(choice) <= len(MENU)):
        return 0
    argv = MENU[int(choice) - 1][1]
    if argv == "console":
        rc = _toggle_console()
    else:
        rc = interactive_paths() if argv is None else main(argv)
    if argv == ["update"] and rc == 0:
        rc = _offer_apply()
    input("\nPress Enter to close...")
    return rc


def main(argv: list[str] | None = None) -> int:
    if argv is None and len(sys.argv) == 1:
        return interactive()
    ap = build_parser()
    args = ap.parse_args(argv)
    if not getattr(args, "fn", None):
        ap.print_help()
        return 0
    try:
        return args.fn(args) or 0
    except (ToolError, FileNotFoundError, PermissionError) as e:
        err(str(e))
        return 2
    except KeyboardInterrupt:
        return 130
