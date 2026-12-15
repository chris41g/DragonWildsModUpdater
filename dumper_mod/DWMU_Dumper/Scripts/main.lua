--[[
  DWMU_Dumper - companion mod for Dragonwilds Mod Updater (dwmu)

  Writes the game's reflection data so dwmu can check mods against the current build:
    * <Game>-<Engine>-<SHA>.jmap   classes, functions, properties (incl. loaded Blueprints)
    * Mappings.usmap                property layouts used to read cooked assets

  It runs once, 20 seconds after you load into a world (so gameplay Blueprints are loaded).
  Press Ctrl+F10 to run it again at any time. Files land in the ue4ss folder.
  When the log shows "[DWMU_Dumper] DONE" you can quit the game.
]]

local AUTO_DELAY_MS = 20000
local busy = false
local autoDone = false

local function say(msg)
    print("[DWMU_Dumper] " .. msg .. "\n")
end

local function try(label, fn)
    local ok, err = pcall(fn)
    if ok then
        say(label .. " written")
    else
        say(label .. " FAILED: " .. tostring(err))
    end
    return ok
end

local function dump()
    if busy then return end
    busy = true
    say("Dumping reflection data. The game may freeze for up to a minute; that's expected.")
    local jmapOk = try("jmap", function() DumpJMAP(true, true) end)   -- include Blueprint types, skip property values
    local usmapOk = try("usmap", function() DumpUSMAP(true) end)
    if not jmapOk then
        -- Older UE4SS builds have no DumpJMAP; the Lua types still let dwmu check names.
        try("Lua types", function() GenerateLuaTypes() end)
    end
    if usmapOk or jmapOk then
        say("DONE - quit the game and run:  dwmu update")
    else
        say("DONE (with errors) - update UE4SS to 4.0 or newer and try again")
    end
    busy = false
end

RegisterKeyBind(Key.F10, { ModifierKey.CONTROL }, function()
    ExecuteInGameThread(dump)
end)

local ok, err = pcall(function()
    RegisterHook("/Script/Engine.PlayerController:ClientRestart", function()
        if autoDone then return end
        autoDone = true
        say("World loaded; dumping in " .. math.floor(AUTO_DELAY_MS / 1000) .. " seconds...")
        ExecuteWithDelay(AUTO_DELAY_MS, function()
            ExecuteInGameThread(dump)
        end)
    end)
end)
if not ok then
    say("Auto-dump hook unavailable (" .. tostring(err) .. "); press Ctrl+F10 once you're in a world.")
end

say("Loaded. Load into a world, or press Ctrl+F10.")
