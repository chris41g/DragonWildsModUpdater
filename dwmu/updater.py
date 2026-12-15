"""The update pipeline.

Two ways to tell dwmu what the "old" build was:
  * a snapshot taken with `dwmu snapshot` while the old build was installed, or
  * an old game folder you point at with --old-game-dir (e.g. a copy of 1.0 you kept).
Either way dwmu needs, for the old build: its mappings (.usmap), its package index (paths,
IDs, content hashes), the game assets the mods replace (as JSON), and the mods' own packages
extracted against that build.

Mod packages are matched to game assets by FPackageId, never by the path written in the mod's
container (many mods were packed with shortened paths).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from . import paks as P
from . import runeschema as RS
from . import uasset as UA
from . import vortex as VX
from .assetjson import AssetDoc
from .cityhash import package_id, validated
from .game import APP_ID, DEPOT_ID, Game, Workspace
from .jmap import JMapIndex, newest_dump
from .lua_analyzer import Finding, analyze_mod, write_fixed_copy
from .merge import apply_ops, diff_assets
from .report import AssetResult, PakResult, Report
from .tools import ToolError, Tools, marauder_cmd, run
from .ue4ss import FRAMEWORKS, UE4SS_BUNDLED, UE4SSInstall, detect, disable_dumper, list_mods, triage_log
from .util import err, head, log, ok, safe_name, sha1_file, warn

INDEX_VERSION = 2


@dataclass
class Ctx:
    ws: Workspace
    game: Game
    tools: Tools
    ue: UE4SSInstall


# ------------------------------------------------------------------ game index
@dataclass
class GameIndex:
    by_path: dict[str, tuple[str, int]]          # container path -> (content hash, package id)
    by_id: dict[int, str]                        # package id -> container path
    hash_ok: bool | None = None                  # does our CityHash reproduce this build's IDs?

    @classmethod
    def from_entries(cls, entries: list[P.PkgEntry]) -> "GameIndex":
        by_path = {e.path: (e.hash, e.pid) for e in entries}
        return cls(by_path, {e.pid: e.path for e in entries})

    def to_json(self) -> dict:
        return {"v": INDEX_VERSION, "packages": [[p, h, i] for p, (h, i) in self.by_path.items()]}

    @classmethod
    def from_json(cls, d: dict) -> "GameIndex | None":
        if d.get("v") != INDEX_VERSION:
            return None
        return cls.from_entries([P.PkgEntry(p, i, h) for p, h, i in d["packages"]])

    def hash_of(self, pid: int) -> str | None:
        p = self.by_id.get(pid)
        return self.by_path[p][0] if p else None

    def check_hash(self) -> bool:
        """Validate our CityHash port against real (name, id) pairs from this build."""
        if self.hash_ok is None:
            samples = []
            for path, (_h, pid) in self.by_path.items():
                name = P.package_name(path)
                if name:
                    samples.append((name, pid))
                if len(samples) >= 40:
                    break
            self.hash_ok = validated(samples)
        return self.hash_ok

    def package_names(self) -> set[str]:
        return {n.lower() for n in (P.package_name(p) for p in self.by_path) if n}


def game_index(ctx: Ctx, game: Game | None = None) -> GameIndex:
    game = game or ctx.game
    cache = ctx.ws.build_dir(game.build_id) / "index.json"
    if cache.exists():
        idx = GameIndex.from_json(json.loads(cache.read_text(encoding="utf-8")))
        if idx:
            return idx
    log(f"  Indexing the game's packages in {game.paks} (one time per build)...")
    idx = GameIndex.from_entries(P.list_packages(ctx.tools, game.paks, with_hash=True))
    cache.write_text(json.dumps(idx.to_json()), encoding="utf-8")
    return idx


def load_index(build_dir: Path) -> GameIndex | None:
    f = build_dir / "index.json"
    if not f.exists():
        return None
    return GameIndex.from_json(json.loads(f.read_text(encoding="utf-8")))


# ------------------------------------------------------------ mod packages
@dataclass
class ModPkg:
    src: str                 # path as written in the mod's container
    pid: int
    canon: str | None        # real container path the rebuilt package must use
    old_path: str | None     # same package in the old build (by ID)
    new_path: str | None     # same package in the new build (by ID)
    note: str = ""

    @property
    def label(self) -> str:
        return self.canon or self.src


def resolve_packages(entries: list[P.PkgEntry], old: GameIndex | None, new: GameIndex | None) -> list[ModPkg]:
    out = []
    hash_ok = (new.check_hash() if new else False) or (old.check_hash() if old else False)
    for e in entries:
        old_path = old.by_id.get(e.pid) if old else None
        new_path = new.by_id.get(e.pid) if new else None
        canon, note = new_path or old_path, ""
        if canon is None:
            cands = P.candidate_paths(e.path)
            if hash_ok:
                canon = next((c for c in cands if P.package_name(c) and package_id(P.package_name(c)) == e.pid), None)
                if canon is None:
                    note = "could not work out this package's real path from its ID"
            else:
                canon = cands[0]
                if canon != e.path:
                    note = f"path guessed as {canon} (checked after rebuilding)"
        out.append(ModPkg(e.path, e.pid, canon, old_path, new_path, note))
    return out


# ------------------------------------------------------------------ build data
def collect_dumps(ctx: Ctx, game: Game | None = None, ue: UE4SSInstall | None = None,
                  usmap: Path | None = None, jmap: Path | None = None,
                  strict: bool = True) -> tuple[Path | None, Path | None]:
    """Copy the build's .usmap/.jmap into its workspace folder and return those copies.
    Explicit files win. Otherwise the newest dumps in the install's ue4ss/Binaries folders are
    used; with strict=True only if they are newer than the game exe."""
    game = game or ctx.game
    ue = ue or (ctx.ue if game is ctx.game else detect(game))
    bd = ctx.ws.build_dir(game.build_id)
    exe_time = game.exe.stat().st_mtime if game.exe else 0
    # Win64\ue4ss too: the dumper's files stay there while Vortex has UE4SS itself undeployed
    dirs = list(dict.fromkeys(d for d in (ue.base, game.binaries / "ue4ss", game.binaries) if d and d.is_dir()))
    found: dict[str, Path | None] = {}
    for suffix, dest, explicit in ((".jmap", "reflection.jmap", jmap), (".usmap", "mappings.usmap", usmap)):
        target = bd / dest
        if explicit:
            explicit = Path(explicit)
            if not explicit.is_file():
                raise ToolError(f"{explicit} does not exist")
            if not target.exists() or not _same_file(explicit, target):
                shutil.copy2(explicit, target)
            found[suffix] = target
            continue
        src = newest_dump(dirs, suffix)
        if src:
            newer = src.stat().st_mtime >= exe_time
            if not newer and not strict:
                warn(f"{src.name} in {src.parent} is older than that build's exe; using it anyway (old game folder)")
            if (newer or not strict) and (not target.exists() or src.stat().st_mtime > target.stat().st_mtime):
                shutil.copy2(src, target)
        found[suffix] = target if target.exists() else None
    return found[".usmap"], found[".jmap"]


def _same_file(a: Path, b: Path) -> bool:
    return a.stat().st_size == b.stat().st_size and sha1_file(a) == sha1_file(b)


def same_as_new_build(ctx: Ctx, old_file: Path | None, dest_name: str) -> bool:
    """True if a dump found for the old build is byte-identical to the new build's dump."""
    if not old_file or not Path(old_file).is_file():
        return False
    new_file = ctx.ws.build_dir(ctx.game.build_id) / dest_name
    return new_file.is_file() and _same_file(Path(old_file), new_file)


def marauder_usmap(ctx: Ctx, game: Game) -> Path | None:
    mc = marauder_cmd()
    if not mc:
        return None
    dest = ctx.ws.build_dir(game.build_id) / "mappings.usmap"
    log(f"  Building mappings for {game.root} with marauder (can take several minutes)...")
    run(mc + ["generate", str(game.root), "-o", str(dest)], timeout=7200)
    return dest if dest.exists() else None


def mapping_name(ctx: Ctx, build_id: str, usmap: Path) -> str:
    return ctx.tools.install_mappings(usmap, f"RSDW_{safe_name(build_id)}")


def _batches(items: list, n: int = 40):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def extract_base(ctx: Ctx, game: Game, paths: list[str], out_dir: Path) -> None:
    for chunk in _batches(sorted(set(paths))):
        P.to_legacy(ctx.tools, game.paks, out_dir, filters=chunk)


def extract_mod(ctx: Ctx, game: Game, mod: P.ModPak, src_paths: list[str], out_dir: Path) -> None:
    """Extract a mod's packages, resolving its imports against `game` (ideally the build it was made for)."""
    stage = game.root / "dwmu_stage"
    try:
        P.stage_with_base(game.paks, mod.files, stage)
        for chunk in _batches(sorted(set(src_paths))):
            P.to_legacy(ctx.tools, stage, out_dir, filters=chunk)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _asset_file(legacy_root: Path, pkg: str) -> Path | None:
    for f in P.legacy_files(legacy_root, pkg):
        if f.suffix.lower() in (".uasset", ".umap"):
            return f
    return None


# ------------------------------------------------------------- old build data
def record_old_build(ctx: Ctx, game: Game, mapping: str, mods: list[P.ModPak], bd: Path,
                     keep_copies: bool) -> dict:
    """For each pak mod: list its packages and extract them against `game`; then convert the
    game assets those mods replace to JSON. Results are cached in the build folder."""
    idx = game_index(ctx, game)
    info: dict[str, dict] = {}
    needed: set[str] = set()
    for m in mods:
        if not m.is_iostore:
            warn(f"{m.name}: legacy .pak without .utoc; skipped")
            continue
        sub = Path(safe_name(m.rel_folder)) / m.name
        files = m.files
        if keep_copies:
            keep = bd / "mods" / sub
            keep.mkdir(parents=True, exist_ok=True)
            for f in m.files:
                shutil.copy2(f, keep / f.name)
            files = sorted(keep.iterdir())
        entries = P.list_packages(ctx.tools, m.utoc)
        legacy = bd / "mods_legacy" / sub
        stamp = legacy / ".dwmu-source"
        sig = sha1_file(m.utoc)
        if not stamp.exists() or stamp.read_text() != sig:
            shutil.rmtree(legacy, ignore_errors=True)
            extract_mod(ctx, game, P.ModPak(m.name, m.folder, files, m.rel_folder), [e.path for e in entries], legacy)
            legacy.mkdir(parents=True, exist_ok=True)
            stamp.write_text(sig)
        info[m.key] = {"rel_folder": m.rel_folder, "files": [f.name for f in m.files], "kept": str(files[0].parent),
                        "packages": [[e.path, e.pid] for e in entries], "legacy": str(legacy)}
        replaced = [idx.by_id[e.pid] for e in entries if e.pid in idx.by_id]
        needed.update(replaced)
        ok(f"{m.name}: {len(entries)} packages ({len(replaced)} replace game assets)")
    jdir = bd / "base_json"
    todo = sorted(p for p in needed if not (jdir / (p + ".json")).exists())
    if todo:
        log(f"  Extracting {len(todo)} game assets those mods replace...")
        legacy = bd / "base_legacy"
        extract_base(ctx, game, todo, legacy)
        failed = 0
        for pkg in todo:
            a = _asset_file(legacy, pkg)
            if not a:
                failed += 1
                continue
            try:
                UA.to_json(ctx.tools, a, jdir / (pkg + ".json"), mapping)
            except ToolError as e:
                failed += 1
                warn(str(e))
        if failed:
            warn(f"{failed} game assets could not be converted; those mods fall back to two-way merges")
    return info


def snapshot(ctx: Ctx, game: Game | None = None, usmap: Path | None = None, jmap: Path | None = None,
             mods: list[P.ModPak] | None = None) -> Path:
    """Record the installed build while its mods work."""
    game = game or ctx.game
    head(f"Snapshot of build {game.build_id}")
    bd = ctx.ws.build_dir(game.build_id)
    usmap, jmap = collect_dumps(ctx, game, None, usmap, jmap)
    if usmap is None:
        usmap = marauder_usmap(ctx, game)
    if usmap is None:
        raise ToolError("No mappings for this build yet. Run `dwmu dump`, start the game, load a world, wait for "
                        "'[DWMU_Dumper] DONE' in the UE4SS console, quit, then run this again. "
                        "(Or pass --usmap <file>, or pip install marauder.)")
    mname = mapping_name(ctx, game.build_id, usmap)
    mods = mods if mods is not None else P.find_pak_mods(game.paks)
    snap = {"build_id": game.build_id, "created": time.time(), "mapping_name": mname, "source": str(game.root),
            "usmap": str(usmap), "jmap": str(jmap) if jmap else None,
            "mods": record_old_build(ctx, game, mname, mods, bd, keep_copies=True)}
    (bd / "snapshot.json").write_text(json.dumps(snap, indent=2), encoding="utf-8")
    ok(f"Snapshot saved: {bd}")
    return bd


def prepare_old_game(ctx: Ctx, old: Game, mods: list[P.ModPak], usmap: Path | None = None,
                     jmap: Path | None = None) -> dict:
    """Build snapshot-equivalent data straight from an old game folder."""
    head(f"Old build: {old.root} (build {old.build_id})")
    if old.build_id == ctx.game.build_id or old.root.resolve() == ctx.game.root.resolve():
        raise ToolError("The old and new game folders are the same build. Point --old-game-dir at the copy of "
                        "the version your mods were made for.")
    bd = ctx.ws.build_dir(old.build_id)
    old_ue = detect(old)
    explicit_usmap = usmap
    usmap, jmap = collect_dumps(ctx, old, old_ue, usmap, jmap, strict=False)
    if same_as_new_build(ctx, jmap, "reflection.jmap"):
        warn("The old folder's .jmap is identical to the new build's (it came from 1.1); ignoring it.")
        jmap.unlink()
        jmap = None
    if same_as_new_build(ctx, usmap, "mappings.usmap"):
        src = explicit_usmap or newest_dump([d for d in (old_ue.base, old.binaries) if d], ".usmap")
        usmap.unlink()
        raise ToolError(
            f"The old build's mappings file is byte-identical to the new build's:\n  {src}\n"
            "It was dumped from the updated game (or copied from it), so it cannot read mods made for the old version. "
            "Move that file out of the old folder, then either pass --old-usmap with a real dump from the old version, "
            "or `pip install marauder` and dwmu builds one from the old folder's files.")
    if usmap is None:
        usmap = marauder_usmap(ctx, old)
    if usmap is None:
        raise ToolError(
            f"No mappings for the old build. Give one of:\n"
            f"  --old-usmap <file>   a Mappings.usmap dumped from that version (UE4SS Dumpers tab or DWMU_Dumper)\n"
            f"  a Mappings.usmap inside {old_ue.base or old.binaries}\n"
            f"  pip install marauder  (dwmu then builds one from the old folder's files)")
    ok(f"mappings: {usmap}")
    (ok if jmap else warn)(f"reflection dump: {jmap or 'none - Lua mods get missing-name checks but no rename suggestions'}")
    mname = mapping_name(ctx, old.build_id, usmap)
    snap = {"build_id": old.build_id, "created": time.time(), "mapping_name": mname, "source": str(old.root),
            "usmap": str(usmap), "jmap": str(jmap) if jmap else None,
            "mods": record_old_build(ctx, old, mname, mods, bd, keep_copies=False)}
    (bd / "snapshot.json").write_text(json.dumps(snap, indent=2), encoding="utf-8")
    snap["dir"] = str(bd)
    snap["index"] = game_index(ctx, old)
    return snap


def load_snapshot(ws: Workspace, build_id: str | None, exclude: str) -> dict | None:
    snaps = [p for p in ws.snapshots() if p.name != exclude]
    if build_id:
        snaps = [p for p in snaps if p.name == build_id]
    if not snaps:
        return None
    d = snaps[-1]
    s = json.loads((d / "snapshot.json").read_text(encoding="utf-8"))
    s["dir"] = str(d)
    s["index"] = load_index(d)
    return s


def _has_user_mods(game: Game, ue: UE4SSInstall) -> bool:
    if P.find_pak_mods(game.paks):
        return True
    return any(m.name not in UE4SS_BUNDLED | FRAMEWORKS and m.kind != "empty" for m in list_mods(ue))


# ---------------------------------------------------------------------- update
def update(ctx: Ctx, from_build: str | None = None, allow_replace: bool = False, two_way: bool = True,
           emit_runeschema: bool = False, only: list[str] | None = None, old_game: Game | None = None,
           usmap: Path | None = None, jmap: Path | None = None, old_usmap: Path | None = None,
           old_jmap: Path | None = None, mods_from: str = "auto", partial: bool = False,
           vortex_staging: Path | None = None, keep_old_values: bool = False) -> Path:
    g = ctx.game
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = ctx.ws.output / stamp
    rep = Report(f"Dragonwilds mod update - {time.strftime('%Y-%m-%d %H:%M')}")
    rep.facts.append(("New game folder", f"{g.root} (build {g.build_id})"))
    vx = VX.detect(g, ctx.ue)
    if vx.active:
        rep.facts.append(("Mod manager", f"Vortex manages this game ({len(vx.managed)} deployed files)"))

    # ---- setup checks (on the new install)
    head("Checking UE4SS")
    if ctx.ue.layout == "none":
        rep.checks.append(("fail", "UE4SS is not installed in the new game folder. Install UE4SS 4.0+ ('UE4SS for RSDragonwilds')."))
    else:
        v = ctx.ue.version_str or "unknown (no UE4SS.log yet: start the game once)"
        lvl = "ok" if ctx.ue.version and ctx.ue.version[0] >= 4 else "fail"
        rep.checks.append((lvl, f"UE4SS version {v} ({ctx.ue.layout} layout)" +
                           ("" if lvl == "ok" else ": mods updated for game 1.1 'Luminance' need UE4SS 4.0 or newer")))
    for p in ctx.ue.problems:
        rep.checks.append(("fail", p))
    for lvl, t in rep.checks:
        (ok if lvl == "ok" else err)(t)

    new_usmap, new_jmap = collect_dumps(ctx, g, ctx.ue, usmap, jmap)
    if new_usmap and new_jmap and disable_dumper(ctx.ue):
        log("  DWMU_Dumper turned off: this game version's dumps are saved, so it no longer needs to run at every "
            "launch. After the next game update, `dwmu dump` turns it back on.")
    if new_usmap is None:
        new_usmap = marauder_usmap(ctx, g)
    jm_new = JMapIndex.build(new_jmap) if new_jmap else None
    if not new_jmap:
        rep.checks.append(("warn", "No reflection dump (.jmap) for the new build: Lua mods were only checked for missing files "
                                   "and crash patterns. Run `dwmu dump` and load into the game once (or pass --jmap)."))
    new_idx = game_index(ctx)

    # ---- where the old build and the mods come from
    if mods_from == "vortex" and vortex_staging is None:
        raise ToolError("Vortex's staging folder was not found. Set it with:  dwmu paths --vortex-staging "
                        "\"%APPDATA%\\Vortex\\runescapedragonwilds\\mods\"")
    staged: list[VX.StagedMod] | None = None
    if vortex_staging is not None and mods_from in ("auto", "vortex"):
        head(f"Vortex staging folder: {vortex_staging}")
        staged = _select_staged(ctx, rep, vortex_staging, vx, old_game, only)
    source_game, source_ue = g, ctx.ue
    if old_game is not None:
        old_ue = detect(old_game)
        if staged is not None:
            mods_for_old = [m for sm in staged for m in sm.paks]
        else:
            if mods_from == "old" or (mods_from == "auto" and _has_user_mods(old_game, old_ue)):
                source_game, source_ue = old_game, old_ue
            mods_for_old = P.find_pak_mods(source_game.paks)
            if only:
                mods_for_old = [m for m in mods_for_old if m.name in only]
        snap = prepare_old_game(ctx, old_game, mods_for_old, old_usmap, old_jmap)
        rep.facts.append(("Old game folder", f"{old_game.root} (build {old_game.build_id})"))
    else:
        snap = load_snapshot(ctx.ws, from_build, exclude=g.build_id)
        if snap:
            rep.facts.append(("Compared against", f"snapshot of build {snap['build_id']} ({snap.get('source', '')})"))
        else:
            rep.facts.append(("Compared against", "nothing (no snapshot and no --old-game-dir). Pak mods use two-way merges."))
    rep.facts.append(("Mods taken from", f"Vortex staging folder {vortex_staging}" if staged is not None else str(source_game.root)))
    old_idx: GameIndex | None = snap.get("index") if snap else None
    jm_old = JMapIndex.build(Path(snap["jmap"])) if snap and snap.get("jmap") and Path(snap["jmap"]).exists() else None
    from_old_install = source_game is not g

    if staged is not None:
        _update_lua_staged(ctx, rep, out, staged, jm_new, jm_old, new_idx)
    else:
        _update_lua(ctx, rep, out, source_ue, from_old_install, jm_new, jm_old, new_idx, only)

    # ---- pak mods
    head("Rebuilding pak mods")
    mods = [m for sm in staged for m in sm.paks] if staged is not None else P.find_pak_mods(source_game.paks)
    pre_legacy: dict[str, Path] = {}
    if snap:
        for name, info in snap.get("mods", {}).items():
            if info.get("legacy") and Path(info["legacy"]).is_dir():
                pre_legacy[name] = Path(info["legacy"])
        if old_game is None and staged is None:   # snapshot: prefer the copies saved while the mods still worked
            installed = {m.name for m in mods}
            for name, info in snap.get("mods", {}).items():
                kept = Path(info["kept"])
                if kept.is_dir():
                    mods = [m for m in mods if m.name != name]
                    mods.append(P.ModPak(name, kept, sorted(p for p in kept.iterdir() if p.is_file()), info["rel_folder"]))
                    if name not in installed:
                        log(f"  {name}: using the copy saved in the snapshot (not currently installed)")
    if only and staged is None:
        mods = [m for m in mods if m.name in only]
    if from_old_install:
        exe_time = g.exe.stat().st_mtime if g.exe else 0
        newer_here = {m.name: m for m in P.find_pak_mods(g.paks) if m.newest >= exe_time}
        for m in list(mods):
            if m.name in newer_here:
                mods.remove(m)
                note = (f"{m.name}: a copy installed after the update is already in the new game folder "
                        f"({newer_here[m.name].rel_folder}); kept that one, the old version was not rebuilt")
                rep.checks.append(("warn", note))
                warn(note)
    if mods and not new_usmap:
        rep.checks.append(("fail", "No mappings (.usmap) for the new build, so pak mods cannot be read. Run `dwmu dump`, "
                                   "load into a world, then run `dwmu update` again (or pass --usmap)."))
        err("No .usmap for the new build: run `dwmu dump` first, or pass --usmap.")
    elif mods:
        new_map = mapping_name(ctx, g.build_id, new_usmap)
        old_map = None
        if snap and snap.get("usmap") and Path(snap["usmap"]).exists():
            old_map = mapping_name(ctx, snap["build_id"], Path(snap["usmap"]))
        owners: dict[int, list[str]] = {}
        labels: dict[int, str] = {}
        for m in mods:
            label = f"{m.staged} / {m.name}" if m.staged else m.name
            dest = out / "staging" / m.staged / m.staged_rel if m.staged else None
            try:
                pr, pkgs = update_pak_mod(ctx, m, snap, old_idx, new_idx, old_map, new_map, jm_new, out,
                                          allow_replace, two_way, emit_runeschema,
                                          pre_legacy.get(m.key), old_game or g, partial, dest, keep_old_values)
                pr.name = label
                pr.rel_folder = m.rel_folder
                for mp in pkgs:
                    owners.setdefault(mp.pid, []).append(label)
                    labels[mp.pid] = mp.label
            except (ToolError, OSError) as e:
                pr = PakResult(label, "failed", str(e))
            rep.paks.append(pr)
            show = ok if pr.status in ("ok-as-is", "rebuilt") else warn if pr.status == "rebuilt-partial" else err
            show(f"{label}: {pr.status} {pr.detail[:200]}")
            if pr.status == "ok-as-is" and from_old_install:
                dest = out / "paks" / m.rel_folder
                dest.mkdir(parents=True, exist_ok=True)
                for f in m.files:
                    shutil.copy2(f, dest / f.name)
                pr.outputs = [str(dest / f.name) for f in m.files]
        for pid, names in owners.items():
            if len(names) > 1:
                note = (f"{' and '.join(sorted(set(names)))} all replace {labels[pid]}; only one can take effect in game "
                        "(the one that loads last, usually the name that sorts last). Keep one of them.")
                rep.checks.append(("warn", note))
                warn(note)

    if staged is not None:
        _summarize_staged(rep, out, staged, vx)
        rep.next_steps = _staging_steps(out, rep, staged, vx)
    elif vx.active:
        archives = _write_archives(out, rep)
        old_versions = {VX.display_name(p.rel_folder, p.name) for p in rep.paks if p.status in ("rebuilt", "rebuilt-partial")}
        if (out / "ue4ss_mods").is_dir():
            old_versions |= {d.name for d in (out / "ue4ss_mods").iterdir() if d.is_dir()}
        old_versions = sorted(old_versions)
        rep.next_steps = [
            f"Read this report. Vortex manages your mods, so install through Vortex instead of copying files: {len(archives)} zip(s) are in \"{out / 'vortex'}\".",
            "In Vortex, disable (don't remove yet) the old versions of: " + (", ".join(old_versions) or "nothing") + ".",
            "Drag the zips onto Vortex's Mods page, enable them, and click Deploy.",
            "On the Load Order pages, move each rebuilt mod to where its old version was.",
            "Mods marked ok-as-is need nothing: keep them enabled in Vortex.",
            f"Optional: `dwmu apply \"{out}\"` only installs things Vortex doesn't manage; it never touches Vortex's files.",
            "Start the game and check UE4SS.log; once everything works, remove the old versions in Vortex and run  dwmu snapshot.",
        ]
    else:
        _write_archives(out, rep)
        rep.next_steps = [
            f"Read this report, then install the results with:  dwmu apply \"{out}\"  (anything it replaces is backed up first). "
            f"The same results are also in \"{out / 'vortex'}\" as zips for a mod manager.",
            "Start the game and check UE4SS.log for errors.",
            "Once everything works, run  dwmu snapshot  so the next game update can be merged three-way.",
        ]
    out.mkdir(parents=True, exist_ok=True)
    rep.write(out)
    (out / "run.json").write_text(json.dumps({"build_id": g.build_id, "created": time.time(),
                                              "old": snap.get("build_id") if snap else None,
                                              "staging": str(vortex_staging) if staged is not None else None}),
                                  encoding="utf-8")
    head("Done")
    log(f"  Report: {out / 'report.html'}")
    log(f"  Output: {out}")
    return out


# ------------------------------------------------------------ Vortex staging
def _matches(only: list[str], sm: VX.StagedMod) -> bool:
    names = {m.name.lower() for m in sm.paks} | {d.name.lower() for d in sm.lua}
    return any(o.lower() in names or o.lower() in sm.name.lower() for o in only)


def _select_staged(ctx: Ctx, rep: Report, staging: Path, vx: VX.VortexState, old_game: Game | None,
                   only: list[str] | None) -> list[VX.StagedMod]:
    g = ctx.game
    state = VX.load_state(ctx.ws.root)
    exe_time = g.exe.stat().st_mtime if g.exe else 0
    deployed = VX.deployed_mods(vx) | VX.recorded_sources(VX.read_records(VX.record_folders(g, ctx.ue, staging)))
    picked: list[VX.StagedMod] = []
    found = VX.scan_staging(staging)
    for lvl, msg in VX.ue4ss_check(found, deployed):
        rep.checks.append((lvl, msg))
        {"ok": ok, "warn": warn}.get(lvl, err)(msg)
    for sm in found:
        if only and not _matches(only, sm):
            continue
        built = VX.patched_for(state, sm)
        reason = sm.skip
        if not reason and not only and sm.uploaded and exe_time and sm.uploaded >= exe_time:
            day = time.strftime("%Y-%m-%d", time.localtime(sm.uploaded))
            reason = (f"uploaded to Nexus on {day}, after your game update, so it is probably already made for this "
                      f"version; left alone (`--only \"{sm.name}\"` patches it anyway)")
        if reason:
            rep.staged.append((sm.name, f"skipped: {reason}"))
            if built or (sm.name in state and state[sm.name].get("files")):
                msg = (f"'{sm.name}' should not have been patched ({reason.split(';')[0].split(' (')[0]}), but an earlier "
                       f"dwmu run changed its files. Put the originals back with:  dwmu restore --only \"{sm.name}\"")
                rep.checks.append(("fail", msg))
                err(msg)
            continue
        if built == g.build_id:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(state[sm.name].get("time", 0)))
            rep.staged.append((sm.name, f"already patched by dwmu for this game version ({when}); nothing to do"))
            continue
        has_base = (old_game and old_game.build_id == built) or (ctx.ws.root / "builds" / built / "snapshot.json").exists() if built else True
        if built and not has_base:
            rep.staged.append((sm.name, f"patched by dwmu for build {built}. To update it again, run `dwmu snapshot` "
                                        "while that version still works, or set the old game folder to a copy of it."))
            continue
        if sm.name in deployed:
            log(f"  {sm.name}: enabled in Vortex (its game copy is updated along with the staging copy)")
        picked.append(sm)
    ok(f"{len(picked)} Vortex mods to check" + (f" ({len(rep.staged)} skipped, see the report)" if rep.staged else ""))
    return picked


def _update_lua_staged(ctx: Ctx, rep: Report, out: Path, staged: list[VX.StagedMod], jm_new: JMapIndex | None,
                       jm_old: JMapIndex | None, new_idx: GameIndex) -> None:
    head("Checking UE4SS mods")
    pkgset = new_idx.package_names()
    tri = triage_log(ctx.ue.log_file) if ctx.ue.log_file else None
    for sm in staged:
        for d in sm.lua:
            if d.name in UE4SS_BUNDLED | FRAMEWORKS:
                rep.checks.append(("warn", f"{sm.name}: {d.name} is a framework; install its release for the new game "
                                           "version through Vortex instead of patching it"))
                continue
            r = analyze_mod(d, jm_new, jm_old, ctx.ue.shared_dir, pkgset)
            if tri and d.name in tri.errors:
                for line in tri.errors[d.name]:
                    r.findings.append(Finding("error", "UE4SS.log", 0, line))
            if (d / "dlls" / "main.dll").exists():
                r.findings.insert(0, Finding("warning", "dlls/main.dll", 0, "C++ part: dwmu can't patch it; if it "
                                             "crashes on the new version, get a build for UE4SS 4 from its author"))
            rel = d.parent.relative_to(sm.path) if d.parent != sm.path else Path()
            write_fixed_copy(r, out / "staging" / sm.name / rel)
            r.name = f"{sm.name} / {d.name}"
            rep.lua.append(r)
            msg = f"{r.name}: {r.errors} errors, {r.warnings} warnings" + (f", {r.fixes_applied} auto-fixes" if r.fixes_applied else "")
            (err if r.errors else warn if r.warnings else ok)(msg)


def _staged_changes(out_mod: Path, staged_mod: Path) -> list[Path]:
    """Files in an output mod folder that differ from (or are missing in) the staging copy, relative paths."""
    if not out_mod.is_dir():
        return []
    rels = []
    for f in sorted(out_mod.rglob("*")):
        if f.is_file():
            t = staged_mod / f.relative_to(out_mod)
            if not t.is_file() or sha1_file(t) != sha1_file(f):
                rels.append(f.relative_to(out_mod))
    return rels


def _summarize_staged(rep: Report, out: Path, staged: list[VX.StagedMod], vx: VX.VortexState) -> None:
    deployed = VX.deployed_mods(vx)
    by_mod: dict[str, list[PakResult]] = {}
    for p in rep.paks:
        by_mod.setdefault(p.name.split(" / ", 1)[0], []).append(p)
    for sm in staged:
        changes = _staged_changes(out / "staging" / sm.name, sm.path)
        paks = by_mod.get(sm.name, [])
        stuck = [p.name.split(" / ", 1)[1] for p in paks if p.status in ("needs-author", "failed", "skipped")]
        if changes:
            text = f"patched: {len(changes)} file(s) ready to write"
            if any(p.status == "rebuilt-partial" for p in paks):
                text += " (partial build: some assets keep the game's version)"
        elif stuck:
            text = "not patched"
        else:
            text = "works as is; nothing to change"
        if stuck:
            text += f"; {', '.join(stuck)} needs the mod author (see Pak mods)"
        lua_left = sum(1 for r in rep.lua if r.name.startswith(sm.name + " / ")
                       for f in r.findings if f.severity == "error" and not f.fix)
        if lua_left:
            text += f"; {lua_left} Lua problem(s) dwmu can't fix automatically (see UE4SS Lua mods)"
        if changes and sm.name in deployed:
            text += " (enabled in Vortex: the game copy changes with it)"
        rep.staged.append((sm.name, text))


def _staging_steps(out: Path, rep: Report, staged: list[VX.StagedMod], vx: VX.VortexState) -> list[str]:
    ready = [sm.name for sm in staged if _staged_changes(out / "staging" / sm.name, sm.path)]
    if not ready:
        return ["Nothing to write: see the Vortex staging folder section for each mod.",
                "Mods marked 'works as is' can be enabled in Vortex as they are."]
    steps = [f"Read this report. {len(ready)} Vortex mod(s) have patched files ready.",
             "Close the game, then write the patched files into Vortex's staging folder:  "
             f"dwmu apply \"{out}\"  (the originals are backed up first; `dwmu restore` puts them back). "
             "Mods that are already enabled get patched too: dwmu writes into the existing files, so Vortex's links "
             "into the game stay intact.",
             "In Vortex, enable the mods you want (patched ones and ones marked 'works as is') and click Deploy.",
              "Leave mods that need their author disabled (or try `dwmu update --partial`).",
              "Start the game and check UE4SS.log for errors."]
    return steps


def _write_archives(out: Path, rep: Report) -> list[Path]:
    tag = "dwmu " + time.strftime("%Y-%m-%d")
    made = []
    for p in rep.paks:
        if p.status in ("rebuilt", "rebuilt-partial") and p.outputs:
            made.append(VX.pak_archive([Path(o) for o in p.outputs], getattr(p, "rel_folder", "~mods"), p.name,
                                       out / "vortex", tag))
    lua_dir = out / "ue4ss_mods"
    if lua_dir.is_dir():
        for d in sorted(lua_dir.iterdir()):
            if d.is_dir():
                made.append(VX.lua_archive(d, out / "vortex", tag))
    return made


def _update_lua(ctx: Ctx, rep: Report, out: Path, source_ue: UE4SSInstall, from_old_install: bool,
                jm_new: JMapIndex | None, jm_old: JMapIndex | None, new_idx: GameIndex, only: list[str] | None) -> None:
    head("Checking UE4SS mods")
    pkgset = new_idx.package_names()
    tri = triage_log(ctx.ue.log_file) if ctx.ue.log_file else None
    here = {m.name: m for m in list_mods(ctx.ue) if m.kind != "empty"}
    candidates = list(list_mods(source_ue))
    if from_old_install:   # also check mods that only exist in the new folder
        names = {m.name for m in candidates}
        candidates += [m for m in here.values() if m.name not in names]
    left_out = []
    for m in candidates:
        if m.name in UE4SS_BUNDLED or (m.kind == "empty" and not m.enabled):
            continue
        if only and m.name not in only:
            continue
        in_new = m.name in here
        if m.name in FRAMEWORKS:
            if from_old_install and not in_new:
                left_out.append(f"{m.name}: framework; install its release for the new game build instead of copying the old one")
            continue
        use = here[m.name] if (from_old_install and in_new) else m       # never replace a newer copy with the old one
        r = analyze_mod(use.path, jm_new, jm_old, ctx.ue.shared_dir, pkgset)
        if from_old_install and in_new and use is not m:
            r.findings.insert(0, Finding("info", "", 0, "already installed in the new game folder; checked that copy, the old one was not copied"))
        if tri and m.name in tri.errors and (in_new or not from_old_install):
            for line in tri.errors[m.name]:
                r.findings.append(Finding("error", "UE4SS.log", 0, line))
        if not use.enabled:
            r.findings.insert(0, Finding("info", "mods.txt", 0, "disabled in mods.txt / no enabled.txt"))
        write_fixed_copy(r, out / "ue4ss_mods")
        if from_old_install and not in_new:
            unresolved = [f for f in r.findings if f.severity == "error" and not f.fix]
            if m.kind in ("cpp", "lua+cpp"):
                left_out.append(f"{m.name}: has a C++ part (dlls/main.dll); get a build for UE4SS 4 from its author. Not copied")
                _drop_copy(r)
            elif unresolved:
                left_out.append(f"{m.name}: {len(unresolved)} problem(s) without an automatic fix (see its section); not copied")
                _drop_copy(r)
            elif not r.fixed_copy:
                shutil.copytree(m.path, out / "ue4ss_mods" / m.name, dirs_exist_ok=True)
        rep.lua.append(r)
        msg = f"{m.name}: {r.errors} errors, {r.warnings} warnings" + (f", {r.fixes_applied} auto-fixes" if r.fixes_applied else "")
        (err if r.errors else warn if r.warnings else ok)(msg)
    if from_old_install:
        rs_mods = source_ue.mods_dir / "RuneSchema" / "mods" if source_ue.mods_dir else None
        if rs_mods and rs_mods.is_dir():
            names = sorted(d.name for d in rs_mods.iterdir() if d.is_dir())
            missing = [n for n in names if not (ctx.ue.mods_dir and (ctx.ue.mods_dir / "RuneSchema" / "mods" / n).exists())]
            if missing:
                left_out.append("RuneSchema content mods only in the old folder (copy by hand once RuneSchema for the "
                                "new build is installed): " + ", ".join(missing))
    for line in left_out:
        rep.checks.append(("warn", line))
        warn(line)


def _drop_copy(r) -> None:
    if r.fixed_copy:
        shutil.rmtree(r.fixed_copy, ignore_errors=True)
        r.fixed_copy = None


def update_pak_mod(ctx: Ctx, mod: P.ModPak, snap: dict | None, old_idx: GameIndex | None, new_idx: GameIndex,
                   old_map: str | None, new_map: str, jm_new: JMapIndex | None, out: Path, allow_replace: bool,
                   two_way: bool, emit_runeschema: bool, pre_legacy: Path | None = None,
                   extract_against: Game | None = None, partial: bool = False,
                   dest_dir: Path | None = None, keep_old_values: bool = False) -> tuple[PakResult, list[ModPkg]]:
    g = ctx.game
    if not mod.is_iostore:
        return PakResult(mod.name, "skipped", "legacy .pak without .utoc: not handled (Dragonwilds mods are IoStore sets)"), []
    pr = PakResult(mod.name, "rebuilt")
    work = ctx.ws.root / "work" / safe_name(mod.name)
    shutil.rmtree(work, ignore_errors=True)
    pkgs = resolve_packages(P.list_packages(ctx.tools, mod.utoc), old_idx, new_idx)
    plan: dict[int, str] = {}
    for mp in pkgs:
        if mp.canon is None:
            plan[mp.pid] = "unresolved"
        elif mp.new_path is None and mp.old_path is None:
            plan[mp.pid] = "new"
        elif old_idx and mp.new_path and mp.old_path and old_idx.hash_of(mp.pid) == new_idx.hash_of(mp.pid):
            plan[mp.pid] = "unchanged-base"
        elif mp.new_path:
            plan[mp.pid] = "merge"
        else:
            plan[mp.pid] = "base-removed"

    if all(v == "unchanged-base" for v in plan.values()):
        pr.status = "ok-as-is"
        pr.detail = "the update did not change any asset this mod replaces; it should still work."
        pr.assets = [AssetResult(mp.label, "unchanged-base") for mp in pkgs]
        return pr, pkgs

    base_legacy, out_legacy = work / "base_legacy", work / "out_legacy"
    if pre_legacy is not None:
        mod_legacy = pre_legacy
    else:
        mod_legacy = work / "mod_legacy"
        log(f"  {mod.name}: extracting {len(pkgs)} packages...")
        extract_mod(ctx, extract_against or g, mod, [mp.src for mp in pkgs], mod_legacy)
    merge_paths = [mp.new_path for mp in pkgs if plan[mp.pid] == "merge"]
    if merge_paths:
        extract_base(ctx, g, merge_paths, base_legacy)
    rs_entries = []
    blocked = False
    for mp in pkgs:
        try:
            ar, rs = _process_asset(ctx, mp, plan[mp.pid], mod_legacy, base_legacy, out_legacy, work, snap,
                                    old_map, new_map, jm_new, allow_replace, two_way, emit_runeschema, keep_old_values)
        except (ToolError, OSError) as e:
            ar, rs = AssetResult(mp.label, "failed", str(e)), None
        if mp.note:
            ar.notes.insert(0, mp.note)
        if rs:
            rs_entries.append(rs)
        if ar.status in ("failed", "blocked"):
            blocked = True
        pr.assets.append(ar)

    expected = {mp.pid for mp in pkgs}
    left_out: list[str] = []
    if blocked:
        good = [mp for mp, ar in zip(pkgs, pr.assets) if ar.status not in ("failed", "blocked")]
        if not partial or not good:
            pr.status = "needs-author"
            pr.detail = ("at least one asset could not be updated automatically; the mod was not rebuilt (see assets below)."
                         + ("" if partial else " `--partial` would build it without those assets."))
            return pr, pkgs
        expected = {mp.pid for mp in good}
        left_out = [ar.package for ar in pr.assets if ar.status in ("failed", "blocked")]
    utoc = (dest_dir or out / "paks" / mod.rel_folder) / f"{mod.name}.utoc"
    made = P.to_zen(ctx.tools, out_legacy, utoc)
    # The rebuilt container must contain exactly the packages the original did (same IDs),
    # or it would no longer override the same game assets.
    rebuilt = {e.pid for e in P.list_packages(ctx.tools, utoc)}
    if rebuilt != expected:
        for p in made:
            p.unlink(missing_ok=True)
        wrong = [mp.label for mp in pkgs if mp.pid not in rebuilt]
        pr.status = "failed"
        pr.detail = (f"the rebuilt container's package IDs don't match the original ({len(wrong)} of {len(pkgs)} differ: "
                     f"{', '.join(wrong[:5])}); nothing was written for this mod.")
        return pr, pkgs
    pr.outputs = [str(p) for p in made]
    pr.detail = f"from {len(pkgs)} packages"
    if left_out:
        pr.status = "rebuilt-partial"
        pr.detail = (f"built without {len(left_out)} asset(s) that could not be updated; the game's own version of those is used: "
                     + ", ".join(Path(x).name for x in left_out))
    if emit_runeschema and rs_entries:
        d = RS.write_mod(out / "runeschema", safe_name(mod.name.removesuffix("_P")), rs_entries)
        if d:
            pr.runeschema = str(d)
    return pr, pkgs


def _process_asset(ctx: Ctx, mp: ModPkg, status: str, mod_legacy: Path, base_legacy: Path, out_legacy: Path,
                   work: Path, snap: dict | None, old_map: str | None, new_map: str, jm_new: JMapIndex | None,
                   allow_replace: bool, two_way: bool, emit_runeschema: bool, keep_old_values: bool = False):
    if status == "unresolved":
        return AssetResult(mp.label, "failed", "could not determine the package's real path, so it can't be rebuilt safely"), None
    files = P.legacy_files(mod_legacy, mp.src)
    asset = _asset_file(mod_legacy, mp.src)
    dest = out_legacy / mp.canon
    if not asset:
        return AssetResult(mp.label, "failed", "retoc did not extract this package from the mod"), None
    jdir = work / "json"
    if status == "unchanged-base":
        _copy_renamed(files, mp.src, dest)
        return AssetResult(mp.label, "unchanged-base", "copied as-is"), None
    if status in ("new", "base-removed"):
        what = "mod-only asset" if status == "new" else "asset the update removed from the game"
        if old_map:
            j = UA.to_json(ctx.tools, asset, jdir / (mp.canon + ".mod.json"), old_map)
            UA.from_json(ctx.tools, j, dest.with_suffix(asset.suffix), new_map)
            _copy_renamed([f for f in files if f.suffix.lower() not in (".uasset", ".umap", ".uexp")], mp.src, dest)
            return AssetResult(mp.label, "migrated", f"{what} re-saved with the new property layouts"), None
        _copy_renamed(files, mp.src, dest)
        return AssetResult(mp.label, "copied", f"{what} copied as-is (no old mappings to re-save it with)"), None

    # ---- merge
    ar = AssetResult(mp.label, "merged")
    read_map = old_map or new_map
    try:
        mod_doc = AssetDoc.load(UA.to_json(ctx.tools, asset, jdir / (mp.canon + ".mod.json"), read_map), "mod")
    except ToolError as e:
        ar.status, ar.detail = "failed", (f"cannot read the mod's asset: {e}" + (
            "" if old_map else " - it was cooked for an older build; point --old-game-dir at that version or pass --old-usmap"))
        return ar, None
    nasset = _asset_file(base_legacy, mp.new_path)
    if not nasset:
        ar.status, ar.detail = "failed", "could not extract the updated game asset"
        return ar, None
    new_doc = AssetDoc.load(UA.to_json(ctx.tools, nasset, jdir / (mp.canon + ".new.json"), new_map), "new")
    old_doc = None
    if snap and mp.old_path:
        oj = Path(snap["dir"]) / "base_json" / (mp.old_path + ".json")
        if oj.exists():
            old_doc = AssetDoc.load(oj, "old")
    if old_doc is None and not two_way:
        ar.status, ar.detail = "blocked", "no old base asset and two-way merging is disabled"
        return ar, None
    res = diff_assets(old_doc, mod_doc, new_doc, keep_old_values)
    ar.notes.extend(res.notes)
    old_bulk = Path(snap["dir"]) / "base_legacy" if (snap and mp.old_path) else None
    bulk_changed = _bulk_differs(files, mp.src, old_bulk, mp.old_path) if old_bulk else False
    if not res.blocking and (res.binary or bulk_changed):
        # texture / mesh / sound replacements: the mod's content is the point, so its whole asset is used
        UA.from_json(ctx.tools, jdir / (mp.canon + ".mod.json"), dest.with_suffix(asset.suffix), new_map)
        _copy_renamed([f for f in files if f.suffix.lower() not in (".uasset", ".umap", ".uexp")], mp.src, dest)
        what = ", ".join(res.binary[:3]) if res.binary else "bulk data (.ubulk)"
        ar.status = "replaced"
        ar.detail = (f"the mod replaces binary content ({what}); its whole asset is used, re-saved for the new build. "
                     "Any changes the update made to this asset are not kept." + ("" if old_doc else " (no old base to compare)"))
        return ar, None
    if res.blocking:
        ar.notes.extend(res.blocking)
        if allow_replace:
            UA.from_json(ctx.tools, jdir / (mp.canon + ".mod.json"), dest.with_suffix(asset.suffix), new_map)
            ar.status, ar.detail = "replaced", "could not merge, so the mod's whole asset replaces the game's (--allow-replace)"
        else:
            ar.status, ar.detail = "blocked", "needs the mod author (or --allow-replace to force the old asset in)"
        return ar, None
    merged = apply_ops(new_doc, mod_doc, res, prop_exists=jm_new.prop_exists if jm_new else None)
    ar.ops = res.ops
    mj = jdir / (mp.canon + ".merged.json")
    merged.save(mj)
    try:
        UA.from_json(ctx.tools, mj, dest.with_suffix(nasset.suffix), new_map)
    except ToolError as e:
        ar.status, ar.detail = "failed", f"merged {len(res.applied)} edits but UAssetGUI could not save the result: {e}"
        return ar, None
    for f in P.legacy_files(base_legacy, mp.new_path):        # bulk data comes from the new base
        if f.suffix.lower() not in (".uasset", ".umap", ".uexp"):
            shutil.copy2(f, dest.parent / f.name)
    applied = len(res.applied)
    mode = "three-way" if old_doc else "two-way (unverified)"
    ar.detail = f"{mode}: {applied} edits applied, {len(res.ops) - applied} skipped, {sum(1 for o in res.ops if o.conflict)} conflicts"
    rs = None
    if emit_runeschema:
        r, b, _sk = RS.build_patches(mod_doc, res, Path(mp.canon).name)
        rs = (mp.canon, r, b)
    return ar, rs


def _bulk_differs(mod_files: list[Path], src_pkg: str, old_root: Path, old_pkg: str) -> bool:
    """Did the mod change the package's bulk data files (.ubulk/.uptnl/...) compared with the old game?"""
    import filecmp
    skip = (".uasset", ".umap", ".uexp")
    stem = Path(src_pkg).name
    mod_bulk = {f.name[len(stem):]: f for f in mod_files if f.suffix.lower() not in skip and f.name.startswith(stem)}
    old_files = [f for f in P.legacy_files(old_root, old_pkg) if f.suffix.lower() not in skip]
    ostem = Path(old_pkg).name
    old_bulk = {f.name[len(ostem):]: f for f in old_files}
    if not mod_bulk and not old_bulk:
        return False
    if set(mod_bulk) != set(old_bulk):
        return True
    return any(not filecmp.cmp(mod_bulk[k], old_bulk[k], shallow=False) for k in mod_bulk)


def _copy_renamed(files: list[Path], src_pkg: str, dest_base: Path) -> None:
    """Copy a package's files to dest_base.<ext> (the package's real path)."""
    dest_base.parent.mkdir(parents=True, exist_ok=True)
    stem = Path(src_pkg).name
    for f in files:
        suffix = f.name[len(stem):] if f.name.startswith(stem) else f.suffix
        shutil.copy2(f, dest_base.parent / (dest_base.name + suffix))


# ----------------------------------------------------------------------- apply
def _replace(src: Path, dst: Path) -> None:
    """Copy src over dst without writing through a hard link (Vortex deploys with hard links)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        dst.unlink()
    shutil.copy2(src, dst)


def _replace_tree(src: Path, dst: Path) -> None:
    for f in src.rglob("*"):
        if f.is_file():
            _replace(f, dst / f.relative_to(src))


def apply(ctx: Ctx, run_dir: Path, force: bool = False) -> None:
    run_dir = Path(run_dir)
    if not (run_dir / "run.json").exists():
        raise ToolError(f"{run_dir} is not a dwmu output folder")
    vx = VX.detect(ctx.game, ctx.ue)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bk = ctx.ws.backups / stamp
    n = 0
    vortex_items: list[str] = []
    info = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    if (run_dir / "staging").is_dir():
        _apply_staging(ctx, run_dir, info, bk)
    paks_out = run_dir / "paks"
    if paks_out.is_dir():
        incoming = [f for f in paks_out.rglob("*") if f.is_file()]
        by_stem: dict[str, list[Path]] = {}
        for f in incoming:
            by_stem.setdefault(f.stem, []).append(f)
        existing = {m.name: m for m in P.find_pak_mods(ctx.game.paks)}
        for stem, files in by_stem.items():
            targets = [ctx.game.paks / f.relative_to(paks_out) for f in files]
            others = [f for f in (existing[stem].files if stem in existing else []) if f not in targets]
            owner = next((vx.owner(t) for t in targets + others if vx.manages(t)), None)
            if owner and not force:
                vortex_items.append(f"{stem} (Vortex mod: {owner})")
                continue
            # the same mod installed under another folder (e.g. a stale copy) would conflict: move it to the backup
            for f in others:
                rel = f.relative_to(ctx.game.paks)
                (bk / "paks" / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(f), bk / "paks" / rel)
                log(f"  moved older copy out of the game: {rel}")
            for f, target in zip(files, targets):
                if target.exists():
                    rel = target.relative_to(ctx.game.paks)
                    (bk / "paks" / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target, bk / "paks" / rel)
                _replace(f, target)
                n += 1
    lua_out = run_dir / "ue4ss_mods"
    if lua_out.is_dir() and any(lua_out.iterdir()):
        if not ctx.ue.mods_dir:
            raise ToolError("UE4SS is not installed in the game folder; install UE4SS 4.0+ before applying Lua mods")
        from .ue4ss import set_mod_enabled
        for d in lua_out.iterdir():
            target = ctx.ue.mods_dir / d.name
            owner = vx.manages_any_under(target)
            if owner and not force:
                vortex_items.append(f"{d.name} (Vortex mod: {owner})")
                continue
            was_there = target.exists()
            if was_there:
                shutil.copytree(target, bk / "ue4ss_mods" / d.name, dirs_exist_ok=True)
            _replace_tree(d, target)
            if not was_there:          # newly copied in (e.g. from the old game folder): enable it
                set_mod_enabled(ctx.ue.mods_dir, d.name, True)
            n += 1
    if n or not (run_dir / "staging").is_dir():
        ok(f"Installed {n} items into {ctx.game.root}." + (f" Backup: {bk}" if (bk / "paks").exists() or (bk / "ue4ss_mods").exists() else ""))
    if vortex_items:
        warn(f"{len(vortex_items)} item(s) are managed by Vortex and were left alone:")
        for it in vortex_items:
            log(f"         {it}")
        log(f"  Install them through Vortex: disable the old version, drag the zip from \"{run_dir / 'vortex'}\" onto the "
            "Mods page, enable it and Deploy. (Or `dwmu apply --force` to overwrite anyway; Vortex will then report external changes.)")


BACKUP_INDEX = "dwmu-backup.json"


def _overwrite(src: Path, dst: Path) -> None:
    """Write src's bytes into dst in place. dst stays the same file, so a hard link Vortex deployed from the
    staging folder keeps pointing at it (the game copy changes too) and Vortex sees no broken link."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)


def _apply_staging(ctx: Ctx, run_dir: Path, info: dict, bk: Path) -> None:
    staging = Path(info.get("staging") or "")
    if not staging.is_dir():
        raise ToolError(f"Vortex's staging folder from that run is gone: {staging}")
    head(f"Writing patched mods into Vortex's staging folder ({staging})")
    state = VX.load_state(ctx.ws.root)
    sbk = bk / "vortex-staging"
    index = {"staging": str(staging), "run": str(run_dir), "build": info.get("build_id"), "mods": {}}
    written, problems = [], []
    for out_mod in sorted(d for d in (run_dir / "staging").iterdir() if d.is_dir()):
        name = out_mod.name
        target = staging / name
        if not target.is_dir():
            problems.append(f"{name}: no longer in the staging folder (removed from Vortex?)")
            continue
        changes = _staged_changes(out_mod, target)
        if not changes:
            continue
        entries, done = [], []
        try:
            for rel in changes:
                existed = (target / rel).is_file()
                if existed:
                    (sbk / name / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target / rel, sbk / name / rel)
                entries.append({"rel": rel.as_posix(), "existed": existed})
            for rel in changes:
                _overwrite(out_mod / rel, target / rel)
                done.append(rel)
        except OSError as e:
            for rel in done:                                # put back what was already replaced
                e_ = next(x for x in entries if x["rel"] == rel.as_posix())
                if e_["existed"]:
                    _overwrite(sbk / name / rel, target / rel)
                else:
                    (target / rel).unlink(missing_ok=True)
            problems.append(f"{name}: {e} (nothing changed for this mod; close the game and try again)")
            continue
        index["mods"][name] = entries
        files = {f.relative_to(out_mod).as_posix(): sha1_file(f) for f in out_mod.rglob("*") if f.is_file()}
        state[name] = {"build": info.get("build_id"), "time": time.time(), "backup": str(sbk / name), "files": files}
        written.append(f"{name} ({len(changes)} file(s))")
    if index["mods"]:
        sbk.mkdir(parents=True, exist_ok=True)
        (sbk / BACKUP_INDEX).write_text(json.dumps(index, indent=2), encoding="utf-8")
        VX.save_state(ctx.ws.root, state)
    for w in written:
        ok(f"patched {w}")
    for p in problems:
        err(p)
    if written:
        ok(f"Originals backed up to {sbk}  (undo with:  dwmu restore \"{sbk}\")")
        log("  Now enable the mods you want in Vortex and click Deploy (also for ones already enabled, so Vortex "
            "picks up any file a rebuilt mod gained).")
    elif not problems:
        log("  Nothing to write: the staging folder already has these files.")


def restore(ctx: Ctx, backup: Path | None = None, only: list[str] | None = None) -> None:
    """Put back the staging files an `apply` replaced (all mods of a backup, or only the named ones)."""
    if backup is not None:
        backup = Path(backup)
        if (backup / "vortex-staging" / BACKUP_INDEX).exists():
            backup = backup / "vortex-staging"
        if not (backup / BACKUP_INDEX).exists():
            raise ToolError(f"{backup} is not a dwmu staging backup (no {BACKUP_INDEX})")
        chosen = [backup]
    else:
        found = sorted(ctx.ws.backups.glob(f"*/vortex-staging/{BACKUP_INDEX}"), reverse=True) if ctx.ws.backups.is_dir() else []
        if not found:
            raise ToolError("No Vortex staging backups found.")
        chosen = [f.parent for f in found] if only else [found[0].parent]
    want = [o.lower() for o in only] if only else None
    done: set[str] = set()
    state = VX.load_state(ctx.ws.root)
    for b in chosen:                                   # newest first; each mod from the newest backup that has it
        index = json.loads((b / BACKUP_INDEX).read_text(encoding="utf-8"))
        mods = {n: e for n, e in index["mods"].items() if n not in done and (want is None or any(w in n.lower() for w in want))}
        if mods:
            _restore_from(b, Path(index["staging"]), mods, state)
            done |= set(mods)
    VX.save_state(ctx.ws.root, state)
    if want is not None and not done:
        raise ToolError(f"No backup holds a mod matching: {', '.join(only)}")


def _restore_from(backup: Path, staging: Path, mods: dict, state: dict) -> None:
    head(f"Restoring Vortex staging files from {backup}")
    for name, entries in mods.items():
        if not (staging / name).is_dir():
            warn(f"{name}: no longer in Vortex's staging folder (updated or removed in Vortex); nothing to put back")
            state.pop(name, None)
            continue
        for e in entries:
            t = staging / name / e["rel"]
            if e["existed"]:
                _overwrite(backup / name / e["rel"], t)
            else:
                t.unlink(missing_ok=True)
        state.pop(name, None)
        ok(f"{name}: original files back")


# ------------------------------------------------------------------- fetch-old
def fetch_old(ctx: Ctx, manifest: str, username: str, full: bool) -> Path:
    dd = ctx.tools.require("DepotDownloader")
    dest = ctx.ws.root / "oldbuilds" / manifest
    dest.mkdir(parents=True, exist_ok=True)
    cmd = [str(dd), "-app", APP_ID, "-depot", DEPOT_ID, "-manifest", manifest, "-username", username, "-dir", str(dest)]
    if not full:
        fl = ctx.ws.root / "oldbuilds" / f"{manifest}.filelist.txt"
        fl.write_text("regex:.*-Shipping\\.exe$\nregex:.*\\.(ini)$\n", encoding="utf-8")
        cmd += ["-filelist", str(fl)]
    head(f"Downloading build manifest {manifest} with DepotDownloader")
    log("  DepotDownloader asks for your Steam password / Steam Guard code itself; dwmu never sees it.")
    rc = subprocess.call(cmd)
    if rc != 0:
        raise ToolError(f"DepotDownloader exited with {rc}")
    if full:
        ok(f"Downloaded to {dest}. Now run:  dwmu paths --old-game-dir \"{dest}\"  and  dwmu update")
        return dest
    mc = marauder_cmd()
    if not mc:
        raise ToolError("Download finished. Now install marauder (pip install marauder) and run fetch-old again to build mappings.")
    usmap = dest / "mappings.usmap"
    head("Building mappings for the old build with marauder")
    run(mc + ["generate", str(dest), "-o", str(usmap)], timeout=7200)
    bid = f"manifest-{manifest}"
    bd = ctx.ws.build_dir(bid)
    shutil.copy2(usmap, bd / "mappings.usmap")
    snap = {"build_id": bid, "created": time.time(), "mapping_name": mapping_name(ctx, bid, bd / "mappings.usmap"),
            "usmap": str(bd / "mappings.usmap"), "jmap": None, "mods": {}, "source": str(dest)}
    (bd / "snapshot.json").write_text(json.dumps(snap, indent=2), encoding="utf-8")
    ok(f"Saved old-build mappings as snapshot '{bid}'. Now run:  dwmu update --from {bid}")
    return bd
