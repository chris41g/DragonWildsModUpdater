"""Three-way property merge for cooked Unreal assets in UAssetAPI JSON form.

    old base  = the game's asset in the build the mod was made for
    mod       = the mod's version of that asset (same build as old base)
    new base  = the game's asset in the current build

The mod's *intent* is whatever differs between old base and mod. Those differences
are re-applied on top of the new base, so the update's own changes to that asset are
kept. Everything is compared by property name (never by offset), which is why an asset
whose class layout changed can still be merged.

Two-way mode (no old base available) treats every difference between the mod and the
new base as the mod's intent. That can undo some of the update's changes, so those
operations are flagged "unverified" in the report.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from .assetjson import (ARRAY_TYPES, MAP_TYPES, REF_TYPES, STRUCT_TYPES, AssetDoc,
                        AssetJsonError, prop_key, short_type)

MISSING = None  # absent property == default value in unversioned serialization

CODE_EXPORT_TYPES = {"FunctionExport", "ClassExport", "StructExport", "PropertyExport",
                     "FieldExport", "EnumExport", "UserDefinedStructExport"}
TABLE_EXPORT_TYPES = {"DataTableExport"}


# --------------------------------------------------------------------------- nodes
class Node:
    """Canonical (index-free) view of one raw property."""
    __slots__ = ("raw", "kind", "sig", "children", "ptype")

    def __init__(self, raw: dict, kind: str, sig: str, children: Any = None, ptype: str = ""):
        self.raw = raw
        self.kind = kind          # scalar | struct | array | map
        self.sig = sig            # canonical signature used for equality
        self.children = children  # struct: {key: Node}; array: [Node]; map: {keysig: (kNode, vNode, idx)}
        self.ptype = ptype


def _canon_value(v: Any, doc: AssetDoc) -> Any:
    """Opaque values: resolve delegate object indices so equality is index independent."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if k == "Object" and isinstance(x, int) and "Delegate" in v:
                out[k] = doc.index_path(x)
            else:
                out[k] = _canon_value(x, doc)
        return out
    if isinstance(v, list):
        return [_canon_value(x, doc) for x in v]
    return v


def canon(raw: dict, doc: AssetDoc) -> Node:
    t = short_type(raw)
    if t in STRUCT_TYPES:
        kids = {prop_key(c): canon(c, doc) for c in (raw.get("Value") or [])}
        sig = json.dumps(["S", raw.get("StructType"), sorted((k, n.sig) for k, n in kids.items())])
        return Node(raw, "struct", sig, kids, t)
    if t in ARRAY_TYPES:
        kids = [canon(e, doc) for e in (raw.get("Value") or [])]
        sig = json.dumps(["A", t, raw.get("ArrayType"), [n.sig for n in kids]])
        return Node(raw, "array", sig, kids, t)
    if t in MAP_TYPES:
        kids: dict[str, tuple] = {}
        for i, pair in enumerate(raw.get("Value") or []):
            if not isinstance(pair, list) or len(pair) != 2:
                continue
            kn, vn = canon(pair[0], doc), canon(pair[1], doc)
            kids[kn.sig] = (kn, vn, i)
        sig = json.dumps(["M", sorted((k, v[1].sig) for k, v in kids.items())])
        return Node(raw, "map", sig, kids, t)
    if t in REF_TYPES:
        sig = json.dumps(["R", doc.index_path(raw.get("Value"))])
        return Node(raw, "scalar", sig, None, t)
    if t == "BytePropertyData":
        val = raw.get("EnumValue") if raw.get("ByteType") == "FName" else raw.get("Value")
        return Node(raw, "scalar", json.dumps(["B", val]), None, t)
    sig = json.dumps([t, _canon_value(raw.get("Value"), doc), raw.get("IsZero", False) and raw.get("Value") in (None, 0, 0.0, False)],
                     sort_keys=True, default=str)
    return Node(raw, "scalar", sig, None, t)


def canon_props(props: list | None, doc: AssetDoc) -> dict[str, Node]:
    return {prop_key(p): canon(p, doc) for p in (props or []) if isinstance(p, dict)}


def display_value(node: Node | None, doc: AssetDoc | None = None, limit: int = 160) -> str:
    if node is None:
        return "(default)"
    if node.kind == "scalar":
        try:
            v = json.loads(node.sig)
            s = json.dumps(v[1], default=str)
        except Exception:
            s = node.sig
    elif node.kind == "struct":
        s = "{" + ", ".join(f"{k}: {display_value(c, limit=48)}" for k, c in node.children.items()) + "}"
    elif node.kind == "array":
        items = [display_value(c, limit=40) for c in node.children[:6]]
        s = "[" + ", ".join(items) + (f", ... {len(node.children)} total" if len(node.children) > 6 else "") + "]"
    else:
        s = f"{{map, {len(node.children)} entries}}"
    return s if len(s) <= limit else s[: limit - 3] + "..."


# ----------------------------------------------------------------------------- ops
@dataclass
class Op:
    action: str                      # "set" | "remove"
    path: list                       # [export_key, section, key, key...]
    mod_raw: dict | None = None      # raw property from the mod doc (for "set")
    old: str = ""
    mod: str = ""
    new: str = ""
    conflict: bool = False           # update and mod both changed it differently
    unverified: bool = False         # two-way mode guess
    skipped: str = ""                # reason the op could not be applied
    extra: dict = field(default_factory=dict)

    def where(self) -> str:
        exp, section, *rest = self.path
        if section == "Bytecode":
            return f"{exp.replace('$self.', '').rsplit(':', 1)[0]} :: {rest[0]}"
        sect = "" if section == "Data" else f" row {section[1]}"
        return f"{exp.replace('$self.', '')}{sect} :: {'.'.join(str(r) for r in rest)}"


@dataclass
class AssetMergeResult:
    ops: list[Op] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    blocking: list[str] = field(default_factory=list)   # reasons the merge must not be used
    binary: list[str] = field(default_factory=list)     # exports whose raw data the mod replaced
    older_version: list[str] = field(default_factory=list)   # functions the game has that the mod lacks

    @property
    def applied(self) -> list[Op]:
        return [o for o in self.ops if not o.skipped]


# ------------------------------------------------------------------------ diffing
def _same(a: Node | None, b: Node | None) -> bool:
    if a is None or b is None:
        return a is b
    return a.sig == b.sig


def _emit(ops: list, path: list, o, m, n, conflict=False, unverified=False):
    if m is None:
        ops.append(Op("remove", path, None, display_value(o), "(default)", display_value(n),
                      conflict=conflict, unverified=unverified))
    else:
        ops.append(Op("set", path, m.raw, display_value(o), display_value(m), display_value(n),
                      conflict=conflict, unverified=unverified))


def merge_node(o: Node | None, m: Node | None, n: Node | None, path: list, ops: list, two_way: bool) -> None:
    if two_way:
        if _same(m, n):
            return
        if m is not None and n is not None and m.kind == n.kind == "struct" and m.raw.get("StructType") == n.raw.get("StructType"):
            merge_children(None, m.children, n.children, path, ops, two_way)
            return
        _emit(ops, path, None, m, n, unverified=True)
        return

    if _same(m, o):
        return                              # mod didn't touch it
    if _same(n, o):
        _emit(ops, path, o, m, n)           # only the mod changed it
        return
    if _same(m, n):
        return                              # both made the same change
    # Both changed it, differently: descend if we can, else the mod wins (flagged).
    if (o is not None and m is not None and n is not None and o.kind == m.kind == n.kind == "struct"
            and len({o.raw.get("StructType"), m.raw.get("StructType"), n.raw.get("StructType")}) > 1):
        # The update changed the property's struct type. The mod's old-format value can't be written into
        # the new type, so carry its field edits over by name; fields that no longer exist are skipped later.
        before = len(ops)
        merge_children(o.children, m.children, n.children, path, ops, two_way)
        changed = f"{o.raw.get('StructType')} -> {n.raw.get('StructType')}"
        for op in ops[before:]:
            op.extra["type_changed"] = changed
        if len(ops) == before:
            ops.append(Op("set", path, None, display_value(o), display_value(m), display_value(n), conflict=True,
                          skipped=f"the update changed this property's type ({changed}) and none of the mod's edits map onto it"))
        return
    if o is not None and m is not None and n is not None and o.kind == m.kind == n.kind:
        if o.kind == "struct" and o.raw.get("StructType") == m.raw.get("StructType") == n.raw.get("StructType"):
            merge_children(o.children, m.children, n.children, path, ops, two_way)
            return
        if o.kind == "array" and len(o.children) == len(m.children) == len(n.children):
            for i, (oo, mm, nn) in enumerate(zip(o.children, m.children, n.children)):
                merge_node(oo, mm, nn, path + [f"#{i}"], ops, two_way)
            return
        if o.kind == "map":
            keys = set(o.children) | set(m.children)
            if all(k in n.children or k not in o.children for k in keys):
                for k in sorted(keys):
                    oo = o.children.get(k, (None, None, -1))[1]
                    mm = m.children.get(k, (None, None, -1))[1]
                    nn = n.children.get(k, (None, None, -1))[1]
                    if _same(mm, oo):
                        continue
                    if oo is None and nn is None and mm is not None:
                        ops.append(Op("set", path + [f"@{k}"], mm.raw, "(none)", display_value(mm), "(none)",
                                      extra={"key_raw": m.children[k][0].raw}))
                        continue
                    merge_node(oo, mm, nn, path + [f"@{k}"], ops, two_way)
                return
    _emit(ops, path, o, m, n, conflict=True)


def merge_children(O: dict | None, M: dict, N: dict, path: list, ops: list, two_way: bool) -> None:
    keys = list(M.keys()) + [k for k in (O or {}) if k not in M]
    for k in keys:
        merge_node((O or {}).get(k), M.get(k), N.get(k), path + [k], ops, two_way)


# ----------------------------------------------------------------- export helpers
def _sections(doc: AssetDoc, exp: dict) -> dict[Any, list]:
    """Property lists of an export, keyed by section id."""
    out: dict[Any, list] = {}
    if isinstance(exp.get("Data"), list):
        out["Data"] = exp["Data"]
    table = exp.get("Table")
    if isinstance(table, dict) and isinstance(table.get("Data"), list):
        for row in table["Data"]:
            if isinstance(row, dict):
                out[("Row", str(row.get("Name")))] = row
    return out


# Kismet bytecode, compared across files: references are resolved to names (their numbers shift whenever an
# import or export is added), code positions are dropped (the writer recomputes them), values are kept.
CONST_TYPES = {"EX_IntConst", "EX_Int64Const", "EX_UInt64Const", "EX_ByteConst", "EX_IntConstByte",
               "EX_FloatConst", "EX_DoubleConst"}
BOOL_TYPES = {"EX_True", "EX_False"}
_REF_KEYS = {"StackNode", "Struct", "ResolvedOwner", "ClassPtr", "MetaClass", "InterfaceClass"}
_POS_KEYS = {"CodeOffset", "Offset"}


def _ref(doc: AssetDoc, v: int) -> str:
    try:
        return doc.index_path(v) or "null"
    except AssetJsonError:
        return f"#{v}"


def _bc_norm(node: Any, doc: AssetDoc, mask: bool = False) -> Any:
    """Bytecode with references named; with mask=True, literal numbers and booleans become placeholders."""
    if isinstance(node, dict):
        t = short_type(node) if "$type" in node else ""
        if mask and t in CONST_TYPES:
            return [t, "<value>"]
        if mask and t in BOOL_TYPES:
            return ["EX_Bool", "<value>"]
        out = {}
        for k, v in node.items():
            if k == "$type" or k in _POS_KEYS:
                continue
            if isinstance(v, int) and not isinstance(v, bool) and (k in _REF_KEYS or (k == "Value" and t not in CONST_TYPES)):
                out[k] = _ref(doc, v)
            else:
                out[k] = _bc_norm(v, doc, mask)
        return [t, out]
    if isinstance(node, list):
        return [_bc_norm(x, doc, mask) for x in node]
    return node


def _code_signature(doc: AssetDoc, mask: bool = False) -> dict[str, str]:
    sigs = {}
    for i, exp in enumerate(doc.exports):
        if short_type(exp) == "FunctionExport":
            sigs[doc.export_path(i)] = json.dumps(_bc_norm(exp.get("ScriptBytecode"), doc, mask), sort_keys=True, default=str)
    return sigs


def _value_edits(o: Any, m: Any, doc: AssetDoc, path: list, ctx: str, out: list) -> None:
    """Walk two bytecode trees of the same shape; collect (path, type, old value, mod value, where) for literals."""
    if isinstance(o, dict) and isinstance(m, dict):
        to, tm = short_type(o) if "$type" in o else "", short_type(m) if "$type" in m else ""
        if to in CONST_TYPES:
            if o.get("Value") != m.get("Value"):
                out.append((path, to, o.get("Value"), m.get("Value"), ctx))
            return
        if to in BOOL_TYPES:
            if to != tm:
                out.append((path, "bool", to == "EX_True", tm == "EX_True", ctx))
            return
        callee = o.get("VirtualFunctionName") or (_ref(doc, o["StackNode"]).rsplit(".", 1)[-1].rsplit(":", 1)[-1]
                                                   if isinstance(o.get("StackNode"), int) else None)
        for k, v in o.items():
            if k == "$type" or k not in m:
                continue
            if k == "Parameters" and isinstance(v, list) and callee:
                for i, (a, b) in enumerate(zip(v, m[k])):
                    _value_edits(a, b, doc, path + [k, i], f"{callee}() argument {i + 1}", out)
            else:
                _value_edits(v, m[k], doc, path + [k], ctx, out)
    elif isinstance(o, list) and isinstance(m, list):
        for i, (a, b) in enumerate(zip(o, m)):
            _value_edits(a, b, doc, path + [i], ctx, out)


def _at(node: Any, path: list) -> Any:
    for p in path:
        node = node[p]
    return node


def _extras(exp: dict) -> Any:
    return exp.get("Extras")


def _export_unchanged(old: AssetDoc, oexp: dict, mod: AssetDoc, mexp: dict, ocode: str | None, mcode: str | None) -> bool:
    """Is the mod's copy of an export the same as the old game's (so the mod didn't edit it)?"""
    if short_type(oexp) != short_type(mexp) or _extras(oexp) != _extras(mexp) or ocode != mcode:
        return False
    osec, msec = _sections(old, oexp), _sections(mod, mexp)
    if set(osec) != set(msec):
        return False
    for sk in osec:
        a, b = canon_props(osec[sk], old), canon_props(msec[sk], mod)
        if set(a) != set(b) or any(not _same(a[x], b[x]) for x in a):
            return False
    return True


# ------------------------------------------------------------------- top level
OLDER_VERSION_SKIP = ("the mod was made for an older game version, so this may be that version's value rather than "
                      "the mod's change (`--keep-old-values` applies it)")


def diff_assets(old: AssetDoc | None, mod: AssetDoc, new: AssetDoc, keep_old_values: bool = False) -> AssetMergeResult:
    res = AssetMergeResult()
    two_way = old is None
    mod_keys = mod.export_keys()
    new_keys = new.export_keys()
    old_keys = old.export_keys() if old else {}

    # Structural changes the property merge cannot express.
    old_code = _code_signature(old) if old is not None else {}
    mod_code = _code_signature(mod)
    for k in mod_keys:
        if k not in new_keys:
            if old is not None and k not in old_keys:
                res.blocking.append(f"mod adds export {k} (new sub-object or component)")
            elif old is not None and _export_unchanged(old, old.exports[old_keys[k]], mod, mod.exports[mod_keys[k]],
                                                       old_code.get(k), mod_code.get(k)):
                # three-way: the update removed it and the mod never touched it, so follow the update
                res.notes.append(f"the update removed {k.replace('$self.', '')}; the mod didn't change it, so the "
                                 "update's version of the asset is used there")
            else:
                res.blocking.append(f"export {k} no longer exists in the updated game asset"
                                    + ("" if old is None else ", and the mod changed it"))
    older_version: list[str] = []
    if old is not None:
        for k in old_keys:
            if k not in mod_keys and k in new_keys:
                if short_type(old.exports[old_keys[k]]) == "FunctionExport":
                    older_version.append(k.replace("$self.", ""))     # the game added it after the mod was made
                else:
                    res.blocking.append(f"mod removes export {k}")
    if older_version:
        res.notes.append("the mod was made for an older game version than your old copy (it lacks "
                         + ", ".join(older_version[:4]) + ", which the game has had since). Its other differences may be "
                         "leftovers from that version, so only its changes to Blueprint values are applied.")
        res.older_version = older_version

    # Blueprint logic changes. A function whose only difference is literal values (a number or true/false) is
    # merged value by value, provided the update left that function's logic alone.
    if old is not None:
        old_mask, mod_mask = _code_signature(old, mask=True), _code_signature(mod, mask=True)
        new_mask = _code_signature(new, mask=True)
        changed = []
        for k in sorted(mod_code):
            if k in old_code and k not in new_keys:
                continue                                    # reported above (removed by the update)
            if k not in old_code:
                changed.append(k)
                continue
            if old_code[k] == mod_code[k]:
                continue
            if old_mask[k] != mod_mask[k] or new_mask.get(k) != old_mask[k]:
                changed.append(k)
                continue
            oexp, mexp, nexp = old.exports[old_keys[k]], mod.exports[mod_keys[k]], new.exports[new_keys[k]]
            edits: list = []
            _value_edits(oexp.get("ScriptBytecode"), mexp.get("ScriptBytecode"), old, [], "", edits)
            fn = k.replace("$self.", "").rsplit(":", 1)[-1]
            for path, typ, ov, mv, where in edits:
                try:
                    nnode = _at(nexp.get("ScriptBytecode"), path)
                except (KeyError, IndexError, TypeError):
                    changed.append(k)
                    break
                nv = (short_type(nnode) == "EX_True") if typ == "bool" else nnode.get("Value")
                res.ops.append(Op("value", [k, "Bytecode", f"{fn}: {where or 'value'}"], None, json.dumps(ov), json.dumps(mv),
                                  json.dumps(nv), conflict=nv != ov, extra={"bc_path": path, "type": typ, "value": mv}))
        if changed:
            res.blocking.append("mod changes Blueprint logic in: " + ", ".join(c.replace("$self.", "") for c in changed[:8])
                                + (" ..." if len(changed) > 8 else "") + " (needs a re-cook against the new game version)")
    elif any(short_type(e) in CODE_EXPORT_TYPES for e in mod.exports):
        res.notes.append("asset contains Blueprint code; without the old base it is impossible to tell whether the mod changed it. "
                         "Only default values are merged; the update's Blueprint code is kept.")

    for k, mi in mod_keys.items():
        if k not in new_keys:
            continue
        mexp, nexp = mod.exports[mi], new.exports[new_keys[k]]
        oexp = old.exports[old_keys[k]] if old is not None and k in old_keys else None
        if short_type(mexp) in CODE_EXPORT_TYPES:
            continue
        ref_extras = _extras(oexp) if oexp is not None else _extras(nexp)
        if _extras(mexp) != ref_extras:
            res.binary.append(k.replace("$self.", ""))
            continue
        msec, nsec = _sections(mod, mexp), _sections(new, nexp)
        osec = _sections(old, oexp) if oexp is not None else {}
        for sk, mlist in msec.items():
            path = [k, sk]
            if isinstance(sk, tuple):           # DataTable row
                mrow = canon(mlist, mod)
                nrow_raw = nsec.get(sk)
                orow_raw = osec.get(sk) if oexp is not None else None
                if nrow_raw is None:
                    if oexp is not None and orow_raw is not None:
                        res.notes.append(f"row {sk[1]} was removed by the update; the mod's edits to it are dropped")
                        continue
                    res.ops.append(Op("addrow", path, mlist, "(none)", f"<row {sk[1]}>", "(none)", unverified=two_way))
                    continue
                orow = canon(orow_raw, old) if orow_raw is not None else None
                nrow = canon(nrow_raw, new)
                if oexp is not None and orow is None:
                    if not _same(mrow, nrow):
                        res.ops.append(Op("setrow", path, mlist, "(none)", f"<row {sk[1]}>", f"<row {sk[1]}>", conflict=True))
                    continue
                merge_children(orow.children if orow else None, mrow.children, nrow.children,
                               path, res.ops, two_way)
            else:
                merge_children(canon_props(osec.get(sk), old) if oexp is not None else None,
                               canon_props(mlist, mod), canon_props(nsec.get(sk), new),
                               path, res.ops, two_way)
        if oexp is not None:  # rows the mod deleted
            for sk in osec:
                if isinstance(sk, tuple) and sk not in msec and sk in nsec:
                    res.ops.append(Op("delrow", [k, sk], None, f"<row {sk[1]}>", "(deleted)", f"<row {sk[1]}>"))
    if older_version and not keep_old_values:
        for op in res.ops:
            if op.action != "value" and not op.skipped:
                op.skipped = OLDER_VERSION_SKIP
    return res


# ------------------------------------------------------------------ applying ops
class _Missing(Exception):
    pass


def _child_list(raw: dict) -> list:
    t = short_type(raw)
    if t in STRUCT_TYPES:
        raw.setdefault("Value", [])
        if raw["Value"] is None:
            raw["Value"] = []
        return raw["Value"]
    raise _Missing(f"cannot descend into {t}")


def _find_in_list(lst: list, key: str) -> int:
    for i, p in enumerate(lst):
        if isinstance(p, dict) and prop_key(p) == key:
            return i
    return -1


def apply_ops(new: AssetDoc, mod: AssetDoc, result: AssetMergeResult,
              prop_exists: Callable[[str, str], bool | None] | None = None) -> AssetDoc:
    """Apply merge ops onto a copy of `new`. `prop_exists(owner_hint, prop_name)` can veto
    properties that no longer exist in the updated schema (returns None if unknown)."""
    out = new.clone()
    keys = out.export_keys()
    for op in result.ops:
        if op.skipped:
            continue
        try:
            exp_key, section, *rest = op.path
            if exp_key not in keys:
                raise _Missing("export missing")
            exp = out.exports[keys[exp_key]]
            if section == "Bytecode":
                node = _at(exp.get("ScriptBytecode"), op.extra["bc_path"])
                if op.extra["type"] == "bool":
                    node["$type"] = node["$type"].replace("EX_True" if not op.extra["value"] else "EX_False",
                                                          "EX_True" if op.extra["value"] else "EX_False")
                else:
                    if short_type(node) != op.extra["type"]:
                        raise _Missing("the updated function has a different value type there")
                    node["Value"] = op.extra["value"]
                continue
            if section == "Data":
                container_list = exp.setdefault("Data", [])
                if container_list is None:
                    exp["Data"] = container_list = []
                owner = (out.export_class_path(keys[exp_key]) or "").rsplit(".", 1)[-1]
            else:
                table = exp.setdefault("Table", {"Data": []})
                rows = table.setdefault("Data", [])
                rowname = section[1]
                ri = next((i for i, r in enumerate(rows) if str(r.get("Name")) == rowname), -1)
                if op.action in ("addrow", "setrow"):
                    newrow = out.rebind_from(mod, op.mod_raw)
                    if ri >= 0:
                        rows[ri] = newrow
                    else:
                        rows.append(newrow)
                    continue
                if op.action == "delrow":
                    if ri >= 0:
                        rows.pop(ri)
                    continue
                if ri < 0:
                    raise _Missing(f"row {rowname} missing")
                container_list = _child_list(rows[ri])
                owner = str(rows[ri].get("StructType") or "")
            _apply_at(out, mod, container_list, rest, op, prop_exists, owner)
        except (_Missing, AssetJsonError) as e:
            op.skipped = str(e)
        except (KeyError, IndexError, TypeError):
            op.skipped = "the updated asset is laid out differently there"
    return out


def _apply_at(out: AssetDoc, mod: AssetDoc, lst: list, rest: list, op: Op, prop_exists, owner: str = "") -> None:
    key = rest[0]
    if len(rest) == 1:
        idx = _find_in_list(lst, key)
        if op.action == "remove":
            if idx >= 0:
                lst.pop(idx)
            return
        if prop_exists is not None and op.mod_raw is not None:
            ok = prop_exists(owner, str(op.mod_raw.get("Name")))
            if ok is False:
                raise _Missing(f"property {op.mod_raw.get('Name')} no longer exists after the update")
        newraw = None
        if idx >= 0:
            cur = lst[idx]
            if short_type(cur) != short_type(op.mod_raw):
                raise _Missing(f"type changed by the update ({short_type(op.mod_raw)} -> {short_type(cur)})")
            for key in ("StructType", "ArrayType", "EnumType"):
                if key in cur and key in op.mod_raw and cur.get(key) != op.mod_raw.get(key):
                    raise _Missing(f"the update changed this property's {key} ({op.mod_raw.get(key)} -> {cur.get(key)})")
            lst[idx] = out.rebind_from(mod, op.mod_raw)
        else:
            newraw = out.rebind_from(mod, op.mod_raw)
            lst.append(newraw)
        return
    idx = _find_in_list(lst, key)
    if idx < 0:
        raise _Missing(f"{key} missing in new base")
    cur = lst[idx]
    nxt = rest[1]
    t = short_type(cur)
    if isinstance(nxt, str) and nxt.startswith("#") and t in ARRAY_TYPES:
        i = int(nxt[1:])
        arr = cur.get("Value") or []
        if i >= len(arr):
            raise _Missing("array index out of range")
        if len(rest) == 2:
            if op.action == "remove":
                raise _Missing("cannot remove single array element")
            arr[i] = out.rebind_from(mod, op.mod_raw)
            return
        _apply_at(out, mod, _child_list(arr[i]), rest[2:], op, prop_exists, str(arr[i].get("StructType") or ""))
        return
    if isinstance(nxt, str) and nxt.startswith("@") and t in MAP_TYPES:
        ksig = nxt[1:]
        pairs = cur.get("Value") or []
        for pair in pairs:
            if canon(pair[0], out).sig == ksig:
                if len(rest) == 2:
                    if op.action == "remove":
                        pairs.remove(pair)
                    else:
                        pair[1] = out.rebind_from(mod, op.mod_raw)
                    return
                _apply_at(out, mod, _child_list(pair[1]), rest[2:], op, prop_exists, str(pair[1].get("StructType") or ""))
                return
        if op.action == "set" and len(rest) == 2 and op.extra.get("key_raw") is not None:
            pairs.append([out.rebind_from(mod, op.extra["key_raw"]), out.rebind_from(mod, op.mod_raw)])
            cur["Value"] = pairs
            return
        raise _Missing("map key missing")
    _apply_at(out, mod, _child_list(cur), rest[1:], op, prop_exists, str(cur.get("StructType") or ""))
