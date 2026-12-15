import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from dwmu.assetjson import AssetDoc, prop_key  # noqa: E402
from dwmu.merge import apply_ops, diff_assets  # noqa: E402
from fixtures import (fprop, func_export, iprop, loot_table, mprop, normal_export, nprop,  # noqa: E402
                      spell_asset)


def props(doc: AssetDoc, export=0):
    return {prop_key(p): p for p in doc.exports[export]["Data"]}


def val(doc, name, export=0):
    return props(doc, export)[name]["Value"]


def test_three_way_keeps_update_and_mod_changes():
    old = AssetDoc(spell_asset())
    mod = AssetDoc(spell_asset(cooldown=5.0), "mod")
    new = AssetDoc(spell_asset(damage=25, extra=[fprop("CastTime", 1.5)]), "new")
    res = diff_assets(old, mod, new)
    assert not res.blocking
    assert [o.path[-1] for o in res.ops] == ["Cooldown"]
    out = apply_ops(new, mod, res)
    assert val(out, "Cooldown") == 5.0          # mod's change
    assert val(out, "Damage") == 25             # update's change kept
    assert val(out, "CastTime") == 1.5          # update's new property kept


def test_conflict_mod_wins_and_is_flagged():
    old = AssetDoc(spell_asset())
    mod = AssetDoc(spell_asset(cooldown=5.0))
    new = AssetDoc(spell_asset(cooldown=12.0))
    res = diff_assets(old, mod, new)
    assert len(res.ops) == 1 and res.ops[0].conflict
    assert val(apply_ops(new, mod, res), "Cooldown") == 5.0


def test_struct_fields_merge_independently():
    old = AssetDoc(spell_asset(rng=(1.0, 5.0)))
    mod = AssetDoc(spell_asset(rng=(1.0, 9.0)))
    new = AssetDoc(spell_asset(rng=(2.0, 5.0)))
    res = diff_assets(old, mod, new)
    out = apply_ops(new, mod, res)
    rng = {p["Name"]: p["Value"] for p in props(out)["Range"]["Value"]}
    assert rng == {"Min": 2.0, "Max": 9.0}
    assert not any(o.conflict for o in res.ops)


def test_same_change_on_both_sides_is_noop():
    old = AssetDoc(spell_asset())
    res = diff_assets(old, AssetDoc(spell_asset(damage=30)), AssetDoc(spell_asset(damage=30)))
    assert res.ops == []


def test_reference_rebinding_with_different_import_order():
    old = AssetDoc(spell_asset())
    mod_raw = spell_asset(icon_first=True)          # modder's cook: imports in another order
    mod = AssetDoc(mod_raw)
    new = AssetDoc(spell_asset())
    # identical content apart from import order -> no ops
    assert diff_assets(old, mod, new).ops == []
    # now the mod points Icon at a texture the game asset never imported
    mod_raw["NameMap"] += ["/Game/Icons/T_Fire", "T_Fire"]
    mod_raw["Imports"].append({"$type": "UAssetAPI.Import, UAssetAPI", "ObjectName": "/Game/Icons/T_Fire", "OuterIndex": 0,
                               "ClassPackage": "/Script/CoreUObject", "ClassName": "Package", "PackageName": None})
    mod_raw["Imports"].append({"$type": "UAssetAPI.Import, UAssetAPI", "ObjectName": "T_Fire", "OuterIndex": -5,
                               "ClassPackage": "/Script/Engine", "ClassName": "Texture2D", "PackageName": None})
    for p in mod_raw["Exports"][0]["Data"]:
        if p["Name"] == "Icon":
            p["Value"] = -6
    mod = AssetDoc(mod_raw)
    res = diff_assets(old, mod, new)
    out = apply_ops(new, mod, res)
    icon_idx = val(out, "Icon")
    assert out.index_path(icon_idx) == "/Game/Icons/T_Fire.T_Fire"
    assert "T_Fire" in out.name_map and "/Game/Icons/T_Fire" in out.name_map
    assert len(out.imports) == len(new.imports) + 2


def test_new_fname_values_are_added_to_name_map():
    old = AssetDoc(spell_asset())
    mod = AssetDoc(spell_asset(element="ESpell::Fire"))
    new_raw = spell_asset()
    new_raw["NameMap"].remove("ESpell::Fire")
    new = AssetDoc(new_raw)
    out = apply_ops(new, mod, diff_assets(old, mod, new))
    assert val(out, "Element") == "ESpell::Fire"
    assert "ESpell::Fire" in out.name_map


def test_datatable_rows():
    old = AssetDoc(loot_table({"Wolf": {"Drop": 1, "XP": 10}}))
    mod = AssetDoc(loot_table({"Wolf": {"Drop": 3, "XP": 10}}))
    new = AssetDoc(loot_table({"Wolf": {"Drop": 1, "XP": 15}, "Bear": {"Drop": 2, "XP": 40}}))
    res = diff_assets(old, mod, new)
    out = apply_ops(new, mod, res)
    rows = {r["Name"]: {f["Name"]: f["Value"] for f in r["Value"]} for r in out.exports[0]["Table"]["Data"]}
    assert rows == {"Wolf": {"Drop": 3, "XP": 15}, "Bear": {"Drop": 2, "XP": 40}}


def test_mod_added_row_and_deleted_row():
    old = AssetDoc(loot_table({"Wolf": {"Drop": 1}, "Bear": {"Drop": 2}}))
    mod = AssetDoc(loot_table({"Wolf": {"Drop": 1}, "Boar": {"Drop": 9}}, extra_names=("Boar",)))
    new = AssetDoc(loot_table({"Wolf": {"Drop": 1}, "Bear": {"Drop": 2}}))
    out = apply_ops(new, mod, diff_assets(old, mod, new))
    names = [r["Name"] for r in out.exports[0]["Table"]["Data"]]
    assert names == ["Wolf", "Boar"]
    assert "Boar" in out.name_map


def test_two_way_flags_everything_unverified():
    mod = AssetDoc(spell_asset(cooldown=5.0))
    new = AssetDoc(spell_asset(damage=25))
    res = diff_assets(None, mod, new)
    assert {o.path[-1] for o in res.ops} == {"Cooldown", "Damage"}
    assert all(o.unverified for o in res.ops)


def test_mod_resetting_to_default_removes_property():
    old = AssetDoc(spell_asset(extra=[iprop("Charges", 3)]))
    mod = AssetDoc(spell_asset())               # mod set Charges back to default (omitted)
    new = AssetDoc(spell_asset(extra=[iprop("Charges", 3)]))
    out = apply_ops(new, mod, diff_assets(old, mod, new))
    assert "Charges" not in props(out)


def test_blocking_structural_and_bytecode_changes():
    old = AssetDoc(spell_asset())
    m = spell_asset()
    m["Exports"].append(normal_export("NewComponent", -4, [iprop("X", 1)]))
    res = diff_assets(old, AssetDoc(m), AssetDoc(spell_asset()))
    assert any("adds export" in b for b in res.blocking)

    o2, m2 = spell_asset(), spell_asset()
    o2["Exports"].append(func_export("Cast", 0, [{"$type": "UAssetAPI.Kismet.Bytecode.Expressions.EX_Return, UAssetAPI"}]))
    m2["Exports"].append(func_export("Cast", 0, [{"$type": "UAssetAPI.Kismet.Bytecode.Expressions.EX_CallMath, UAssetAPI", "StackNode": 7}]))
    n2 = spell_asset()
    n2["Exports"].append(func_export("Cast", 0, [{"$type": "UAssetAPI.Kismet.Bytecode.Expressions.EX_Return, UAssetAPI"}]))
    res = diff_assets(AssetDoc(o2), AssetDoc(m2), AssetDoc(n2))
    assert any("Blueprint logic" in b for b in res.blocking)


def test_bytecode_with_only_index_differences_is_not_a_logic_change():
    # the mod's cook lists the same imports in another order: T_Icon is import -4 there, -2 in the game
    o, m, n = spell_asset(), spell_asset(icon_first=True), spell_asset()
    bc = lambda i: [{"$type": "UAssetAPI.Kismet.Bytecode.Expressions.EX_Context, UAssetAPI", "ObjectExpression": {"$type": "X", "Value": i}}]
    o["Exports"].append(func_export("Cast", 0, bc(-2)))
    m["Exports"].append(func_export("Cast", 0, bc(-4)))
    n["Exports"].append(func_export("Cast", 0, bc(-2)))
    assert not diff_assets(AssetDoc(o), AssetDoc(m), AssetDoc(n)).blocking
    m2 = spell_asset()
    m2["Exports"].append(func_export("Cast", 0, bc(-4)))            # -4 is a different object here: a real change
    assert diff_assets(AssetDoc(o), AssetDoc(m2), AssetDoc(n)).blocking


def test_schema_veto_skips_removed_property():
    old = AssetDoc(spell_asset(extra=[iprop("Legacy", 1)]))
    mod = AssetDoc(spell_asset(extra=[iprop("Legacy", 5)]))
    new = AssetDoc(spell_asset())
    res = diff_assets(old, mod, new)
    out = apply_ops(new, mod, res, prop_exists=lambda owner, name: name != "Legacy")
    assert "Legacy" not in props(out)
    assert res.ops[0].skipped.startswith("property Legacy no longer exists")


def test_type_change_is_not_applied():
    old = AssetDoc(spell_asset())
    mod = AssetDoc(spell_asset(cooldown=5.0))
    n = spell_asset()
    for p in n["Exports"][0]["Data"]:
        if p["Name"] == "Cooldown":
            p["$type"] = "UAssetAPI.PropertyTypes.Objects.IntPropertyData, UAssetAPI"
            p["Value"] = 10
    new = AssetDoc(n)
    res = diff_assets(old, mod, new)
    apply_ops(new, mod, res)
    assert res.ops and res.ops[0].skipped.startswith("type changed")


def test_map_key_added_by_mod():
    k = lambda s: nprop("Key", s)
    v = lambda i: iprop("Value", i)
    old = AssetDoc(spell_asset(extra=[mprop("Costs", [[k("Rune"), v(1)]])], ))
    mod = AssetDoc(spell_asset(extra=[mprop("Costs", [[k("Rune"), v(1)], [k("Ash"), v(2)]])]))
    new = AssetDoc(spell_asset(extra=[mprop("Costs", [[k("Rune"), v(3)]])]))
    for d in (old, mod, new):
        d.ensure_name("Rune"); d.ensure_name("Key"); d.ensure_name("Value")
    mod.ensure_name("Ash")
    res = diff_assets(old, mod, new)
    out = apply_ops(new, mod, res)
    pairs = {p[0]["Value"]: p[1]["Value"] for p in props(out)["Costs"]["Value"]}
    assert pairs == {"Rune": 3, "Ash": 2}
    assert "Ash" in out.name_map


def test_volatile_fields_ignored():
    a, b = spell_asset(), spell_asset()
    b["Exports"][0]["SerialSize"] = 99999
    b["Exports"][0]["SerialOffset"] = 1
    assert diff_assets(AssetDoc(a), AssetDoc(b), AssetDoc(spell_asset())).ops == []


def test_export_removed_by_update_and_untouched_by_mod_is_dropped():
    """GreaterMagicalMending: 1.1 removed two latent-callback functions the mod only carried along."""
    from fixtures import func_export
    code = [{"$type": "UAssetAPI.Kismet.Bytecode.Expressions.EX_Return, UAssetAPI"}]
    def with_cb(a, body):
        a["Exports"].append(func_export("OnSuccess_861B", 0, body))
        return a
    old = AssetDoc(with_cb(spell_asset(), code))
    mod = AssetDoc(with_cb(spell_asset(cooldown=30.0), code))           # same callback, cooldown edited
    new = AssetDoc(spell_asset())                                        # the update dropped the callback
    res = diff_assets(old, mod, new)
    assert not res.blocking, res.blocking
    assert any("the update removed" in n and "OnSuccess_861B" in n for n in res.notes)
    out = apply_ops(new, mod, res)
    assert {prop_key(p): p for p in out.exports[0]["Data"]}["Cooldown"]["Value"] == 30.0
    # the mod changed that callback: still needs the author
    edited = AssetDoc(with_cb(spell_asset(cooldown=30.0), [{"$type": "UAssetAPI.Kismet.Bytecode.Expressions.EX_CallMath, UAssetAPI"}]))
    res2 = diff_assets(old, edited, new)
    assert any("no longer exists in the updated game asset, and the mod changed it" in b for b in res2.blocking)


# ---------------------------------------------- Blueprint value edits (Better Collect Water)
from fixtures import doc, imp  # noqa: E402

KX = "UAssetAPI.Kismet.Bytecode.Expressions."


def _water_bp(amount=1, fval=1.0, extra_import=False, with_new_func=True, collider="QueryAndProbe", extra_call=False):
    """BP_Water_C with TryAdd(): AddItemByData(item, <amount>, <fval>); a collider sub-object; optionally a
    function the game added later. extra_import shifts every import number, as another cook would."""
    imports = [imp("/Script/Dominion", 0, "/Script/CoreUObject", "Package"),
               imp("AddItemByData", -1, "/Script/CoreUObject", "Function"),
               imp("RemoveItem", -1, "/Script/CoreUObject", "Function")]
    if extra_import:
        imports = [imp("/Script/Extra", 0, "/Script/CoreUObject", "Package")] + \
                  [dict(i, OuterIndex=(i["OuterIndex"] - 1 if i["OuterIndex"] else 0)) for i in imports]
    add = -3 if extra_import else -2
    stmts = [{"$type": KX + "EX_LetBool, UAssetAPI", "AssignmentExpression": {
                 "$type": KX + "EX_Context, UAssetAPI", "Offset": 10,
                 "ContextExpression": {"$type": KX + "EX_FinalFunction, UAssetAPI", "StackNode": add, "Parameters": [
                     {"$type": KX + "EX_IntConst, UAssetAPI", "Value": amount},
                     {"$type": KX + "EX_FloatConst, UAssetAPI", "Value": fval}]}}},
             {"$type": KX + "EX_Jump, UAssetAPI", "CodeOffset": 140 if extra_import else 120}]
    if extra_call:
        stmts.append({"$type": KX + "EX_FinalFunction, UAssetAPI", "StackNode": add - 1, "Parameters": []})
    stmts.append({"$type": KX + "EX_Return, UAssetAPI", "ReturnExpression": {"$type": KX + "EX_Nothing, UAssetAPI"}})
    exports = [normal_export("BP_Water_C", 0, []),
               {"$type": "UAssetAPI.ExportTypes.FunctionExport, UAssetAPI", "ObjectName": "TryAdd", "OuterIndex": 1,
                "ClassIndex": 0, "SerialSize": 1, "SerialOffset": 2, "ScriptBytecode": stmts},
               normal_export("Collider_GEN_VARIABLE", 0, [nprop("CollisionEnabled", collider)], outer=1)]
    if with_new_func:
        exports.append({"$type": "UAssetAPI.ExportTypes.FunctionExport, UAssetAPI", "ObjectName": "GetSkillRequirement",
                        "OuterIndex": 1, "ClassIndex": 0, "SerialSize": 1, "SerialOffset": 2,
                        "ScriptBytecode": [{"$type": KX + "EX_Return, UAssetAPI", "ReturnExpression": {"$type": KX + "EX_Nothing, UAssetAPI"}}]})
    return AssetDoc(doc(["BP_Water_C", "TryAdd", "CollisionEnabled", "QueryAndProbe", "QueryOnly", "None"], imports, exports))


def _values(d):
    fn = next(e for e in d.exports if e["ObjectName"] == "TryAdd")
    return [p["Value"] for p in fn["ScriptBytecode"][0]["AssignmentExpression"]["ContextExpression"]["Parameters"]]


def test_blueprint_value_edit_is_carried_over_and_old_version_leftovers_held_back():
    old = _water_bp()
    mod = _water_bp(amount=50, fval=50.0, extra_import=True, with_new_func=False, collider="QueryOnly")  # made for 0.11
    new = _water_bp()                                                    # 1.1: function unchanged
    res = diff_assets(old, mod, new)
    assert not res.blocking, res.blocking
    assert res.older_version == ["BP_Water_C:GetSkillRequirement"]
    vals = [op for op in res.ops if op.action == "value"]
    assert [(op.old, op.mod) for op in vals] == [("1", "50"), ("1.0", "50.0")]
    assert vals[0].where() == "BP_Water_C :: TryAdd: AddItemByData() argument 1"
    leftover = next(op for op in res.ops if op.action == "set")
    assert "older game version" in leftover.skipped
    out = apply_ops(new, mod, res)
    assert _values(out) == [50, 50.0]
    coll = next(e for e in out.exports if e["ObjectName"] == "Collider_GEN_VARIABLE")
    assert coll["Data"][0]["Value"] == "QueryAndProbe"                  # 1.1's collider kept
    assert any(e["ObjectName"] == "GetSkillRequirement" for e in out.exports)
    # opt in: the leftover is applied too
    res2 = diff_assets(old, mod, new, keep_old_values=True)
    out2 = apply_ops(new, mod, res2)
    assert next(e for e in out2.exports if e["ObjectName"] == "Collider_GEN_VARIABLE")["Data"][0]["Value"] == "QueryOnly"


def test_integer_only_edit_is_no_longer_lost():
    res = diff_assets(_water_bp(), _water_bp(amount=5), _water_bp())
    assert [(op.old, op.mod) for op in res.ops] == [("1", "5")] and not res.blocking


def test_value_edit_blocks_when_the_update_changed_that_function():
    res = diff_assets(_water_bp(), _water_bp(amount=50), _water_bp(extra_call=True))
    assert any("Blueprint logic" in b for b in res.blocking)


def test_real_logic_change_still_blocks():
    res = diff_assets(_water_bp(), _water_bp(extra_call=True), _water_bp())
    assert any("Blueprint logic in: BP_Water_C:TryAdd" in b for b in res.blocking)
