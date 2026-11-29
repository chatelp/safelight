-- Run with: lua5.1 tests/lua/test_result.lua (or luajit). Exits non-zero on failure.
package.path = "plugin/Safelight.lrplugin/?.lua;" .. package.path
local Result = require "Result"

local failures = 0
local function check(name, condition)
    if not condition then
        failures = failures + 1
        io.stderr:write("FAIL " .. name .. "\n")
    end
end

local plain = Result.plainMessage
check("Lightroom's chunk prefix goes",
    plain('[string "Catalog.lua"]:299: state must be to_check, by_hand or validated')
        == "state must be to_check, by_hand or validated")
check("a file prefix goes", plain("Catalog.lua:12: no photo") == "no photo")
check("a plain message stays", plain("Lightroom is busy: try again") == "Lightroom is busy: try again")
check("only the first prefix goes", plain('[string "A.lua"]:1: see B.lua:2: x') == "see B.lua:2: x")
check("not a string", plain({}) ~= nil)

if failures > 0 then
    os.exit(1)
end
print("Lua Result tests passed")
