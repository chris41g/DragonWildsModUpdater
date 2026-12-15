"""Static checks for UE4SS Lua mods.

What it looks for:
  * object paths ("/Script/Mod.Class:Function", "/Game/...") that no longer exist
  * class names passed to FindFirstOf / FindAllOf that no longer exist
  * property / function names the mod uses that existed in the old build but not the new
  * crash patterns seen in Dragonwilds crash dumps (GetFullName in NotifyOnNewObject, ...)
  * missing shared modules (UEHelpers) and missing entry files

Fixes are only applied when there is exactly one confident rename, and only to a copy.
"""
from __future__ import annotations

import difflib
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .jmap import JMapIndex, close_matches, find_class_renames, find_renames, short_name

# ------------------------------------------------------------------- tokenizer
_LONG_OPEN = re.compile(r"\[(=*)\[")


@dataclass
class Tok:
    kind: str     # name | string | number | op | eof
    text: str     # for strings: the decoded value
    line: int
    start: int    # offset of the token in the source
    end: int


def tokenize(src: str) -> list[Tok]:
    toks: list[Tok] = []
    i, n, line = 0, len(src), 1
    while i < n:
        c = src[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c in " \t\r\f\v":
            i += 1
            continue
        if src.startswith("--", i):
            m = _LONG_OPEN.match(src, i + 2)
            if m:
                close = "]" + m.group(1) + "]"
                j = src.find(close, m.end())
                j = n if j < 0 else j + len(close)
            else:
                j = src.find("\n", i)
                j = n if j < 0 else j
            line += src.count("\n", i, j)
            i = j
            continue
        m = _LONG_OPEN.match(src, i)
        if m:
            close = "]" + m.group(1) + "]"
            j = src.find(close, m.end())
            j = n if j < 0 else j
            text = src[m.end():j]
            end = min(n, j + len(close))
            toks.append(Tok("string", text, line, i, end))
            line += src.count("\n", i, end)
            i = end
            continue
        if c in "\"'":
            j = i + 1
            buf = []
            while j < n and src[j] != c:
                if src[j] == "\\" and j + 1 < n:
                    nxt = src[j + 1]
                    buf.append({"n": "\n", "t": "\t", "\\": "\\", '"': '"', "'": "'"}.get(nxt, nxt))
                    j += 2
                    continue
                if src[j] == "\n":
                    break
                buf.append(src[j])
                j += 1
            toks.append(Tok("string", "".join(buf), line, i, min(n, j + 1)))
            i = j + 1
            continue
        if c.isalpha() or c == "_":
            j = i + 1
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            toks.append(Tok("name", src[i:j], line, i, j))
            i = j
            continue
        if c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            m = re.compile(r"0[xX][0-9a-fA-F.]+(?:[pP][+-]?\d+)?|\d*\.?\d+(?:[eE][+-]?\d+)?").match(src, i)
            j = m.end() if m else i + 1
            toks.append(Tok("number", src[i:j], line, i, j))
            i = j
            continue
        for op in ("...", "..", "==", "~=", "<=", ">=", "//", "::", "<<", ">>"):
            if src.startswith(op, i):
                toks.append(Tok("op", op, line, i, i + len(op)))
                i += len(op)
                break
        else:
            toks.append(Tok("op", c, line, i, i + 1))
            i += 1
    toks.append(Tok("eof", "", line, n, n))
    return toks


# ------------------------------------------------------------------ references
PATH_APIS = {"StaticFindObject", "FindObject", "NotifyOnNewObject", "RegisterHook", "LoadAsset",
             "FindObjects", "RegisterCustomEvent"}
CLASS_APIS = {"FindFirstOf", "FindAllOf"}

# Methods/fields provided by UE4SS or Lua itself (never in the game's reflection data).
BUILTIN_MEMBERS = set("""
GetFullName GetFName GetAddress GetClass GetOuter IsValid IsA IsAnyClass IsClass HasAllFlags HasAnyFlags
HasAnyInternalFlags Reflection GetPropertyValue SetPropertyValue IsMappedToObject IsMappedToProperty CallFunction
ProcessConsoleExec type get set GetArrayAddress GetArrayNum GetArrayMax GetArrayDataAddress ForEach Empty
ToString Clear Len Append GetComparisonIndex GetCDO IsChildOf GetSuperStruct ForEachFunction ForEachProperty
GetFunctionFlags SetFunctionFlags ContainerPtrToValuePtr ImportText GetNameByValue ForEachName GetEnumNameByIndex
EditNameAt EditValueAt InsertIntoNames RemoveFromNamesAt SetSharedVariable GetSharedVariable GetPathName
GetStruct GetPropertyClass GetEnum GetInner GetKeyProp GetValueProp GetSize GetOffset_Internal GetWorld
format find gsub sub lower upper match gmatch len rep byte char reverse insert remove concat sort unpack pack
floor ceil abs max min sqrt huge pi random randomseed tointeger fmod modf clock time date getenv exit execute
read write close lines seek flush open create resume yield status wrap running isyieldable codepoint offset
GetPlayerController GetPlayer GetGameplayStatics GetKismetSystemLibrary GetKismetMathLibrary GetGameModeBase
GetGameStateBase GetActorFromHitResult GetPersistentLevel GetWorldSettings GetEngine GetGameInstance
GetGameViewportClient GetWorldContextObject FindFName AddFName
""".split())

UE4SS_GLOBALS = set("""
print FName FText FString StaticFindObject FindFirstOf FindAllOf FindObject FindObjects RegisterKeyBind
IsKeyBindRegistered RegisterHook UnregisterHook ExecuteInGameThread ExecuteAsync ExecuteWithDelay LoopAsync
NotifyOnNewObject RegisterCustomEvent UnregisterCustomEvent RegisterLoadMapPreHook RegisterLoadMapPostHook
RegisterInitGameStatePreHook RegisterInitGameStatePostHook RegisterBeginPlayPreHook RegisterBeginPlayPostHook
RegisterEndPlayPreHook RegisterEndPlayPostHook RegisterProcessConsoleExecPreHook RegisterProcessConsoleExecPostHook
RegisterCallFunctionByNameWithArgumentsPreHook RegisterCallFunctionByNameWithArgumentsPostHook
RegisterULocalPlayerExecPreHook RegisterULocalPlayerExecPostHook RegisterConsoleCommandHandler
RegisterConsoleCommandGlobalHandler StaticConstructObject CreateInvalidObject IterateGameDirectories LoadAsset
DumpAllObjects GenerateSDK GenerateLuaTypes GenerateUHTCompatibleHeaders DumpStaticMeshes DumpAllActors DumpUSMAP
DumpJMAP LoadExport ForEachUObject Key ModifierKey ModRef UEHelpers require
""".split())


@dataclass
class Ref:
    kind: str        # path | class | member
    value: str
    line: int
    tok_index: int
    api: str = ""


@dataclass
class Finding:
    severity: str    # error | warning | info
    file: str
    line: int
    message: str
    fix: tuple[str, str] | None = None     # (old, new) applied when auto-fixing
    tok_index: int = -1


@dataclass
class LuaModReport:
    name: str
    path: Path
    findings: list[Finding] = field(default_factory=list)
    files_checked: int = 0
    fixed_copy: Path | None = None
    fixes_applied: int = 0

    @property
    def errors(self) -> int:
        return sum(1 for f in self.findings if f.severity == "error")

    @property
    def warnings(self) -> int:
        return sum(1 for f in self.findings if f.severity == "warning")


def extract_refs(toks: list[Tok]) -> list[Ref]:
    refs: list[Ref] = []
    for i, t in enumerate(toks):
        if t.kind == "string":
            v = t.text
            prev_api = ""
            if i >= 2 and toks[i - 1].text == "(" and toks[i - 2].kind == "name":
                prev_api = toks[i - 2].text
            elif i >= 1 and toks[i - 1].kind == "name" and toks[i - 1].text in PATH_APIS | CLASS_APIS:
                prev_api = toks[i - 1].text   # FindFirstOf "X" call style
            if v.startswith("/") and v.count("/") >= 2 and " " not in v and "\n" not in v:
                refs.append(Ref("path", v, t.line, i, prev_api))
            elif prev_api in CLASS_APIS and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", v):
                refs.append(Ref("class", v, t.line, i, prev_api))
        elif t.kind == "name" and i >= 1 and toks[i - 1].text in (".", ":"):
            p = toks[i - 2] if i >= 2 else None
            if p is not None and (p.kind == "name" or p.text in (")", "]")):
                refs.append(Ref("member", t.text, t.line, i, toks[i - 1].text))
    return refs


# --------------------------------------------------------------------- lints
BLOCK_OPENERS = {"function", "if", "do"}   # for/while open with "do"; repeat ... until has no "end"


def _callback_spans(toks: list[Tok], api: str) -> list[tuple[int, int]]:
    """Token ranges of `function ... end` bodies passed to api(...)."""
    spans = []
    for i, t in enumerate(toks):
        if not (t.kind == "name" and t.text == api and i + 1 < len(toks) and toks[i + 1].text == "("):
            continue
        depth, j = 0, i + 1
        while j < len(toks) and toks[j].kind != "eof":
            tt = toks[j]
            if tt.text == "(":
                depth += 1
            elif tt.text == ")":
                depth -= 1
                if depth == 0:
                    break
            elif tt.kind == "name" and tt.text == "function":
                k, nest = j + 1, 1
                while k < len(toks) and toks[k].kind != "eof":
                    x = toks[k]
                    if x.kind == "name":
                        if x.text in BLOCK_OPENERS:
                            nest += 1
                        elif x.text == "end":
                            nest -= 1
                            if nest == 0:
                                break
                    k += 1
                spans.append((j, k))
                j = k
            j += 1
    return spans


def lint(toks: list[Tok], fname: str) -> list[Finding]:
    out: list[Finding] = []
    for s, e in _callback_spans(toks, "NotifyOnNewObject"):
        for k in range(s, e):
            t = toks[k]
            if t.kind == "name" and t.text in ("GetFullName", "GetPathName") and toks[k - 1].text == ":":
                out.append(Finding("warning", fname, t.line,
                                   f"{t.text}() inside a NotifyOnNewObject callback. The object may be half-built at that point; "
                                   "this exact pattern crashed Dragonwilds inside UObject::GetPathName. Defer it with "
                                   "ExecuteWithDelay and check :IsValid() first, or avoid it."))
    for api in ("ExecuteWithDelay", "LoopAsync", "ExecuteAsync"):
        for s, e in _callback_spans(toks, api):
            body = toks[s:e]
            uses_objects = any(t.text == ":" for t in body)
            checks = any(t.kind == "name" and t.text == "IsValid" for t in body)
            if uses_objects and not checks:
                out.append(Finding("info", fname, toks[s].line,
                                   f"{api} callback calls methods on objects without any :IsValid() check. Objects cached before "
                                   "a map load or teleport can be destroyed by the time it runs."))
    return out


# -------------------------------------------------------------------- analyze
_RENAME_CACHE: dict[tuple[int, int], tuple] = {}


def _renames_for(old: JMapIndex | None, new: JMapIndex | None) -> tuple[dict, dict, dict, list]:
    """Rename tables are expensive on a full game dump; compute them once per (old, new) pair."""
    key = (id(old), id(new))
    if key not in _RENAME_CACHE:
        renames = find_renames(old, new) if (old and new) else {}
        class_renames = find_class_renames(old, new) if (old and new) else {}
        member_renames: dict[str, set[str]] = {}
        for pairs in renames.values():
            for _kind, a, b in pairs:
                member_renames.setdefault(a, set()).add(b)
        pool = new.all_class_names() if new else []
        _RENAME_CACHE.clear()
        _RENAME_CACHE[key] = (renames, class_renames, member_renames, pool)
    return _RENAME_CACHE[key]


def analyze_mod(mod_dir: Path, new: JMapIndex | None, old: JMapIndex | None = None,
                shared_dir: Path | None = None, packages: set[str] | None = None) -> LuaModReport:
    rep = LuaModReport(mod_dir.name, mod_dir)
    scripts = mod_dir / "Scripts"
    lua_files = sorted(scripts.rglob("*.lua")) if scripts.is_dir() else sorted(mod_dir.rglob("*.lua"))
    has_dll = (mod_dir / "dlls" / "main.dll").exists()
    if not lua_files and not has_dll:
        rep.findings.append(Finding("error", str(mod_dir), 0, "no Scripts/main.lua and no dlls/main.dll: the mod is incomplete; reinstall it"))
        return rep
    if lua_files and not (scripts / "main.lua").exists():
        rep.findings.append(Finding("error", str(scripts), 0, "Scripts/main.lua is missing; UE4SS will not start this mod"))
    if has_dll:
        rep.findings.append(Finding("info", str(mod_dir / "dlls" / "main.dll"), 0,
                                    "C++ mod: it must be rebuilt by its author for the UE4SS version you run (4.0 for game 1.1)."))

    renames, class_renames, member_renames, new_class_pool = _renames_for(old, new)

    for lf in lua_files:
        rep.files_checked += 1
        try:
            src = lf.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            rep.findings.append(Finding("error", str(lf), 0, f"cannot read: {e}"))
            continue
        toks = tokenize(src)
        rel = str(lf.relative_to(mod_dir))
        rep.findings.extend(lint(toks, rel))
        # require() of shared modules
        for i, t in enumerate(toks):
            if t.kind == "name" and t.text == "require":
                j = i + 1 if toks[i + 1].kind == "string" else i + 2
                if j < len(toks) and toks[j].kind == "string":
                    modname = toks[j].text.replace(".", "/")
                    local = (scripts / f"{modname}.lua").exists() or (mod_dir / f"{modname}.lua").exists()
                    shared = shared_dir is not None and ((shared_dir / f"{modname}.lua").exists()
                                                         or (shared_dir / modname / f"{modname}.lua").exists()
                                                         or (shared_dir / modname).is_dir())
                    if not local and not shared and shared_dir is not None:
                        rep.findings.append(Finding("error", rel, t.line,
                                                    f"require(\"{toks[j].text}\") but it is not in the mod or in ue4ss/Mods/shared. "
                                                    "Reinstall UE4SS (the shared folder holds UEHelpers)."))
        if new is None:
            continue
        for r in extract_refs(toks):
            if r.kind == "path":
                _check_path(r, rel, new, old, class_renames, renames, packages, rep)
            elif r.kind == "class":
                if not new.classes_named(r.value):
                    fix = None
                    if old and old.classes_named(r.value):
                        olds = old.classes_named(r.value)
                        moved = [class_renames[o] for o in olds if o in class_renames]
                        if len(moved) == 1:
                            fix = (r.value, short_name(moved[0]))
                    sugg = close_matches(r.value, new_class_pool)
                    msg = f"{r.api}(\"{r.value}\"): no class with that name in the current game"
                    if fix:
                        msg += f"; it was renamed to {fix[1]}"
                    elif sugg:
                        msg += f"; closest: {', '.join(sugg)}"
                    elif not r.value.endswith("_C"):
                        msg += " (Blueprint classes end in _C and only show up in the dump if they were loaded)"
                    sev = "error" if (old and old.classes_named(r.value)) or not r.value.endswith("_C") else "warning"
                    rep.findings.append(Finding(sev, rel, r.line, msg, fix, r.tok_index))
            elif r.kind == "member":
                name = r.value
                if name in BUILTIN_MEMBERS or name in UE4SS_GLOBALS:
                    continue
                if old is not None and old.member_exists(name) and not new.member_exists(name):
                    cands = sorted(member_renames.get(name, set()))
                    owners = ", ".join(sorted(short_name(o) for o in old.owners_of(name))[:4])
                    fix = (name, cands[0]) if len(cands) == 1 else None
                    msg = f"'{name}' existed on {owners} before the update but no longer exists"
                    if cands:
                        msg += f"; renamed to {' or '.join(cands)}"
                    rep.findings.append(Finding("error", rel, r.line, msg, fix, r.tok_index))
    return rep


PARTIAL_MARKERS = ("%", "{", "}", "*", "<", ">", "$")
RUNTIME_PACKAGES = {"/engine/transient", "/script/coreuobject"}   # exist only in memory
_NAME_INDEX: dict[int, dict[str, list[str]]] = {}


def _by_name(packages: set[str]) -> dict[str, list[str]]:
    key = id(packages)
    if key not in _NAME_INDEX:
        idx: dict[str, list[str]] = {}
        for p in packages:
            idx.setdefault(p.rsplit("/", 1)[-1], []).append(p)
        _NAME_INDEX.clear()
        _NAME_INDEX[key] = idx
    return _NAME_INDEX[key]


def _check_path(r: Ref, rel: str, new: JMapIndex, old: JMapIndex | None, class_renames, renames,
                packages: set[str] | None, rep: LuaModReport) -> None:
    v = r.value
    if v.endswith((".", ":", "/")) or any(c in v for c in PARTIAL_MARKERS):
        return                                    # a prefix or template completed at runtime
    if new.has_path(v):
        return
    head_part, _, member = v.partition(":")
    pkg, _, obj = head_part.partition(".")
    if not v.startswith("/Script/"):
        # game content (/Game/..., /<Plugin>/...): check the package exists in the game files
        if packages is None or pkg.lower() in RUNTIME_PACKAGES or pkg.lower().startswith("/temp/"):
            return
        roots = {p.split("/", 2)[1] for p in packages if p.count("/") >= 2}
        root = pkg.split("/", 2)[1].lower() if pkg.count("/") >= 2 else ""
        if root not in roots:
            return                                # not a content path (or a mount we don't know)
        if pkg.lower() in packages:
            return                                # package exists; names inside it can't be checked from the dump
        moved = _by_name(packages).get(pkg.rsplit("/", 1)[-1].lower(), [])
        msg = f"{pkg} is not in the current game files (removed or moved by the update)"
        if len(moved) == 1:
            msg += f"; an asset with that name now lives at {moved[0]}"
        rep.findings.append(Finding("warning", rel, r.line, msg, None, r.tok_index))
        return
    # /Script/... native classes, CDOs, functions
    if obj == "Default__" or not obj:
        return                                    # name appended at runtime
    if not member and re.match(r"E[A-Z]", obj):
        return                                    # an enum (EFoo / EFoo.EFoo): enums aren't in the reflection index
    if obj.startswith("Default__"):
        cls = f"{pkg}.{obj[len('Default__'):]}"
        if new.has_path(cls):
            return
        fix = None
        if old is not None and cls in class_renames and new.has_path(class_renames[cls]):
            fix = (v, f"{pkg}.Default__{short_name(class_renames[cls])}")
        cands = close_matches(short_name(cls), new.all_class_names())
        msg = f"class {cls} (used through its {obj} object) does not exist in the current game"
        msg += f"; renamed to {short_name(class_renames[cls])}" if fix else (f"; closest: {', '.join(cands)}" if cands else "")
        rep.findings.append(Finding("error", rel, r.line, msg, fix, r.tok_index))
        return
    owner = head_part
    fix = None
    if old is not None and old.has_path(v):
        if owner in class_renames:
            newp = class_renames[owner] + (f":{member}" if member else "")
            if new.has_path(newp):
                fix = (v, newp)
        elif member and owner in renames:
            for _k, a, b in renames[owner]:
                if a == member:
                    fix = (v, f"{owner}:{b}")
        msg = f"{v} existed before the update but is gone now"
    else:
        msg = f"{v} does not exist in the current game"
    if fix is None and member and new.has_path(owner):
        cands = close_matches(member, sorted(new.funcs_of(owner) | set(new.props_of(owner))))
        if cands:
            msg += f"; closest on {short_name(owner)}: {', '.join(cands)}"
    elif fix is None and not member:
        cands = close_matches(short_name(v), new.all_class_names())
        if cands:
            msg += f"; closest classes: {', '.join(cands)}"
    if fix:
        msg += f"; renamed to {fix[1]}"
    rep.findings.append(Finding("error", rel, r.line, msg, fix, r.tok_index))


# ------------------------------------------------------------------ fixing
def write_fixed_copy(rep: LuaModReport, out_dir: Path) -> None:
    """Copy the mod to out_dir and apply every finding that carries a confident fix."""
    fixes_by_file: dict[str, list[Finding]] = {}
    for f in rep.findings:
        if f.fix and f.tok_index >= 0:
            fixes_by_file.setdefault(f.file, []).append(f)
    if not fixes_by_file:
        return
    dest = out_dir / rep.name
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(rep.path, dest)
    for rel, fixes in fixes_by_file.items():
        p = dest / rel
        src = p.read_text(encoding="utf-8", errors="replace")
        toks = tokenize(src)
        edits = []
        for f in fixes:
            t = toks[f.tok_index]
            old, new = f.fix
            seg = src[t.start:t.end]
            if old in seg:
                edits.append((t.start, t.end, seg.replace(old, new, 1)))
        for s, e, txt in sorted(edits, reverse=True):
            src = src[:s] + txt + src[e:]
            rep.fixes_applied += 1
        p.write_text(src, encoding="utf-8")
    rep.fixed_copy = dest


def suggest(name: str, pool: list[str]) -> list[str]:
    return difflib.get_close_matches(name, pool, n=3, cutoff=0.7)
