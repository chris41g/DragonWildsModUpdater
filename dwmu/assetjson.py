"""Helpers for UAssetAPI JSON documents (the format UAssetGUI writes with `tojson`).

Layout facts this module relies on (checked against UAssetAPI source):
  * every object carries "$type": "UAssetAPI.<ns>.<Class>, UAssetAPI"
  * "NameMap" is a list of strings; FNames are written as "Value" or "Value_N"
  * FPackageIndex is a bare int: 0 = null, -(i+1) = Imports[i], (i+1) = Exports[i]
  * Imports have ObjectName / OuterIndex / ClassPackage / ClassName / PackageName
  * Exports have ObjectName / OuterIndex / ClassIndex ... and NormalExport adds "Data"
    (a list of PropertyData); DataTableExport adds "Table": {"Data": [rows]}
  * PropertyData has Name, ArrayIndex, Value (+ type specific fields)
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Iterator

# Property types whose "Value" is an FPackageIndex.
REF_TYPES = {"ObjectPropertyData", "InterfacePropertyData", "WeakObjectPropertyData"}
STRUCT_TYPES = {"StructPropertyData"}
ARRAY_TYPES = {"ArrayPropertyData", "SetPropertyData"}
MAP_TYPES = {"MapPropertyData"}

# Export fields that change on every save and must never count as a difference.
VOLATILE_EXPORT_FIELDS = {
    "SerialSize", "SerialOffset", "ScriptSerializationStartOffset",
    "ScriptSerializationEndOffset", "PackageGuid", "Asset", "Offset",
}
# Fields the merge engine understands; anything else on an export is "payload".
KNOWN_EXPORT_FIELDS = VOLATILE_EXPORT_FIELDS | {
    "$type", "ObjectName", "OuterIndex", "ClassIndex", "SuperIndex", "TemplateIndex",
    "ObjectFlags", "bForcedExport", "bNotForClient", "bNotForServer",
    "IsInheritedInstance", "PackageFlags", "bNotAlwaysLoadedForEditorGame", "bIsAsset",
    "GeneratePublicHash", "Data", "Table", "ObjectGuid", "SerializationControl",
    "Operation", "HasLeadingFourNullBytes", "SerializationBeforeSerializationDependencies",
    "CreateBeforeSerializationDependencies", "SerializationBeforeCreateDependencies",
    "CreateBeforeCreateDependencies", "PublicExportHash", "Padding",
}

_NAME_NUM = re.compile(r"^(.*)_(0|[1-9][0-9]*)$")


class AssetJsonError(Exception):
    pass


def short_type(obj: Any) -> str:
    if not isinstance(obj, dict):
        return ""
    t = obj.get("$type") or ""
    return t.split(",")[0].rsplit(".", 1)[-1]


def name_base(s: str) -> str:
    """FName string -> name-map entry ("Foo_3" is stored as "Foo" with a number)."""
    m = _NAME_NUM.match(s)
    return m.group(1) if m else s


def prop_key(p: dict) -> str:
    name = p.get("Name")
    idx = p.get("ArrayIndex") or 0
    return f"{name}[{idx}]" if idx else str(name)


class AssetDoc:
    """A loaded UAssetAPI JSON document with path resolution helpers."""

    def __init__(self, data: dict, label: str = "asset"):
        self.data = data
        self.label = label
        self.data.setdefault("Imports", [])
        self.data.setdefault("Exports", [])
        self.data.setdefault("NameMap", [])
        self._names = set(self.data["NameMap"])

    # ------------------------------------------------------------------ io
    @classmethod
    def load(cls, path: str | Path, label: str | None = None) -> "AssetDoc":
        with open(path, "r", encoding="utf-8-sig") as fh:
            return cls(json.load(fh), label or Path(path).name)

    def save(self, path: str | Path) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=2, ensure_ascii=False)

    def clone(self) -> "AssetDoc":
        return AssetDoc(copy.deepcopy(self.data), self.label)

    # ------------------------------------------------------------- tables
    @property
    def imports(self) -> list:
        return self.data["Imports"]

    @property
    def exports(self) -> list:
        return self.data["Exports"]

    @property
    def name_map(self) -> list:
        return self.data["NameMap"]

    def has_name(self, s: str) -> bool:
        return s in self._names or name_base(s) in self._names

    def ensure_name(self, s: str | None) -> None:
        if not s or s == "None" or s == "null":
            return
        base = name_base(s)
        if s in self._names or base in self._names:
            return
        self.name_map.append(base)
        self._names.add(base)

    # ---------------------------------------------------------- resolving
    def index_path(self, idx: Any) -> str | None:
        if not isinstance(idx, int) or idx == 0:
            return None
        if idx < 0:
            return self.import_path(-idx - 1)
        return self.export_path(idx - 1)

    def import_path(self, i: int) -> str:
        if i >= len(self.imports):
            raise AssetJsonError(f"{self.label}: import index {i} out of range")
        imp = self.imports[i]
        outer = imp.get("OuterIndex") or 0
        name = str(imp.get("ObjectName"))
        if not outer:
            return name
        outer_path = self.index_path(outer)
        sep = "." if (outer < 0 and not (self.imports[-outer - 1].get("OuterIndex") or 0)) else ":"
        return f"{outer_path}{sep}{name}"

    def export_path(self, i: int) -> str:
        if i >= len(self.exports):
            raise AssetJsonError(f"{self.label}: export index {i} out of range")
        exp = self.exports[i]
        outer = exp.get("OuterIndex") or 0
        name = str(exp.get("ObjectName"))
        if not outer:
            return f"$self.{name}"
        return f"{self.index_path(outer)}:{name}"

    def import_class(self, i: int) -> str:
        imp = self.imports[i]
        return f"{imp.get('ClassPackage')}.{imp.get('ClassName')}"

    def export_class_path(self, i: int) -> str | None:
        return self.index_path(self.exports[i].get("ClassIndex"))

    def find_export(self, path: str) -> int | None:
        """Return the 1-based export index for a $self path."""
        for i in range(len(self.exports)):
            if self.export_path(i) == path:
                return i + 1
        return None

    def find_import(self, path: str, cls: str | None = None) -> int | None:
        for i in range(len(self.imports)):
            if self.import_path(i) == path and (cls is None or self.import_class(i) == cls):
                return -(i + 1)
        return None

    def export_keys(self) -> dict[str, int]:
        """Map export path -> 0-based export index."""
        return {self.export_path(i): i for i in range(len(self.exports))}

    # ------------------------------------------------- cross-doc rebinding
    def ensure_import_from(self, src: "AssetDoc", src_idx: int) -> int:
        """Make sure the import src_idx of `src` exists here; return its index here."""
        i = -src_idx - 1
        path = src.import_path(i)
        cls = src.import_class(i)
        found = self.find_import(path, cls)
        if found is not None:
            return found
        imp = copy.deepcopy(src.imports[i])
        outer = imp.get("OuterIndex") or 0
        if outer > 0:
            raise AssetJsonError(f"import {path} has an export as outer; cannot rebind")
        imp["OuterIndex"] = self.ensure_import_from(src, outer) if outer else 0
        for key in ("ObjectName", "ClassPackage", "ClassName", "PackageName"):
            v = imp.get(key)
            if isinstance(v, str):
                self.ensure_name(v)
        self.imports.append(imp)
        return -len(self.imports)

    def remap_index_from(self, src: "AssetDoc", idx: Any) -> Any:
        if not isinstance(idx, int) or idx == 0:
            return idx
        if idx < 0:
            return self.ensure_import_from(src, idx)
        path = src.export_path(idx - 1)
        found = self.find_export(path)
        if found is None:
            raise AssetJsonError(f"reference to export '{path}' which does not exist in the new base asset")
        return found

    def rebind_from(self, src: "AssetDoc", raw: Any) -> Any:
        """Deep-copy a raw property (or list) from `src` so it is valid inside this doc:
        object references are remapped and every FName it uses is added to the name map."""
        out = copy.deepcopy(raw)
        self._rebind_walk(src, out)
        return out

    def _rebind_walk(self, src: "AssetDoc", node: Any) -> None:
        if isinstance(node, dict):
            t = short_type(node)
            if t in REF_TYPES and isinstance(node.get("Value"), int):
                node["Value"] = self.remap_index_from(src, node["Value"])
            # FDelegate { "Object": idx, "Delegate": name }
            if "Delegate" in node and isinstance(node.get("Object"), int):
                node["Object"] = self.remap_index_from(src, node["Object"])
            for k, v in node.items():
                if k == "$type":
                    continue
                if isinstance(v, str):
                    if src.has_name(v):
                        self.ensure_name(v)
                else:
                    self._rebind_walk(src, v)
        elif isinstance(node, list):
            for v in node:
                if isinstance(v, str):
                    if src.has_name(v):
                        self.ensure_name(v)
                else:
                    self._rebind_walk(src, v)


def iter_strings(node: Any) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for k, v in node.items():
            if k != "$type":
                yield from iter_strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from iter_strings(v)


def export_payload(exp: dict) -> dict:
    """Everything on an export that the property merge does not handle."""
    return {k: v for k, v in exp.items() if k not in KNOWN_EXPORT_FIELDS}
