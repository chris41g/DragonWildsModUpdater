"""Builders for UAssetAPI-format JSON used by the tests (field names match UAssetAPI)."""
from __future__ import annotations

import copy

NS = "UAssetAPI.PropertyTypes.Objects."
SNS = "UAssetAPI.PropertyTypes.Structs."


def T(cls: str, ns: str = NS) -> str:
    return f"{ns}{cls}, UAssetAPI"


def fprop(name, v):
    return {"$type": T("FloatPropertyData"), "Name": name, "ArrayIndex": 0, "IsZero": False, "Value": v}


def iprop(name, v):
    return {"$type": T("IntPropertyData"), "Name": name, "ArrayIndex": 0, "IsZero": False, "Value": v}


def eprop(name, enum_type, v):
    return {"$type": T("EnumPropertyData"), "Name": name, "ArrayIndex": 0, "EnumType": enum_type, "Value": v}


def oprop(name, idx):
    return {"$type": T("ObjectPropertyData"), "Name": name, "ArrayIndex": 0, "Value": idx}


def sprop(name, stype, fields):
    return {"$type": T("StructPropertyData", SNS), "Name": name, "ArrayIndex": 0, "StructType": stype,
            "SerializeNone": True, "Value": fields}


def aprop(name, atype, elems):
    return {"$type": T("ArrayPropertyData"), "Name": name, "ArrayIndex": 0, "ArrayType": atype, "Value": elems}


def mprop(name, pairs):
    return {"$type": T("MapPropertyData"), "Name": name, "ArrayIndex": 0, "KeyType": "NameProperty",
            "ValueType": "IntProperty", "Value": pairs}


def nprop(name, v):
    return {"$type": T("NamePropertyData"), "Name": name, "ArrayIndex": 0, "Value": v}


def imp(obj, outer, cpkg, cname):
    return {"$type": "UAssetAPI.Import, UAssetAPI", "ObjectName": obj, "OuterIndex": outer,
            "ClassPackage": cpkg, "ClassName": cname, "PackageName": None, "bImportOptional": False}


def normal_export(name, class_idx, data, outer=0):
    return {"$type": "UAssetAPI.ExportTypes.NormalExport, UAssetAPI", "ObjectName": name, "OuterIndex": outer,
            "ClassIndex": class_idx, "SuperIndex": 0, "TemplateIndex": 0, "ObjectFlags": "RF_Public",
            "SerialSize": 123, "SerialOffset": 456, "Data": data}


def table_export(name, class_idx, rows):
    e = normal_export(name, class_idx, [])
    e["$type"] = "UAssetAPI.ExportTypes.DataTableExport, UAssetAPI"
    e["Table"] = {"Data": rows}
    return e


def func_export(name, outer, bytecode):
    return {"$type": "UAssetAPI.ExportTypes.FunctionExport, UAssetAPI", "ObjectName": name, "OuterIndex": outer,
            "ClassIndex": 0, "SerialSize": 1, "SerialOffset": 2, "ScriptBytecode": bytecode}


def doc(names, imports, exports):
    return {"Info": "test", "NameMap": list(names), "Imports": imports, "Exports": exports}


def spell_asset(cooldown=10.0, damage=20, rng=(1.0, 5.0), extra=None, icon_first=False, element="ESpell::Water"):
    """A Blueprint CDO-style asset: Default__BP_Spell_C with a few properties."""
    names = ["/Script/CoreUObject", "/Script/Engine", "/Game/Icons/T_Icon", "T_Icon", "Texture2D", "Package",
             "BP_Spell_C", "Default__BP_Spell_C", "Cooldown", "Damage", "Range", "FloatRange", "Min", "Max",
             "Icon", "Element", "ESpell", "ESpell::Water", "ESpell::Fire", "BlueprintGeneratedClass", "None",
             "FloatProperty", "IntProperty", "EnumProperty", "ObjectProperty", "StructProperty"]
    imports = [imp("/Game/Icons/T_Icon", 0, "/Script/CoreUObject", "Package"),
               imp("T_Icon", -1, "/Script/Engine", "Texture2D"),
               imp("/Script/Engine", 0, "/Script/CoreUObject", "Package"),
               imp("BlueprintGeneratedClass", -3, "/Script/CoreUObject", "Class")]
    icon_idx = -2
    if icon_first:   # same imports, different order (as a modder's cook would produce)
        imports = [imports[2], imports[3], imports[0], dict(imports[1], OuterIndex=-3)]
        imports[1] = dict(imports[1], OuterIndex=-1)
        icon_idx = -4
    data = [fprop("Cooldown", cooldown), iprop("Damage", damage),
            sprop("Range", "FloatRange", [fprop("Min", rng[0]), fprop("Max", rng[1])]),
            oprop("Icon", icon_idx), eprop("Element", "ESpell", element)]
    if extra:
        data += extra
    cls_idx = -4 if not icon_first else -2
    return doc(names, imports, [normal_export("Default__BP_Spell_C", cls_idx, data)])


def loot_table(rows: dict, extra_names=()):
    names = ["/Script/CoreUObject", "/Script/Engine", "DataTable", "DT_Loot", "LootRow", "Drop", "XP", "Wolf", "Bear",
             "Class", "Package", "None", *extra_names]
    imports = [imp("/Script/Engine", 0, "/Script/CoreUObject", "Package"),
               imp("DataTable", -1, "/Script/CoreUObject", "Class")]
    raw_rows = []
    for rname, fields in rows.items():
        raw_rows.append(sprop(rname, "LootRow", [iprop(k, v) for k, v in fields.items()]))
    return doc(names, imports, [table_export("DT_Loot", -2, raw_rows)])


def deep(x):
    return copy.deepcopy(x)
