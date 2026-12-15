"""retoc wrappers: listing containers, extracting packages to legacy assets, repacking.

Identity of a package is its FPackageId (a hash of the package name, e.g. /Game/UI/WBP_Foo).
Paths inside a container's directory index are cosmetic for IoStore and many mods were packed
with shortened ones ("Content/UI/WBP_Foo", "Art/UI/T_Icon"), so mods are matched to game
assets by ID, and rebuilt packages are always written under their real path so retoc gives
them the same name (and ID) again.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .tools import ToolError, Tools, run
from .util import warn

ENGINE_VERSION = "UE5_6"   # RuneScape: Dragonwilds runs on Unreal Engine 5.6
PROJECT = "RSDragonwilds"
ASSET_EXTS = (".uasset", ".umap")


def norm_pkg(path: str) -> str:
    p = path.replace("\\", "/").strip()
    while p.startswith("../"):
        p = p[3:]
    p = p.lstrip("/")
    for ext in ASSET_EXTS:
        if p.lower().endswith(ext):
            p = p[: -len(ext)]
    return p


def package_name(pkg: str) -> str | None:
    """Package path inside a container -> package name, using retoc's own rules
    (<Project>/Content/X -> /Game/X, <Project>/Plugins/../<Plugin>/Content/X -> /<Plugin>/X)."""
    parts = [p for p in pkg.split("/") if p]
    if len(parts) < 3:
        return None
    if parts[1].lower() == "plugins":
        for i in range(2, len(parts)):
            if parts[i].lower() == "content":
                return "/" + parts[i - 1] + "/" + "/".join(parts[i + 1:]) if i > 2 else None
        return None
    if parts[0].lower() == "engine" and parts[1].lower() == "content":
        return "/Engine/" + "/".join(parts[2:])
    if parts[1].lower() == "content":
        return "/Game/" + "/".join(parts[2:])
    return None


def pkg_to_game_path(pkg: str) -> str:
    return package_name(pkg) or "/" + pkg


def candidate_paths(pkg: str) -> list[str]:
    """Full container paths a shortened mod path may stand for, most likely first."""
    if package_name(pkg):
        return [pkg]
    first = pkg.split("/", 1)[0].lower()
    if first in ("content", "plugins"):
        return [f"{PROJECT}/{pkg}"]
    return [f"{PROJECT}/Content/{pkg}", f"{PROJECT}/{pkg}"]


@dataclass
class PkgEntry:
    path: str          # as written in the container (may be shortened)
    pid: int           # FPackageId
    hash: str = ""


def list_packages(tools: Tools, container: Path, with_hash: bool = False) -> list[PkgEntry]:
    """Every package (ExportBundleData chunk) in a container or a folder of containers."""
    cmd = [tools.require("retoc"), "list", container, "--package", "--path"]
    if with_hash:
        cmd.append("--hash")
    p = run(cmd, timeout=1800)
    out: list[PkgEntry] = []
    marker = " ExportBundleData "
    for line in p.stdout.splitlines():
        i = line.find(marker)
        if i < 0:
            continue
        before = line[:i].split()
        path = line[i + len(marker):].strip()
        if not path or path == "-" or not before:
            continue
        try:
            pid = int(before[-1])
        except ValueError:
            continue
        h = before[-2] if with_hash and len(before) >= 3 else ""
        out.append(PkgEntry(norm_pkg(path), pid, h))
    return out


# ------------------------------------------------------------------ mods on disk
@dataclass
class ModPak:
    name: str                       # file stem, e.g. zSomething_P
    folder: Path
    files: list[Path] = field(default_factory=list)
    rel_folder: str = "~mods"       # folder relative to Content/Paks (where it gets installed)
    staged: str = ""                # Vortex staging mod folder this came from ("" = game folder)
    staged_rel: str = ""            # folder inside that staging mod folder

    @property
    def key(self) -> str:
        """Unique id: two Vortex mods can both ship a 'Foo_P'."""
        return f"{self.staged}/{self.staged_rel}/{self.name}" if self.staged else self.name

    @property
    def utoc(self) -> Path | None:
        return next((f for f in self.files if f.suffix.lower() == ".utoc"), None)

    @property
    def pak(self) -> Path | None:
        return next((f for f in self.files if f.suffix.lower() == ".pak"), None)

    @property
    def is_iostore(self) -> bool:
        return self.utoc is not None

    @property
    def newest(self) -> float:
        return max((f.stat().st_mtime for f in self.files if f.exists()), default=0.0)


def find_pak_mods(paks_dir: Path) -> list[ModPak]:
    mods: dict[tuple[Path, str], ModPak] = {}
    for sub in ("~mods", "LogicMods"):
        d = paks_dir / sub
        if not d.is_dir():
            continue
        for f in d.rglob("*"):
            if f.suffix.lower() in (".pak", ".utoc", ".ucas") and f.is_file():
                key = (f.parent, f.stem)
                rel = f.parent.relative_to(paks_dir).as_posix()
                mods.setdefault(key, ModPak(f.stem, f.parent, rel_folder=rel)).files.append(f)
    return sorted(mods.values(), key=lambda m: (str(m.folder), m.name))


# ---------------------------------------------------------------- extraction
def _link_or_copy(src: Path, dst: Path) -> str:
    try:
        os.link(src, dst)
        return "link"
    except OSError:
        pass
    try:
        os.symlink(src, dst)
        return "symlink"
    except OSError:
        pass
    shutil.copy2(src, dst)
    return "copy"


def stage_with_base(base_paks: Path, extra: list[Path], stage: Path) -> None:
    """A folder retoc can read: the game's containers (hard links) plus `extra` files.
    retoc needs global.utoc for script objects and the base containers to name imports."""
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    kinds = set()
    for f in base_paks.iterdir():
        if f.is_file() and f.suffix.lower() in (".utoc", ".ucas", ".pak", ".sig"):
            kinds.add(_link_or_copy(f, stage / f.name))
    if "copy" in kinds:
        warn("Could not hard-link the game's .utoc/.ucas files (different drive?); copied them instead, which is slow.")
    for f in extra:
        shutil.copy2(f, stage / f.name)


def to_legacy(tools: Tools, source: Path, out_dir: Path, filters: list[str] | None = None) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [tools.require("retoc"), "to-legacy", source, out_dir, "--no-shaders"]
    for f in filters or []:
        cmd += ["--filter", f]
    run(cmd, timeout=3600)


def to_zen(tools: Tools, legacy_dir: Path, out_utoc: Path) -> list[Path]:
    out_utoc.parent.mkdir(parents=True, exist_ok=True)
    run([tools.require("retoc"), "to-zen", legacy_dir, out_utoc, "--version", ENGINE_VERSION], timeout=3600)
    made = [p for p in out_utoc.parent.glob(out_utoc.stem + ".*") if p.suffix.lower() in (".utoc", ".ucas", ".pak")]
    if not any(p.suffix.lower() == ".utoc" for p in made):
        raise ToolError(f"retoc did not produce {out_utoc}")
    return made


def legacy_files(legacy_root: Path, pkg: str) -> list[Path]:
    """All files retoc wrote for one package (.uasset/.umap + .uexp + .ubulk...)."""
    base = legacy_root / pkg
    return [p for p in base.parent.glob(base.name + ".*")] if base.parent.is_dir() else []
