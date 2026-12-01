-- Run with: lua5.1 tests/lua/test_history.lua (or luajit). Exits non-zero on failure.
-- Develop.settingsBefore / Develop.changes: the values Safelight's History keeps.
package.path = "plugin/Safelight.lrplugin/?.lua;" .. package.path

-- Just enough of the Lightroom SDK to load the modules.
local anything = {}
setmetatable(anything, {
    __index = function() return anything end,
    __call = function() return anything end,
})
local sdk = { LrTasks = { pcall = pcall, sleep = function() end } }
_G.import = function(name) return sdk[name] or anything end
_G._PLUGIN = { path = ".", id = "test" }

local Develop = require "Develop"
local JSON = require "JSON"

local failures = 0
local function check(name, condition)
    if not condition then
        failures = failures + 1
        io.stderr:write("FAIL " .. name .. "\n")
    end
end

local function photo(uuid, settings)
    return {
        settings = settings,
        getDevelopSettings = function(self) return self.settings end,
        getRawMetadata = function(_, key) return key == "uuid" and uuid or nil end,
        getFormattedMetadata = function(_, key) return key == "fileName" and (uuid .. ".dng") or nil end,
    }
end

local a = photo("A", { Exposure2012 = 0, Contrast2012 = 10, ToneCurvePV2012 = { 0, 0, 255, 255 } })
local b = photo("B", { Exposure2012 = 0.5, Contrast2012 = 0 })
local c = photo("C", { Exposure2012 = 1 })
local before = Develop.settingsBefore({ a, b, c })
a.settings = { Exposure2012 = 0.3, Contrast2012 = 10, ToneCurvePV2012 = { 0, 0, 255, 255 },
    MaskGroupBasedCorrections = { { What = "Mask", [7] = math.huge } } }
b.settings = { Exposure2012 = 0.5, Contrast2012 = 0 }
c.settings = { Exposure2012 = 1, ToneCurvePV2012 = { 0, 10, 255, 255 } }
local changes = Develop.changes(before)

check("only the photos that changed", #changes == 2)
local first = changes[1]
check("the photo is named", first.uuid == "A" and first.file_name == "A.dng")
check("a changed value, before and after", first.before.Exposure2012 == 0 and first.after.Exposure2012 == 0.3)
check("an unchanged value is left out", first.before.Contrast2012 == nil and first.after.Contrast2012 == nil)
check("an equal table is unchanged", first.after.ToneCurvePV2012 == nil)
check("a new setting has only an after", first.before.MaskGroupBasedCorrections == nil
    and type(first.after.MaskGroupBasedCorrections) == "table")
check("a changed table is kept", changes[2].after.ToneCurvePV2012[2] == 10)
check("values JSON cannot carry are dropped", pcall(JSON.encode, changes))

-- An array keeps its shape when a value cannot be kept; a huge setting is not kept.
local big = {}
for index = 1, 30000 do
    big[index] = index
end
local d = photo("D", { RetouchInfo = {}, Look = { 1, 2 } })
local before2, limited = Develop.settingsBefore({ d })
check("nothing left out under the limit", limited == nil)
d.settings = { RetouchInfo = big, Look = { 1, function() end } }
local changes2 = Develop.changes(before2)
check("a huge setting is not kept", changes2[1].after.RetouchInfo == "(not kept: too large)")
check("an array keeps its shape", changes2[1].after.Look[2] == false)
check("still JSON", pcall(JSON.encode, changes2))

local many = {}
for index = 1, 1005 do
    many[index] = photo("P" .. index, { Exposure2012 = 0 })
end
local _, left = Develop.settingsBefore(many)
check("photos past 1,000 are counted", left == 5)

if failures > 0 then
    os.exit(1)
end
print("Lua History tests passed")
