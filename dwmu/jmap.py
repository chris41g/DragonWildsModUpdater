"""Reflection index built from a UE4SS .jmap dump (format: github.com/trumank/jmap).

A jmap lists every reflected object by full path:
    "/Script/Engine.Actor"                    -> {"type": "Class", "super_struct": ..., "properties": [...]}
    "/Script/Engine.Actor:K2_DestroyActor"    -> {"type": "Function", "properties": [params...]}
    "/Game/Foo/BP_Bar.BP_Bar_C"               -> Blueprint class (only if loaded when dumped)

Full jmaps are large, so `JMapIndex.build()` keeps only what the updater needs and the
index is cached next to the dump as <name>.dwmu-index.json.
"""
from __future__ import annotations

import difflib
import json
import os
from pathlib import Path

INDEX_VERSION = 2


class JMapIndex:
    def __init__(self, data: dict):
        # path -> {"t": type, "s": super, "p": {prop: type}, "f": [function names], "e": [enum names]}
        self.objs: dict[str, dict] = data["objs"]
        self.meta: dict = data.get("meta", {})
        self._short: dict[str, list[str]] = {}
        self._members: dict[str, set[str]] = {}
        for path, o in self.objs.items():
            if o["t"] in ("Class", "ScriptStruct", "Enum"):
                self._short.setdefault(short_name(path).lower(), []).append(path)
            for name in o.get("p", {}):
                self._members.setdefault(name, set()).add(path)
            for name in o.get("f", []):
                self._members.setdefault(name, set()).add(path)

    # ------------------------------------------------------------ building
    @classmethod
    def build(cls, jmap_path: str | Path) -> "JMapIndex":
        jmap_path = Path(jmap_path)
        cache = jmap_path.with_suffix(jmap_path.suffix + ".dwmu-index.json")
        if cache.exists() and cache.stat().st_mtime >= jmap_path.stat().st_mtime:
            try:
                data = json.loads(cache.read_text(encoding="utf-8"))
                if data.get("v") == INDEX_VERSION:
                    return cls(data)
            except Exception:
                pass
        with open(jmap_path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        data = cls._compact(raw)
        try:
            cache.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass
        return cls(data)

    @classmethod
    def from_raw(cls, raw: dict) -> "JMapIndex":
        return cls(cls._compact(raw))

    @staticmethod
    def _compact(raw: dict) -> dict:
        objects = raw.get("objects", raw)
        objs: dict[str, dict] = {}
        for path, o in objects.items():
            if not isinstance(o, dict):
                continue
            t = o.get("type")
            if t in ("Class", "ScriptStruct"):
                props = {}
                for p in o.get("properties") or []:
                    if isinstance(p, dict) and p.get("name"):
                        props[p["name"]] = _ptype(p)
                objs[path] = {"t": t, "s": o.get("super_struct"), "p": props, "f": []}
            elif t == "Function":
                params = {}
                for p in o.get("properties") or []:
                    if isinstance(p, dict) and p.get("name"):
                        params[p["name"]] = _ptype(p)
                objs[path] = {"t": t, "p": params}
            elif t == "Enum":
                names = [n[0] if isinstance(n, list) else n for n in (o.get("names") or [])]
                objs[path] = {"t": t, "e": names}
        # attach functions to their owning class
        for path, o in objs.items():
            if o["t"] == "Function" and ":" in path:
                owner = path.rsplit(":", 1)[0]
                if owner in objs and "f" in objs[owner]:
                    objs[owner]["f"].append(path.rsplit(":", 1)[1])
        return {"v": INDEX_VERSION, "meta": raw.get("metadata", {}), "objs": objs}

    # -------------------------------------------------------------- queries
    def has_path(self, path: str) -> bool:
        return path in self.objs

    def classes_named(self, short: str) -> list[str]:
        return self._short.get(short.lower(), [])

    def supers(self, path: str) -> list[str]:
        out, seen = [], set()
        cur = path
        while cur and cur in self.objs and cur not in seen:
            seen.add(cur)
            out.append(cur)
            cur = self.objs[cur].get("s")
        return out

    def props_of(self, path: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for p in reversed(self.supers(path)):
            out.update(self.objs[p].get("p", {}))
        return out

    def funcs_of(self, path: str) -> set[str]:
        out: set[str] = set()
        for p in self.supers(path):
            out.update(self.objs[p].get("f", []))
        return out

    def member_exists(self, name: str) -> bool:
        return name in self._members

    def owners_of(self, name: str) -> set[str]:
        return self._members.get(name, set())

    def prop_exists(self, owner_short: str, prop: str) -> bool | None:
        """True/False if the owner type is known, None if it isn't in the dump."""
        if not owner_short:
            return None
        cands = self.classes_named(owner_short)
        if not cands and owner_short.startswith(("U", "A", "F")):
            cands = self.classes_named(owner_short[1:])
        if not cands:
            return None
        return any(prop in self.props_of(c) for c in cands)

    def all_class_names(self) -> list[str]:
        if not hasattr(self, "_class_names"):
            self._class_names = sorted({short_name(p) for p, o in self.objs.items() if o["t"] in ("Class", "ScriptStruct")})
        return self._class_names


def short_name(path: str) -> str:
    tail = path.rsplit(":", 1)[-1]
    return tail.rsplit(".", 1)[-1]


def _ptype(p: dict) -> str:
    t = p.get("type", "?")
    if t == "StructProperty":
        return f"Struct<{short_name(str(p.get('struct') or ''))}>"
    if t in ("ArrayProperty", "SetProperty") and isinstance(p.get("inner"), dict):
        return f"{t[:-8]}<{_ptype(p['inner'])}>"
    if t in ("ObjectProperty", "ClassProperty", "SoftObjectProperty", "WeakObjectProperty") and p.get("property_class"):
        return f"{t[:-8]}<{short_name(str(p['property_class']))}>"
    if t == "EnumProperty" and p.get("enum"):
        return f"Enum<{short_name(str(p['enum']))}>"
    return t


# ------------------------------------------------------------------ diffing
def find_renames(old: JMapIndex, new: JMapIndex) -> dict[str, list[tuple[str, str, str]]]:
    """Guess member renames per class: {class_path: [(kind, old_name, new_name)]}."""
    out: dict[str, list[tuple[str, str, str]]] = {}
    for path, o in old.objs.items():
        n = new.objs.get(path)
        if not n or o["t"] not in ("Class", "ScriptStruct"):
            continue
        pairs = []
        for kind, key in (("property", "p"), ("function", "f")):
            ov, nv = o.get(key, {}), n.get(key, {})
            removed = [x for x in ov if x not in nv]
            added = [x for x in nv if x not in ov]
            used = set()
            for r in removed:
                best, score = None, 0.0
                for a in added:
                    if a in used:
                        continue
                    if kind == "property" and ov[r] != nv[a]:
                        continue
                    s = difflib.SequenceMatcher(None, r.lower(), a.lower()).ratio()
                    if s > score:
                        best, score = a, s
                if best and score >= 0.6:
                    used.add(best)
                    pairs.append((kind, r, best))
        if pairs:
            out[path] = pairs
    return out


def find_class_renames(old: JMapIndex, new: JMapIndex) -> dict[str, str]:
    removed = [p for p, o in old.objs.items() if o["t"] in ("Class", "ScriptStruct") and p not in new.objs]
    added = [p for p, o in new.objs.items() if o["t"] in ("Class", "ScriptStruct") and p not in old.objs]
    out = {}
    for r in removed:
        rp = set(old.objs[r].get("p", {}))
        best, score = None, 0.0
        for a in added:
            ap = set(new.objs[a].get("p", {}))
            if not rp and not ap:
                continue
            jac = len(rp & ap) / max(1, len(rp | ap))
            nm = difflib.SequenceMatcher(None, short_name(r).lower(), short_name(a).lower()).ratio()
            s = 0.6 * jac + 0.4 * nm
            if s > score:
                best, score = a, s
        if best and score >= 0.75:
            out[r] = best
    return out


def newest_dump(dirs: list[Path], suffix: str) -> Path | None:
    best = None
    for d in dirs:
        if not d or not d.is_dir():
            continue
        for p in d.glob(f"*{suffix}"):
            if best is None or p.stat().st_mtime > best.stat().st_mtime:
                best = p
    return best


def close_matches(name: str, pool: list[str], n: int = 3) -> list[str]:
    return difflib.get_close_matches(name, pool, n=n, cutoff=0.72)


def file_mtime(p: Path) -> float:
    try:
        return os.path.getmtime(p)
    except OSError:
        return 0.0


def lookup(jmap_path: str | Path, text: str, limit: int = 12) -> list[tuple[str, dict]]:
    """Objects in a reflection dump whose path contains `text` (case-insensitive), exact name matches first."""
    with open(jmap_path, encoding="utf-8") as fh:
        raw = json.load(fh)
    objects = raw.get("objects", raw) if isinstance(raw, dict) else {}
    q = text.lower()
    hits = [(p, o) for p, o in objects.items() if isinstance(o, dict) and q in p.lower()]
    hits.sort(key=lambda h: (not h[0].lower().endswith((":" + q, "." + q)), len(h[0])))
    return hits[:limit]
