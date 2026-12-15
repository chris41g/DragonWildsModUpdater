"""Finding the game, its build id and its folder layout."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

APP_ID = "1374490"        # RuneScape: Dragonwilds on Steam
DEPOT_ID = "1374491"      # Windows 64-bit depot
PROJECT = "RSDragonwilds"


def parse_vdf(text: str) -> dict:
    """Minimal Valve KeyValues parser (enough for libraryfolders.vdf / appmanifest)."""
    tokens = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    stack: list[dict] = [{}]
    key = None
    for s, brace in tokens:
        if brace == "{":
            d: dict = {}
            stack[-1][key] = d
            stack.append(d)
            key = None
        elif brace == "}":
            stack.pop()
            key = None
        elif key is None:
            key = s
        else:
            stack[-1][key] = s.replace("\\\\", "\\")
            key = None
    return stack[0]


def steam_root() -> Path | None:
    if os.name == "nt":
        try:
            import winreg
            for hive, sub in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                              (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
                try:
                    with winreg.OpenKey(hive, sub) as k:
                        for val in ("SteamPath", "InstallPath"):
                            try:
                                p = Path(winreg.QueryValueEx(k, val)[0])
                                if p.exists():
                                    return p
                            except OSError:
                                pass
                except OSError:
                    pass
        except ImportError:
            pass
        for p in (Path(r"C:\Program Files (x86)\Steam"), Path(r"C:\Program Files\Steam")):
            if p.exists():
                return p
    else:
        for p in (Path.home() / ".steam/steam", Path.home() / ".local/share/Steam"):
            if p.exists():
                return p
    return None


def steam_libraries(root: Path) -> list[Path]:
    libs = [root]
    vdf = root / "steamapps" / "libraryfolders.vdf"
    if vdf.exists():
        data = parse_vdf(vdf.read_text(encoding="utf-8", errors="ignore"))
        for v in (data.get("libraryfolders") or {}).values():
            if isinstance(v, dict) and v.get("path"):
                libs.append(Path(v["path"]))
    return list(dict.fromkeys(libs))


@dataclass
class Game:
    root: Path                         # ...\steamapps\common\<installdir>
    project: Path                      # root\RSDragonwilds
    platform: str = "Win64"            # Win64 (Steam/Epic) or WinGDK (Game Pass)
    manifest: Path | None = None
    build_id: str = "unknown"
    last_updated: int = 0
    extra: dict = field(default_factory=dict)

    @property
    def binaries(self) -> Path:
        return self.project / "Binaries" / self.platform

    @property
    def exe(self) -> Path | None:
        hits = list(self.binaries.glob("*-Shipping.exe"))
        return hits[0] if hits else None

    @property
    def paks(self) -> Path:
        return self.project / "Content" / "Paks"

    @property
    def saved(self) -> Path:
        local = Path(os.environ.get("LOCALAPPDATA", Path.home())) / PROJECT / "Saved"
        return local

    def to_json(self) -> dict:
        return {"root": str(self.root), "project": str(self.project), "platform": self.platform,
                "manifest": str(self.manifest) if self.manifest else None}


def _project_dir(root: Path) -> tuple[Path, str] | None:
    for plat in ("Win64", "WinGDK"):
        for cand in (root / PROJECT, root):
            if (cand / "Binaries" / plat).is_dir() and (cand / "Content" / "Paks").is_dir():
                return cand, plat
    for hit in root.glob("*/Binaries/*/*-Shipping.exe"):
        return hit.parents[2], hit.parent.name
    return None


def load_game(root: Path | str, manifest: Path | None = None) -> Game:
    root = Path(root)
    found = _project_dir(root)
    if not found:
        raise FileNotFoundError(f"{root} does not look like a RuneScape: Dragonwilds install (no {PROJECT}/Binaries and Content/Paks)")
    project, plat = found
    if manifest is None:
        guess = root.parent.parent / f"appmanifest_{APP_ID}.acf"   # steamapps/common/<dir> -> steamapps
        manifest = guess if guess.exists() else None
    g = Game(root=root, project=project, platform=plat, manifest=manifest)
    if manifest and manifest.exists():
        data = parse_vdf(manifest.read_text(encoding="utf-8", errors="ignore")).get("AppState", {})
        g.build_id = data.get("buildid", "unknown")
        g.last_updated = int(data.get("LastUpdated", "0") or 0)
    elif g.exe:
        g.build_id = f"exe-{int(g.exe.stat().st_mtime)}"
    return g


def discover_game() -> Game | None:
    root = steam_root()
    if not root:
        return None
    for lib in steam_libraries(root):
        acf = lib / "steamapps" / f"appmanifest_{APP_ID}.acf"
        if acf.exists():
            data = parse_vdf(acf.read_text(encoding="utf-8", errors="ignore")).get("AppState", {})
            inst = lib / "steamapps" / "common" / data.get("installdir", PROJECT)
            if inst.exists():
                try:
                    return load_game(inst, acf)
                except FileNotFoundError:
                    continue
    return None


def refresh_build(g: Game) -> Game:
    return load_game(g.root, g.manifest)


# ---------------------------------------------------------------- workspace
@dataclass
class Workspace:
    root: Path

    @property
    def config_file(self) -> Path:
        return self.root / "config.json"

    @property
    def tools(self) -> Path:
        return self.root / "tools"

    def build_dir(self, build_id: str) -> Path:
        d = self.root / "builds" / build_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def output(self) -> Path:
        return self.root / "output"

    @property
    def reports(self) -> Path:
        return self.root / "reports"

    @property
    def backups(self) -> Path:
        return self.root / "backups"

    def load_config(self) -> dict:
        if self.config_file.exists():
            return json.loads(self.config_file.read_text(encoding="utf-8"))
        return {}

    def save_config(self, cfg: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.config_file.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

    def snapshots(self) -> list[Path]:
        d = self.root / "builds"
        if not d.is_dir():
            return []
        return sorted((p for p in d.iterdir() if (p / "snapshot.json").exists()),
                      key=lambda p: json.loads((p / "snapshot.json").read_text()).get("created", 0))
