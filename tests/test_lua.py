import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dwmu.jmap import JMapIndex, find_class_renames, find_renames  # noqa: E402
from dwmu.lua_analyzer import analyze_mod, extract_refs, tokenize, write_fixed_copy  # noqa: E402


def jmap(classes: dict) -> dict:
    """classes: path -> {"super": path|None, "props": {name: type}, "funcs": [names]}"""
    objs = {}
    for path, c in classes.items():
        objs[path] = {"type": "Class", "super_struct": c.get("super"),
                      "properties": [{"name": n, "type": t} for n, t in c.get("props", {}).items()]}
        for f in c.get("funcs", []):
            objs[f"{path}:{f}"] = {"type": "Function", "properties": []}
    return {"metadata": {}, "objects": objs}


OLD = jmap({
    "/Script/Engine.Actor": {"props": {"Tags": "ArrayProperty"}, "funcs": ["K2_DestroyActor"]},
    "/Script/Dominion.DomPlayerCharacter": {"super": "/Script/Engine.Actor",
                                           "props": {"StaminaComponent": "ObjectProperty", "MaxStamina": "FloatProperty"},
                                           "funcs": ["GetMaxStamina", "OnSpellCast"]},
    "/Script/Dominion.SpellWheelWidget": {"props": {"Slots": "ArrayProperty"}},
})
NEW = jmap({
    "/Script/Engine.Actor": {"props": {"Tags": "ArrayProperty"}, "funcs": ["K2_DestroyActor"]},
    "/Script/Dominion.DomPlayerCharacter": {"super": "/Script/Engine.Actor",
                                           "props": {"StaminaComponent": "ObjectProperty", "BaseMaxStamina": "FloatProperty"},
                                           "funcs": ["GetBaseMaxStamina", "OnSpellCast"]},
    "/Script/Dominion.SpellRadialWidget": {"props": {"Slots": "ArrayProperty"}},
})

MOD_MAIN = '''
local UEHelpers = require("UEHelpers")
-- RegisterHook("/Script/Dominion.Nope:InComment") must be ignored
--[[ FindFirstOf("AlsoIgnored") ]]
RegisterHook("/Script/Dominion.DomPlayerCharacter:GetMaxStamina", function(self)
    local pc = self:get()
    print(pc.MaxStamina)
end)
NotifyOnNewObject("/Script/Dominion.SpellWheelWidget", function(w)
    print(w:GetFullName())
end)
local wheel = FindFirstOf("SpellWheelWidget")
ExecuteWithDelay(1000, function()
    wheel:SetVisibility(1)
end)
local s = [[/Script/Dominion.DomPlayerCharacter:OnSpellCast]]
'''


def make_mod(tmp: Path, with_shared: bool) -> tuple[Path, Path]:
    mod = tmp / "Mods" / "StaminaMod"
    (mod / "Scripts").mkdir(parents=True)
    (mod / "Scripts" / "main.lua").write_text(MOD_MAIN)
    shared = tmp / "Mods" / "shared"
    shared.mkdir(parents=True)
    if with_shared:
        (shared / "UEHelpers").mkdir()
        (shared / "UEHelpers" / "UEHelpers.lua").write_text("return {}")
    return mod, shared


def test_tokenizer_skips_comments_and_reads_long_strings():
    toks = tokenize(MOD_MAIN)
    strings = [t.text for t in toks if t.kind == "string"]
    assert "/Script/Dominion.Nope:InComment" not in strings
    assert "/Script/Dominion.DomPlayerCharacter:OnSpellCast" in strings
    refs = extract_refs(toks)
    assert any(r.kind == "class" and r.value == "SpellWheelWidget" for r in refs)
    assert not any(r.value == "AlsoIgnored" for r in refs)


def test_renames_detected():
    old, new = JMapIndex.from_raw(OLD), JMapIndex.from_raw(NEW)
    r = find_renames(old, new)["/Script/Dominion.DomPlayerCharacter"]
    assert ("property", "MaxStamina", "BaseMaxStamina") in r
    assert ("function", "GetMaxStamina", "GetBaseMaxStamina") in r
    cr = find_class_renames(old, new)
    assert cr == {"/Script/Dominion.SpellWheelWidget": "/Script/Dominion.SpellRadialWidget"}


def test_analyze_and_fix(tmp_path):
    mod, shared = make_mod(tmp_path, with_shared=True)
    old, new = JMapIndex.from_raw(OLD), JMapIndex.from_raw(NEW)
    rep = analyze_mod(mod, new, old, shared)
    msgs = [f.message for f in rep.findings]
    assert any("GetMaxStamina existed before the update" in m and "GetBaseMaxStamina" in m for m in msgs)
    assert any("'MaxStamina' existed" in m for m in msgs)
    assert any("FindFirstOf(\"SpellWheelWidget\")" in m and "SpellRadialWidget" in m for m in msgs)
    assert any("GetFullName() inside a NotifyOnNewObject" in m for m in msgs)
    assert any("without any :IsValid()" in m for m in msgs)
    assert not any("OnSpellCast" in m for m in msgs)            # still exists -> no finding
    assert not any("require(" in m for m in msgs)                # UEHelpers present
    write_fixed_copy(rep, tmp_path / "out")
    fixed = (tmp_path / "out" / "StaminaMod" / "Scripts" / "main.lua").read_text()
    assert '"/Script/Dominion.DomPlayerCharacter:GetBaseMaxStamina"' in fixed
    assert "pc.BaseMaxStamina" in fixed
    assert 'FindFirstOf("SpellRadialWidget")' in fixed
    assert '"/Script/Dominion.SpellRadialWidget"' in fixed
    assert "InComment" in fixed                                   # comments untouched
    assert (mod / "Scripts" / "main.lua").read_text() == MOD_MAIN  # original untouched


def test_missing_shared_module(tmp_path):
    mod, shared = make_mod(tmp_path, with_shared=False)
    rep = analyze_mod(mod, None, None, shared)
    assert any('require("UEHelpers")' in f.message for f in rep.findings)


def test_incomplete_mod(tmp_path):
    d = tmp_path / "Broken"
    d.mkdir()
    (d / "enabled.txt").write_text("")
    rep = analyze_mod(d, None)
    assert rep.errors == 1 and "incomplete" in rep.findings[0].message


def test_prop_exists_walks_supers():
    new = JMapIndex.from_raw(NEW)
    assert new.prop_exists("DomPlayerCharacter", "Tags") is True
    assert new.prop_exists("DomPlayerCharacter", "MaxStamina") is False
    assert new.prop_exists("UnknownThing", "X") is None
