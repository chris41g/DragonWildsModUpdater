"""Markdown + HTML report of an update run."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class AssetResult:
    package: str
    status: str                 # unchanged-base | migrated | merged | copied | blocked | failed
    detail: str = ""
    ops: list = field(default_factory=list)
    notes: list = field(default_factory=list)


@dataclass
class PakResult:
    name: str
    status: str                 # ok-as-is | rebuilt | needs-author | failed | skipped
    detail: str = ""
    assets: list[AssetResult] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    runeschema: str = ""
    rel_folder: str = "~mods"


@dataclass
class Report:
    title: str
    facts: list[tuple[str, str]] = field(default_factory=list)
    checks: list[tuple[str, str]] = field(default_factory=list)      # (level, text)
    lua: list = field(default_factory=list)                          # LuaModReport
    paks: list[PakResult] = field(default_factory=list)
    staged: list[tuple[str, str]] = field(default_factory=list)      # (Vortex staging mod, outcome)
    next_steps: list[str] = field(default_factory=list)

    def markdown(self) -> str:
        L = [f"# {self.title}", ""]
        for k, v in self.facts:
            L.append(f"- **{k}:** {v}")
        if self.checks:
            L += ["", "## Setup checks", ""]
            for lvl, t in self.checks:
                L.append(f"- {'✅' if lvl == 'ok' else '⚠️' if lvl == 'warn' else '❌'} {t}")
        if self.staged:
            L += ["", "## Vortex staging folder", ""]
            for name, text in self.staged:
                L.append(f"- **{name}**: {text}")
        if self.lua:
            L += ["", "## UE4SS Lua mods", ""]
            for r in self.lua:
                state = "no problems found" if not r.findings else f"{r.errors} errors, {r.warnings} warnings"
                fixed = f" (fixed copy with {r.fixes_applied} edits: `{r.fixed_copy}`)" if r.fixed_copy else ""
                L.append(f"### {r.name}: {state}{fixed}")
                for f in r.findings:
                    L.append(f"- **{f.severity}** `{f.file}:{f.line}` {f.message}")
                L.append("")
        if self.paks:
            L += ["", "## Pak mods", ""]
            for p in self.paks:
                L.append(f"### {p.name}: {p.status}")
                if p.detail:
                    L.append(p.detail)
                for o in p.outputs:
                    L.append(f"- output: `{o}`")
                if p.runeschema:
                    L.append(f"- RuneSchema version (experimental): `{p.runeschema}`")
                for a in p.assets:
                    L.append(f"- `{a.package}`: **{a.status}** {a.detail}")
                    for n in a.notes:
                        L.append(f"  - {n}")
                    for op in a.ops[:60]:
                        flag = " ⚠ conflict (update also changed it; mod value used)" if op.conflict else (
                            " ⚠ unverified (no old base to compare)" if op.unverified else "")
                        if op.skipped:
                            flag = f" ✗ not applied: {op.skipped}"
                        L.append(f"  - {op.where()}: {op.old} → **{op.mod}** (game now: {op.new}){flag}")
                    if len(a.ops) > 60:
                        L.append(f"  - ... {len(a.ops) - 60} more")
                L.append("")
        if self.next_steps:
            L += ["", "## Next steps", ""]
            for i, s in enumerate(self.next_steps, 1):
                L.append(f"{i}. {s}")
        return "\n".join(L) + "\n"

    def write(self, out_dir: Path) -> tuple[Path, Path]:
        out_dir.mkdir(parents=True, exist_ok=True)
        md = self.markdown()
        mdp = out_dir / "report.md"
        mdp.write_text(md, encoding="utf-8")
        htp = out_dir / "report.html"
        htp.write_text(_to_html(self.title, md), encoding="utf-8")
        return mdp, htp


def _inline(s: str) -> str:
    s = html.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"`(.+?)`", r"<code>\1</code>", s)
    return s


def _to_html(title: str, md: str) -> str:
    out = []
    for line in md.splitlines():
        if line.startswith("# "):
            out.append(f"<h1>{_inline(line[2:])}</h1>")
            continue
        if line.startswith("## "):
            out.append(f"<h2>{_inline(line[3:])}</h2>")
            continue
        if line.startswith("### "):
            out.append(f"<h3>{_inline(line[4:])}</h3>")
            continue
        m = re.match(r"^(\s*)- (.*)", line)
        if m:
            cls = ' class="sub"' if m.group(1) else ""
            out.append(f"<li{cls}>{_inline(m.group(2))}</li>")
            continue
        m = re.match(r"^\d+\. (.*)", line)
        if m:
            out.append(f"<li class=\"step\">{_inline(m.group(1))}</li>")
            continue
        if line.strip():
            out.append(f"<p>{_inline(line)}</p>")
    body = "\n".join(out)
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>
body{{font:15px/1.5 system-ui,Segoe UI,sans-serif;max-width:1000px;margin:2rem auto;padding:0 1rem;color:#1d1d1f;background:#fafaf7}}
h1{{font-size:1.6rem}} h2{{margin-top:2rem;border-bottom:1px solid #ddd;padding-bottom:.25rem}} h3{{margin:1.2rem 0 .3rem;font-size:1.05rem}}
li{{list-style:none;margin:.15rem 0;padding-left:.2rem}} li.sub{{margin-left:1.6rem;color:#444;font-size:.93em}}
li.step{{list-style:decimal;margin-left:1.4rem}}
code{{background:#eee;padding:0 .25rem;border-radius:3px;font-size:.9em;word-break:break-all}}
@media (prefers-color-scheme: dark){{body{{background:#161617;color:#e8e8e6}} code{{background:#2a2a2c}} li.sub{{color:#bbb}} h2{{border-color:#333}}}}
</style></head><body>
{body}
</body></html>"""
