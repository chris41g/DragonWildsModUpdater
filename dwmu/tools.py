"""Locating, installing and running the external tools.

    retoc            IoStore <-> legacy conversion and container listing  (github.com/trumank/retoc)
    UAssetGUI        asset <-> JSON with .usmap mappings                  (github.com/atenfyr/UAssetGUI)
    DepotDownloader  optional: fetch the previous game build you own      (github.com/SteamRE/DepotDownloader)
    marauder         optional: .usmap from game files without running it  (pip install marauder)
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .util import log, warn

GITHUB_TOOLS = {
    "retoc": ("trumank/retoc", ["x86_64-pc-windows-msvc.zip"], "retoc.exe"),
    "UAssetGUI": ("atenfyr/UAssetGUI", ["UAssetGUI.exe"], "UAssetGUI.exe"),
    "DepotDownloader": ("SteamRE/DepotDownloader", ["windows-x64.zip"], "DepotDownloader.exe"),
}


class ToolError(Exception):
    pass


@dataclass
class Tools:
    root: Path

    def path(self, name: str) -> Path | None:
        exe = GITHUB_TOOLS[name][2] if name in GITHUB_TOOLS else name
        cands = [self.root / name / exe, self.root / exe]
        if os.name != "nt":
            cands += [self.root / name / exe.replace(".exe", ""), self.root / exe.replace(".exe", "")]
        for c in cands:
            if c.exists():
                return c
        found = shutil.which(exe) or shutil.which(exe.replace(".exe", ""))
        return Path(found) if found else None

    def require(self, name: str) -> Path:
        p = self.path(name)
        if not p:
            raise ToolError(f"{name} is not installed. Run:  dwmu setup   (or put {GITHUB_TOOLS[name][2]} in {self.root / name})")
        return p

    # ---------------------------------------------------------- installing
    def install(self, name: str, force: bool = False) -> Path:
        if not force and self.path(name):
            return self.path(name)  # type: ignore[return-value]
        repo, patterns, exe = GITHUB_TOOLS[name]
        log(f"Downloading {name} from github.com/{repo} (latest release)...")
        api = f"https://api.github.com/repos/{repo}/releases/latest"
        req = urllib.request.Request(api, headers={"User-Agent": "dwmu", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            rel = json.load(r)
        asset = None
        for pat in patterns:
            asset = next((a for a in rel.get("assets", []) if a["name"].endswith(pat) or a["name"] == pat), None)
            if asset:
                break
        if not asset:
            raise ToolError(f"no Windows download found in {repo} release {rel.get('tag_name')}; download it by hand into {self.root / name}")
        dest = self.root / name
        dest.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(asset["browser_download_url"], headers={"User-Agent": "dwmu"})
        with urllib.request.urlopen(req, timeout=300) as r:
            blob = r.read()
        if asset["name"].endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                z.extractall(dest)
            hits = list(dest.rglob(exe))
            if hits and hits[0].parent != dest:
                shutil.copy2(hits[0], dest / exe)
        else:
            (dest / exe).write_bytes(blob)
        (dest / "VERSION.txt").write_text(f"{rel.get('tag_name')}\n{asset['browser_download_url']}\n")
        log(f"  {name} {rel.get('tag_name')} -> {dest / exe}")
        if name == "UAssetGUI":
            self.uassetgui_portable()
        return dest / exe

    def uassetgui_portable(self) -> Path:
        """Put UAssetGUI in portable mode so mappings live in tools/UAssetGUI/Data/Mappings."""
        data = self.root / "UAssetGUI" / "Data"
        (data / "Mappings").mkdir(parents=True, exist_ok=True)
        cfg = data / "config.json"
        if not cfg.exists() or "UAssetGUI" not in cfg.read_text(errors="ignore"):
            cfg.write_text(json.dumps({"PreferredVersion": 0, "Comment": "UAssetGUI portable config created by dwmu"}))
        return data / "Mappings"

    def install_mappings(self, usmap: Path, name: str) -> str:
        """Copy a .usmap into UAssetGUI's mappings folder and return the name to pass on the CLI."""
        dest = self.uassetgui_portable() / f"{name}.usmap"
        if not dest.exists() or dest.stat().st_size != usmap.stat().st_size:
            shutil.copy2(usmap, dest)
        return name


def run(cmd: list, timeout: int = 1800, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    cmd = [str(c) for c in cmd]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd,
                           encoding="utf-8", errors="replace")
    except FileNotFoundError as e:
        raise ToolError(f"cannot run {cmd[0]}: {e}") from e
    except subprocess.TimeoutExpired as e:
        raise ToolError(f"{Path(cmd[0]).name} timed out after {timeout}s") from e
    if check and p.returncode != 0:
        tail = (p.stderr or p.stdout or "").strip().splitlines()[-8:]
        raise ToolError(f"{Path(cmd[0]).name} {cmd[1] if len(cmd) > 1 else ''} failed (exit {p.returncode}):\n  " + "\n  ".join(tail))
    return p


def marauder_cmd() -> list[str] | None:
    exe = shutil.which("marauder")
    if exe:
        return [exe]
    try:
        import importlib.util
        if importlib.util.find_spec("usmap_generator"):
            return [sys.executable, "-m", "usmap_generator"]
    except Exception:
        pass
    return None


def warn_missing_optional(tools: Tools) -> None:
    if not tools.path("DepotDownloader"):
        warn("DepotDownloader not installed (only needed for fetch-old).")
    if not marauder_cmd():
        warn("marauder not installed (only needed to build mappings for an old build): pip install marauder")
