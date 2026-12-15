"""UAssetGUI command-line wrapper (asset <-> UAssetAPI JSON)."""
from __future__ import annotations

import filecmp
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .paks import ENGINE_VERSION
from .tools import ToolError, Tools, run

UASSET_VER = "VER_" + ENGINE_VERSION   # VER_UE5_6


def _clipboard() -> str:
    """UAssetGUI's command line puts any exception on the Windows clipboard and exits with code 0."""
    if os.name != "nt":
        return ""
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
                           capture_output=True, text=True, timeout=15)
        text = p.stdout or ""
        return text if ("Exception" in text and " at " in text) else ""
    except Exception:
        return ""


def _reason(p) -> str:
    """The useful part of a .NET crash report (exception type and message, first frame)."""
    text = "\n".join(x for x in ((p.stderr or ""), (p.stdout or "")) if x).strip() or _clipboard().strip()
    if not text:
        return f"exit code {p.returncode}, no error text"
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    keep = [l for l in lines if re.search(r"Exception|Error|No valid|not found|Failed|Unhandled", l)][:3]
    frame = next((l for l in lines if l.startswith("at UAssetAPI")), "")
    out = " | ".join(keep or lines[:2])
    if frame:
        out += f" | {frame}"
    return out[:600]


def to_json(tools: Tools, asset: Path, out_json: Path, mappings: str) -> Path:
    out_json.parent.mkdir(parents=True, exist_ok=True)
    if out_json.exists():
        out_json.unlink()
    p = run([tools.require("UAssetGUI"), "tojson", asset, out_json, UASSET_VER, mappings], timeout=600, check=False)
    if not out_json.exists() or out_json.stat().st_size == 0:
        raise ToolError(f"UAssetGUI could not read {asset.name} with mappings '{mappings}': {_reason(p)}")
    return out_json


def from_json(tools: Tools, json_path: Path, out_asset: Path, mappings: str) -> Path:
    out_asset.parent.mkdir(parents=True, exist_ok=True)
    for f in (out_asset, out_asset.with_suffix(".uexp")):
        if f.exists():
            f.unlink()
    p = run([tools.require("UAssetGUI"), "fromjson", json_path, out_asset, mappings], timeout=600, check=False)
    if not out_asset.exists():
        raise ToolError(f"UAssetGUI could not write {out_asset.name}: {_reason(p)}")
    return out_asset


def roundtrip_ok(tools: Tools, asset: Path, mappings: str) -> tuple[bool, str]:
    """asset -> JSON -> asset must give identical bytes, otherwise merges cannot be trusted."""
    with tempfile.TemporaryDirectory(prefix="dwmu_rt_") as td:
        td = Path(td)
        j = to_json(tools, asset, td / "a.json", mappings)
        out = from_json(tools, j, td / asset.name, mappings)
        same = filecmp.cmp(asset, out, shallow=False)
        uexp_a, uexp_b = asset.with_suffix(".uexp"), out.with_suffix(".uexp")
        if uexp_a.exists():
            same = same and uexp_b.exists() and filecmp.cmp(uexp_a, uexp_b, shallow=False)
        return same, ("identical" if same else "bytes differ after JSON round trip")


def copy_package(files: list[Path], dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.copy2(f, dest_dir / f.name)
