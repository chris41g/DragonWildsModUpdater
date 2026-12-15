"""Working alongside Vortex.

Vortex deploys mods into the game (hard links by default) and records every file it placed in
a deployment manifest (vortex.deployment*.json) next to them. Overwriting, moving or deleting
those files behind its back changes Vortex's staging copies through the hard link and makes it
report external changes on the next deploy. So when Vortex manages a file, dwmu leaves it alone
and hands over a zip that Vortex installs like any downloaded mod:

  * pak mods: the .pak/.utoc/.ucas at the zip root (Vortex flattens pak files), or under
    LogicMods/ for Blueprint logic mods
  * UE4SS mods: the mod folder itself, so its name becomes the UE4SS mod name
"""
from __future__ import annotations

import calendar
import json
import os
import re
import struct
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .game import Game
from .ue4ss import FRAMEWORKS, UE4SSInstall

MANIFEST_PATTERNS = ("vortex.deployment.json", "vortex.deployment.*.json")


def _key(p: Path) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


@dataclass
class VortexState:
    manifests: list[Path] = field(default_factory=list)
    managed: dict[str, str] = field(default_factory=dict)     # normalised path -> Vortex mod (staging folder name)
    roots: list[Path] = field(default_factory=list)            # folders a manifest covers

    @property
    def active(self) -> bool:
        return bool(self.manifests)

    def owner(self, path: Path) -> str | None:
        return self.managed.get(_key(path))

    def manages(self, path: Path) -> bool:
        return _key(path) in self.managed

    def manages_any_under(self, folder: Path) -> str | None:
        prefix = _key(folder) + os.sep
        for k, src in self.managed.items():
            if k.startswith(prefix):
                return src
        return None


def detect(game: Game, ue: UE4SSInstall | None) -> VortexState:
    st = VortexState()
    places = [game.root, game.project, game.paks, game.paks / "~mods", game.paks / "LogicMods", game.binaries]
    if ue and ue.base:
        places += [ue.base, ue.mods_dir]
    seen = set()
    for d in places:
        if not d or not d.is_dir():
            continue
        for pat in MANIFEST_PATTERNS:
            for m in d.glob(pat):
                if _key(m) in seen:
                    continue
                seen.add(_key(m))
                st.manifests.append(m)
                st.roots.append(m.parent)
                _read_manifest(m, st)
    return st


def _read_manifest(path: Path, st: VortexState) -> None:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, list):
        return
    for f in files:
        if not isinstance(f, dict) or not f.get("relPath"):
            continue
        rel = str(f["relPath"]).replace("\\", "/")
        src = str(f.get("source") or "Vortex")
        for base in ((path.parent / f["target"]) if f.get("target") else None, path.parent):
            if base is not None:
                st.managed[_key(base / rel)] = src


# ------------------------------------------------------------------ archives
_PREFIX = re.compile(r"^[A-Z]{3}-")
_TAIL = re.compile(r"\s+\d{4}-\d{2}-\d{2}T[0-9-]+Z\s+\S+$")


def display_name(rel_folder: str, fallback: str) -> str:
    """'~mods/AAC-FastFishingRespawns 266 1.0.1 2026-10-19T19-26Z QZJ7IITjM' -> 'FastFishingRespawns 266 1.0.1'."""
    last = rel_folder.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if last.lower() in ("~mods", "logicmods", ""):
        return fallback
    name = _TAIL.sub("", _PREFIX.sub("", last)).strip()
    return name or fallback


def _safe(s: str) -> str:
    return re.sub(r"[^\w .\-]+", "_", s).strip() or "mod"


def pak_archive(files: list[Path], rel_folder: str, mod_name: str, out_dir: Path, tag: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    z = out_dir / f"{_safe(display_name(rel_folder, mod_name))} - {tag}.zip"
    logic = rel_folder.replace("\\", "/").lower().startswith("logicmods")
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            zf.write(f, f"LogicMods/{f.name}" if logic else f.name)
    return z


def lua_archive(mod_dir: Path, out_dir: Path, tag: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    z = out_dir / f"{_safe(mod_dir.name)} - {tag}.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(mod_dir.rglob("*")):
            if f.is_file():
                zf.write(f, f"{mod_dir.name}/{f.relative_to(mod_dir).as_posix()}")
    return z


# ------------------------------------------------------------ staging folder
# Vortex keeps every installed mod unpacked in its staging folder (one folder per mod) and links
# those files into the game when the mod is enabled and deployed. Patching the files there means
# Vortex deploys the patched version the next time the mod is enabled; nothing in the game folder
# has to be touched.
GAME_ID = "runescapedragonwilds"
UE4SS_MARKERS = {"ue4ss.dll", "dwmapi.dll", "ue4ss-settings.ini"}
DWMU_BUILT = re.compile(r"dwmu[ _-]\d{4}-\d{2}-\d{2}", re.I)
NEXUS_TIME = re.compile(r"-(\d{10})(?:-\d+)?$")                       # "Name-266-1-0-1-1760901234"
VORTEX_TIME = re.compile(r"\s(\d{4})-(\d{2})-(\d{2})T(\d{2})-(\d{2})Z(?:\s|$)")   # "Name 266 1.0.1 2026-10-19T19-26Z QZJ7IITjM"
UE4SS_VERSION = re.compile(r"(?<![\d.])v?(\d+)\.(\d+)\.(\d+)")
STATE_FILE = "vortex_patched.json"


def staging_candidates(st: VortexState | None) -> list[Path]:
    out: list[Path] = []
    for m in (st.manifests if st else []):
        try:
            sp = json.loads(m.read_text(encoding="utf-8-sig")).get("stagingPath")
        except (OSError, ValueError, AttributeError):
            sp = None
        if sp:
            out.append(Path(sp))
    appdata = os.environ.get("APPDATA")
    if appdata:
        out.append(Path(appdata) / "Vortex" / GAME_ID / "mods")
    return out


def find_staging(st: VortexState | None) -> Path | None:
    return next((p for p in staging_candidates(st) if p.is_dir()), None)


@dataclass
class StagedMod:
    name: str                          # staging folder name, which is also Vortex's id for the mod
    path: Path
    paks: list = field(default_factory=list)       # ModPak
    lua: list[Path] = field(default_factory=list)  # UE4SS mod folders (hold Scripts/ or dlls/)
    skip: str = ""                     # reason this mod is not a candidate at all
    uploaded: float | None = None      # Nexus upload time, from the folder name
    ue4ss: str = ""                    # for UE4SS itself: "v4" (ue4ss\ subfolder) or "v3" (old flat layout)
    ue4ss_version: str = ""

    @property
    def newest(self) -> float:
        files = [f for m in self.paks for f in m.files] + [f for d in self.lua for f in d.rglob("*") if f.is_file()]
        return max((f.stat().st_mtime for f in files), default=0.0)


def scan_staging(staging: Path) -> list[StagedMod]:
    from .paks import ModPak
    mods: list[StagedMod] = []
    for d in sorted(p for p in staging.iterdir() if p.is_dir() and not p.name.startswith(("__", "."))):
        sm = StagedMod(d.name, d)
        sm.uploaded = folder_time(d.name)
        files = [f for f in d.rglob("*") if f.is_file()]
        rels = [f.relative_to(d).as_posix().lower() for f in files]
        if {f.name.lower() for f in files} & UE4SS_MARKERS:
            sm.ue4ss = "v4" if any(r.endswith("ue4ss/ue4ss.dll") for r in rels) else "v3"
            v = UE4SS_VERSION.search(d.name.replace("V4.0.0", "v4.0.0"))
            sm.ue4ss_version = ".".join(v.groups()) if v else ""
            sm.skip = "UE4SS itself; not a mod to patch"
        elif DWMU_BUILT.search(d.name):
            sm.skip = "made by dwmu (installed from one of its zips); already built for the new version"
        else:
            fw = sorted({part for r in rels for part in r.split("/")[:-1]} & {x.lower() for x in FRAMEWORKS})
            if fw:
                sm.skip = (f"a framework ({', '.join(x for x in FRAMEWORKS if x.lower() in fw)}); install its release for "
                           "the new game version through Vortex instead of patching it")
        groups: dict[tuple[Path, str], list[Path]] = {}
        lua: set[Path] = set()
        for f in files:
            low = f.name.lower()
            if f.suffix.lower() in (".pak", ".utoc", ".ucas"):
                groups.setdefault((f.parent, f.stem), []).append(f)
            elif (low == "main.lua" and f.parent.name.lower() == "scripts") or (low == "main.dll" and f.parent.name.lower() == "dlls"):
                lua.add(f.parent.parent)
        for (folder, stem), fs in sorted(groups.items(), key=lambda kv: (str(kv[0][0]), kv[0][1])):
            rel = "" if folder == d else folder.relative_to(d).as_posix()
            sm.paks.append(ModPak(stem, folder, sorted(fs), rel_folder=f"{d.name}/{rel}".rstrip("/"),
                                  staged=d.name, staged_rel=rel))
        sm.lua = sorted(lua)
        if not sm.skip and not sm.paks and not sm.lua:
            sm.skip = "no pak or UE4SS mod files in it"
        mods.append(sm)
    return mods


def folder_time(name: str) -> float | None:
    """Upload time encoded in a Vortex mod folder name, as a Unix time (UTC)."""
    m = VORTEX_TIME.search(name)
    if m:
        y, mo, d, h, mi = (int(x) for x in m.groups())
        try:
            return float(calendar.timegm((y, mo, d, h, mi, 0)))
        except (ValueError, OverflowError):
            return None
    t = NEXUS_TIME.search(name)
    if t and 1_500_000_000 < int(t.group(1)) < 4_000_000_000:
        return float(t.group(1))
    return None


def ue4ss_check(mods: list[StagedMod], deployed: set[str]) -> list[tuple[str, str]]:
    """The UE4SS copies installed in Vortex: (level, message). Several installed is fine; several enabled is not."""
    ue = [m for m in mods if m.ue4ss]
    if not ue:
        return []

    def label(m: StagedMod) -> str:
        kind = f"UE4SS {m.ue4ss_version}" if m.ue4ss_version else ("UE4SS 4.x" if m.ue4ss == "v4" else "UE4SS 3.x")
        return f"'{m.name}' ({kind})"

    v4 = [m for m in ue if m.ue4ss == "v4"]
    old = [m for m in ue if m.ue4ss != "v4"]
    live_v4 = [m for m in v4 if m.name in deployed]
    live_old = [m for m in old if m.name in deployed]
    if live_old:
        return [("fail", f"The old UE4SS {', '.join(label(m) for m in live_old)} is enabled in Vortex. It overwrites "
                         "dwmapi.dll, and with it no Lua mod loads on game 1.1. " +
                         (f"Disable it, keep only '{v4[-1].name}' enabled, and Deploy." if v4 else
                          "Install UE4SS 4.0 ('UE4SS for RSDragonwilds') through Vortex and disable this one."))]
    if not v4:
        return [("fail", f"The only UE4SS in Vortex is {label(old[0])}, which uses the old layout. Game 1.1 mods need "
                         "UE4SS 4.0: install it through Vortex and enable only that one.")]
    if len(live_v4) > 1:
        return [("warn", f"{len(live_v4)} copies of UE4SS 4 are enabled in Vortex ({', '.join(label(m) for m in live_v4)}); "
                         "keep one enabled.")]
    if len(ue) > 1 and not live_v4:
        return [("warn", f"Vortex has {len(ue)} copies of UE4SS installed ({', '.join(label(m) for m in ue)}). "
                         f"When you enable mods, enable only '{v4[-1].name}'.")]
    if old:
        return [("ok", f"UE4SS in Vortex: {label(live_v4[0])} is enabled and the old {', '.join(label(m) for m in old)} "
                       "is disabled, which is right (you can remove the old one).")]
    return []


def deployed_mods(st: VortexState) -> set[str]:
    """Staging folder names Vortex currently has deployed (enabled) into the game."""
    return set(st.managed.values())


# --------------------------------------------------------------------- state
def load_state(ws_root: Path) -> dict:
    p = ws_root / STATE_FILE
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except ValueError:
        return {}


def save_state(ws_root: Path, state: dict) -> None:
    (ws_root / STATE_FILE).write_text(json.dumps(state, indent=2), encoding="utf-8")


def patched_for(state: dict, sm: StagedMod) -> str | None:
    """The build dwmu patched this staging mod for, if its files are still exactly what dwmu wrote."""
    from .util import sha1_file
    e = state.get(sm.name)
    if not e or not e.get("files"):
        return None
    for rel, sig in e["files"].items():
        f = sm.path / rel
        if not f.is_file() or sha1_file(f) != sig:
            return None
    return e.get("build")


# ------------------------------------------------------- deployment records
# Vortex writes a manifest of every file it deployed into each target folder (vortex.deployment[.<type>].json)
# and keeps a copy in its own data folder (%APPDATA%\Vortex\<game>\vortex.deployment[.<type>].msgpack).
# Deploy is incremental against that record: a file the record lists as deployed is not linked again,
# even if it has disappeared from the game folder. Purge clears the record.


def _msgpack(b: bytes):
    """Small msgpack reader (enough for Vortex's manifests; ext values become None)."""
    def rd(i):
        t = b[i]
        i += 1
        if t <= 0x7F:
            return t, i
        if t >= 0xE0:
            return t - 0x100, i
        if 0x80 <= t <= 0x8F:
            return rmap(i, t & 0x0F)
        if 0x90 <= t <= 0x9F:
            return rarr(i, t & 0x0F)
        if 0xA0 <= t <= 0xBF:
            n = t & 0x1F
            return b[i:i + n].decode("utf-8", "replace"), i + n
        if t == 0xC0:
            return None, i
        if t in (0xC2, 0xC3):
            return t == 0xC3, i
        if t in (0xC4, 0xC5, 0xC6, 0xD9, 0xDA, 0xDB):
            size = {0xC4: 1, 0xC5: 2, 0xC6: 4, 0xD9: 1, 0xDA: 2, 0xDB: 4}[t]
            n = int.from_bytes(b[i:i + size], "big")
            i += size
            raw = b[i:i + n]
            return (raw.decode("utf-8", "replace") if t >= 0xD9 else bytes(raw)), i + n
        if t in (0xC7, 0xC8, 0xC9):
            size = {0xC7: 1, 0xC8: 2, 0xC9: 4}[t]
            n = int.from_bytes(b[i:i + size], "big")
            return None, i + size + 1 + n
        if t in (0xD4, 0xD5, 0xD6, 0xD7, 0xD8):
            return None, i + 1 + {0xD4: 1, 0xD5: 2, 0xD6: 4, 0xD7: 8, 0xD8: 16}[t]
        if t == 0xCA:
            return struct.unpack(">f", b[i:i + 4])[0], i + 4
        if t == 0xCB:
            return struct.unpack(">d", b[i:i + 8])[0], i + 8
        if t in (0xCC, 0xCD, 0xCE, 0xCF, 0xD0, 0xD1, 0xD2, 0xD3):
            size = {0xCC: 1, 0xCD: 2, 0xCE: 4, 0xCF: 8, 0xD0: 1, 0xD1: 2, 0xD2: 4, 0xD3: 8}[t]
            return int.from_bytes(b[i:i + size], "big", signed=t >= 0xD0), i + size
        if t in (0xDC, 0xDD):
            size = 2 if t == 0xDC else 4
            return rarr(i + size, int.from_bytes(b[i:i + size], "big"))
        if t in (0xDE, 0xDF):
            size = 2 if t == 0xDE else 4
            return rmap(i + size, int.from_bytes(b[i:i + size], "big"))
        raise ValueError(f"msgpack type 0x{t:02x} at {i - 1}")

    def rarr(i, n):
        out = []
        for _ in range(n):
            v, i = rd(i)
            out.append(v)
        return out, i

    def rmap(i, n):
        out = {}
        for _ in range(n):
            k, i = rd(i)
            v, i = rd(i)
            out[k if isinstance(k, (str, int)) else str(k)] = v
        return out, i

    return rd(0)[0]


@dataclass
class DeployRecord:
    path: Path
    kind: str                                   # mod type ("" = Vortex's default type)
    target: Path | None
    method: str = ""
    time: float | None = None
    files: list[tuple[str, str]] = field(default_factory=list)    # (relPath, source mod)


_REC = re.compile(r"^vortex\.deployment(?:\.(.+?))?\.(json|msgpack)$", re.I)


def read_records(folders: list[Path]) -> list[DeployRecord]:
    recs: list[DeployRecord] = []
    seen: set[str] = set()
    for d in folders:
        if not d or not d.is_dir():
            continue
        for f in sorted(d.iterdir()):
            m = _REC.match(f.name)
            if not m or not f.is_file() or _key(f) in seen:
                continue
            seen.add(_key(f))
            try:
                raw = f.read_bytes()
                data = json.loads(raw.decode("utf-8-sig")) if m.group(2).lower() == "json" else _msgpack(raw)
            except (OSError, ValueError, IndexError, UnicodeDecodeError, struct.error):
                continue
            if not isinstance(data, dict):
                continue
            tp = data.get("targetPath")
            t = data.get("deploymentTime")
            rec = DeployRecord(f, m.group(1) or "", Path(tp) if isinstance(tp, str) and tp else
                               (f.parent if m.group(2).lower() == "json" else None),
                               str(data.get("deploymentMethod") or ""),
                               t / 1000.0 if isinstance(t, (int, float)) and t > 1e11 else t)
            for e in data.get("files") or []:
                if isinstance(e, dict) and e.get("relPath"):
                    rec.files.append((str(e["relPath"]).replace("\\", "/"), str(e.get("source") or "")))
            recs.append(rec)
    return recs


def _under(p: Path, root: Path) -> bool:
    a, b = _key(p), _key(root)
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def _guess_target(rec: DeployRecord, games: list[Game]) -> Path | None:
    cands = []
    for g in games:
        cands += [g.root, g.project, g.paks, g.paks / "~mods", g.paks / "LogicMods", g.binaries,
                  g.binaries / "ue4ss", g.binaries / "ue4ss" / "Mods", g.binaries / "Mods"]
    sample = rec.files[:200]
    best, hits = None, 0
    for c in cands:
        n = sum(1 for rel, _ in sample if (c / rel).exists())
        if n > hits:
            best, hits = c, n
    return best


def deployment_report(records: list[DeployRecord], game: Game, old: Game | None = None) -> list[tuple[str, str]]:
    """Where Vortex deploys each mod type and whether the files its records list are really there."""
    out: list[tuple[str, str]] = []
    # the json manifest in the target folder and the msgpack copy describe the same deployment: prefer the json
    by_kind: dict[str, DeployRecord] = {}
    for r in records:
        cur = by_kind.get(r.kind)
        if cur is None or (r.path.suffix.lower() == ".json" and cur.path.suffix.lower() != ".json"):
            by_kind[r.kind] = r
    for kind, r in sorted(by_kind.items()):
        label = f"'{kind}' mods" if kind else "default-type mods"
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r.time)) if isinstance(r.time, (int, float)) else "unknown time"
        target = r.target or _guess_target(r, [g for g in (game, old) if g])
        if target is not None and not _under(target, game.root):
            where = "your old game copy" if old is not None and _under(target, old.root) else "another folder"
            out.append(("fail", f"Vortex deploys {label} to {where}: {target}, not to the game you play ({game.root}). "
                                "In Vortex, set the game's location to that folder (Games page, the game's menu, "
                                "'Manually Set Location'), then Purge Mods and Deploy Mods."))
            continue
        if not r.files:
            out.append(("warn", f"Vortex's last deployment of {label} ({when}) placed no files"
                                + (f" in {target}" if target else "") + ": none of them were enabled, or that deploy didn't finish."))
            continue
        if target is None:
            out.append(("warn", f"Vortex's record lists {len(r.files)} deployed files for {label} ({when}), but none of them "
                                f"exist in {game.root}. In Vortex: Purge Mods, then Deploy Mods."))
            continue
        missing = [rel for rel, _ in r.files if not (target / rel).exists()]
        if missing:
            mods = sorted({src for rel, src in r.files if rel in set(missing)})
            n = len(r.files)
            out.append(("fail", f"Vortex's record says {n} file{'s' if n != 1 else ''} of {label} "
                                f"{'are' if n != 1 else 'is'} deployed in {target} ({when}), "
                                f"but {len(missing)} {'are' if len(missing) != 1 else 'is'} missing "
                                f"(from: {', '.join(mods[:6])}{' ...' if len(mods) > 6 else ''}). "
                                "Deploy only adds what changed since that record, so it won't put these back. "
                                "In Vortex: Purge Mods, then Deploy Mods."))
        else:
            out.append(("ok", f"Vortex {label}: {len(r.files)} files deployed in {target} ({when}), all present"))
    return out


def recorded_sources(records: list[DeployRecord]) -> set[str]:
    return {src for r in records for _, src in r.files if src}


def record_folders(game: Game, ue: UE4SSInstall | None, staging: Path | None) -> list[Path]:
    places = [game.root, game.project, game.paks, game.paks / "~mods", game.paks / "LogicMods", game.binaries,
              game.binaries / "ue4ss", game.binaries / "ue4ss" / "Mods"]
    if ue and ue.mods_dir:
        places.append(ue.mods_dir)
    if staging is not None:
        places.append(staging.parent)                 # %APPDATA%\Vortex\<game>\ holds the msgpack copies
    appdata = os.environ.get("APPDATA")
    if appdata:
        places.append(Path(appdata) / "Vortex" / GAME_ID)
    return places
