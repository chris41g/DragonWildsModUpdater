"""UE4SS install detection, version checks and log triage."""
from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .game import Game

# Mods that ship inside the UE4SS download itself; not user mods.
UE4SS_BUNDLED = {"BPModLoaderMod", "BPML_GenericFunctions", "CheatManagerEnablerMod", "ConsoleCommandsMod",
                 "ConsoleEnablerMod", "Keybinds", "LineTraceMod", "SplitScreenMod", "jsbLuaProfilerMod",
                 "shared", "DWMU_Dumper", "ActorDumperMod"}
FRAMEWORKS = {"RuneSchema"}   # install the version made for the new build instead of copying the old one

VERSION_RE = re.compile(r"UE4SS - v(\d+)\.(\d+)\.(\d+)(\S*) - Git SHA #(\w+)")


@dataclass
class UE4SSInstall:
    game: Game
    base: Path | None            # folder holding UE4SS.dll
    layout: str                  # "v4" (ue4ss/ subfolder), "flat" (old), "none"
    proxy: str | None
    version: tuple[int, int, int] | None = None
    version_str: str = ""
    sha: str = ""
    problems: list[str] = field(default_factory=list)

    @property
    def mods_dir(self) -> Path | None:
        return self.base / "Mods" if self.base else None

    @property
    def shared_dir(self) -> Path | None:
        return self.mods_dir / "shared" if self.mods_dir else None

    @property
    def log_file(self) -> Path | None:
        return self.base / "UE4SS.log" if self.base else None


def detect(game: Game) -> UE4SSInstall:
    b = game.binaries
    proxies = [p for p in ("dwmapi.dll", "xinput1_3.dll", "dxgi.dll", "version.dll") if (b / p).exists()]
    sub = b / "ue4ss"
    if (sub / "UE4SS.dll").exists():
        inst = UE4SSInstall(game, sub, "v4", proxies[0] if proxies else None)
        if (b / "UE4SS.dll").exists():
            inst.problems.append("Both Win64\\UE4SS.dll and Win64\\ue4ss\\UE4SS.dll exist: an old UE4SS was left behind. "
                                 "Delete the copy in Win64 itself (keep the ue4ss folder).")
    elif (b / "UE4SS.dll").exists():
        inst = UE4SSInstall(game, b, "flat", proxies[0] if proxies else None)
    else:
        return UE4SSInstall(game, None, "none", proxies[0] if proxies else None,
                            problems=["UE4SS is not installed."] + (
                                [f"A proxy DLL ({', '.join(proxies)}) is present without UE4SS: remove it or reinstall UE4SS."] if proxies else []))
    if "xinput1_3.dll" in proxies:
        inst.problems.append("xinput1_3.dll is from UE4SS 2.x and crashes newer builds. Delete it.")
    if not proxies:
        inst.problems.append("No proxy DLL (dwmapi.dll) next to the game exe, so UE4SS never loads.")
    log = inst.log_file
    if log and log.exists():
        head = log.read_text(encoding="utf-8", errors="replace")[:4000]
        m = VERSION_RE.search(head)
        if m:
            inst.version = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
            inst.version_str = f"{m.group(1)}.{m.group(2)}.{m.group(3)}{m.group(4)}"
            inst.sha = m.group(5)
    return inst


# ------------------------------------------------------------------ mods.txt
def read_mods_txt(mods_dir: Path) -> dict[str, bool]:
    out: dict[str, bool] = {}
    f = mods_dir / "mods.txt"
    if not f.exists():
        return out
    for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.split(";", 1)[0].strip()
        if ":" not in line:
            continue
        name, val = line.rsplit(":", 1)
        out[name.strip()] = val.strip() == "1"
    return out


def set_mod_enabled(mods_dir: Path, name: str, enabled: bool = True) -> None:
    f = mods_dir / "mods.txt"
    lines = f.read_text(encoding="utf-8", errors="replace").splitlines() if f.exists() else []
    newline = f"{name} : {1 if enabled else 0}"
    for i, line in enumerate(lines):
        if line.split(":", 1)[0].strip() == name:
            lines[i] = newline
            break
    else:
        # keep the Keybinds entry last, as UE4SS ships it
        idx = next((i for i, l in enumerate(lines) if l.strip().lower().startswith("keybinds")), len(lines))
        lines.insert(idx, newline)
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")


@dataclass
class LuaModInfo:
    name: str
    path: Path
    enabled: bool
    kind: str      # lua | cpp | lua+cpp | empty


def list_mods(inst: UE4SSInstall) -> list[LuaModInfo]:
    if not inst.mods_dir or not inst.mods_dir.is_dir():
        return []
    txt = read_mods_txt(inst.mods_dir)
    out = []
    for d in sorted(inst.mods_dir.iterdir()):
        if not d.is_dir() or d.name.lower() in ("shared",):
            continue
        lua = (d / "Scripts" / "main.lua").exists()
        cpp = (d / "dlls" / "main.dll").exists()
        kind = "lua+cpp" if lua and cpp else "lua" if lua else "cpp" if cpp else "empty"
        enabled = txt.get(d.name, False) or (d / "enabled.txt").exists()
        out.append(LuaModInfo(d.name, d, enabled, kind))
    return out


# ------------------------------------------------------------------ log triage
ERR_PATTERNS = [
    re.compile(r"attempt to (index|call|compare|perform arithmetic on|concatenate) .*", re.I),
    re.compile(r"module '([^']+)' not found", re.I),
    re.compile(r"\bError\b.*", re.I),
    re.compile(r"Failed to .*", re.I),
    re.compile(r"No function named .*|was not found|Couldn't find|could not find", re.I),
]
MOD_IN_PATH = re.compile(r"[\\/]Mods[\\/]([^\\/]+)[\\/]")
MOD_TAG = re.compile(r"^\[[^\]]*\]\s*\[([^\]]+)\]|\[Lua\]\s*\[([^\]]+)\]")
STARTING = re.compile(r"Starting (Lua|C\+\+) mod '([^']+)'")


@dataclass
class LogTriage:
    started: list[str] = field(default_factory=list)
    errors: dict[str, list[str]] = field(default_factory=dict)
    general: list[str] = field(default_factory=list)


def triage_log(path: Path, max_per_mod: int = 6) -> LogTriage:
    t = LogTriage()
    if not path or not path.exists():
        return t
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = STARTING.search(line)
        if m:
            t.started.append(m.group(2))
            continue
        if not any(p.search(line) for p in ERR_PATTERNS):
            continue
        if "[DWMU_Dumper]" in line or "falling back to '/Script/" in line:
            continue        # our own messages, and UEHelpers' normal start-up fallbacks
        who = None
        mp = MOD_IN_PATH.search(line)
        if mp:
            who = mp.group(1)
        else:
            mt = MOD_TAG.search(line)
            if mt:
                who = mt.group(1) or mt.group(2)
        clean = line.strip()
        if len(clean) > 300:
            clean = clean[:297] + "..."
        if who:
            lst = t.errors.setdefault(who, [])
            if len(lst) < max_per_mod and clean not in lst:
                lst.append(clean)
        elif len(t.general) < 25 and clean not in t.general:
            t.general.append(clean)
    return t


# ------------------------------------------------------------------ dumper mod
def install_dumper(inst: UE4SSInstall, src: Path) -> Path:
    dest = inst.mods_dir / "DWMU_Dumper"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest)
    (dest / "enabled.txt").write_text("")
    set_mod_enabled(inst.mods_dir, "DWMU_Dumper", True)
    return dest


def disable_dumper(inst: UE4SSInstall) -> bool:
    """Turn DWMU_Dumper off (it dumps at every launch otherwise). True if it was on."""
    # works while Vortex has UE4SS itself undeployed too: the dumper lives in the game folder, not in Vortex
    mods = inst.mods_dir or next((d for d in (inst.game.binaries / "ue4ss" / "Mods", inst.game.binaries / "Mods")
                                  if (d / "DWMU_Dumper").is_dir()), None)
    if not mods:
        return False
    d = mods / "DWMU_Dumper"
    if not d.is_dir():
        return False
    was_on = (d / "enabled.txt").exists() or read_mods_txt(mods).get("DWMU_Dumper", False)
    (d / "enabled.txt").unlink(missing_ok=True)
    if "DWMU_Dumper" in read_mods_txt(mods):
        set_mod_enabled(mods, "DWMU_Dumper", False)
    return was_on


def dumper_enabled(inst: UE4SSInstall) -> bool:
    for mods in filter(None, (inst.mods_dir, inst.game.binaries / "ue4ss" / "Mods")):
        d = mods / "DWMU_Dumper"
        if d.is_dir() and ((d / "enabled.txt").exists() or read_mods_txt(mods).get("DWMU_Dumper", False)):
            return True
    return False


# ------------------------------------------------------------------- console
CONSOLE_KEYS = ("ConsoleEnabled", "GuiConsoleEnabled", "GuiConsoleVisible")


def settings_file(inst: UE4SSInstall) -> Path | None:
    return inst.base / "UE4SS-settings.ini" if inst.base else None


def console_state(inst: UE4SSInstall) -> dict[str, str]:
    f = settings_file(inst)
    out: dict[str, str] = {}
    if not f or not f.exists():
        return out
    section = ""
    for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
        t = line.strip()
        if t.startswith("[") and t.endswith("]"):
            section = t[1:-1].strip().lower()
        elif section == "debug" and "=" in t and not t.startswith(";"):
            k, v = (x.strip() for x in t.split("=", 1))
            if k in CONSOLE_KEYS or k == "GraphicsAPI":
                out[k] = v
    return out


def set_console(inst: UE4SSInstall, on: bool, dx11: bool = False) -> Path:
    """Turn UE4SS's console window and GUI console on or off in UE4SS-settings.ini ([Debug] section).
    The file is rewritten in place, so a copy Vortex hard-linked from its staging folder stays linked."""
    f = settings_file(inst)
    if not f:
        raise FileNotFoundError("UE4SS is not installed in the game folder")
    raw = f.read_bytes() if f.exists() else b""
    nl = "\r\n" if b"\r\n" in raw or not raw else "\n"
    lines = raw.decode("utf-8", errors="replace").splitlines()
    want = {k: "1" if on else "0" for k in CONSOLE_KEYS}
    if dx11:
        want["GraphicsAPI"] = "dx11"
    start = next((i for i, ln in enumerate(lines) if ln.strip().lower() == "[debug]"), None)
    if start is None:
        lines += ([""] if lines else []) + ["[Debug]"]
        start = len(lines) - 1
    end = next((i for i in range(start + 1, len(lines)) if lines[i].strip().startswith("[")), len(lines))
    done = set()
    for i in range(start + 1, end):
        t = lines[i].strip()
        if "=" in t and not t.startswith(";"):
            k = t.split("=", 1)[0].strip()
            if k in want:
                lines[i] = f"{k} = {want[k]}"
                done.add(k)
    missing = [f"{k} = {v}" for k, v in want.items() if k not in done]
    lines[end:end] = missing
    data = (nl.join(lines) + nl).encode("utf-8")
    with open(f, "r+b" if f.exists() else "wb") as fh:      # in place: keeps hard links intact
        fh.seek(0)
        fh.write(data)
        fh.truncate()
    return f


def dump_finished_in_log(inst: UE4SSInstall) -> bool:
    log = inst.log_file
    return bool(log and log.exists() and "[DWMU_Dumper] DONE" in log.read_text(encoding="utf-8", errors="replace"))
