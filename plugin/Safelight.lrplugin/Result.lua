-- Special results a command handler can return.
local Result = {}

-- A handler that stops because the user cancelled returns Result.cancelled(message).
function Result.cancelled(message)
    return { __safelightCancelled = true, message = message or "Cancelled" }
end

function Result.isCancelled(value)
    return type(value) == "table" and value.__safelightCancelled == true
end

-- A failure that still carries the values a handler read before failing (for History):
-- the router answers COMMAND_FAILED with them.
function Result.failed(message, changes, limited)
    return { __safelightFailed = true, message = message, changes = changes, changes_limited = limited }
end

function Result.isFailed(value)
    return type(value) == "table" and value.__safelightFailed == true
end

-- Cancellation answer for a batch that stopped part way.
function Result.stoppedBatch(result)
    return Result.cancelled(
        "Stopped after " .. tostring(result.updated) .. " of " .. tostring(result.requested) .. " photos"
    )
end

-- The message of an error raised with error("..."), without the position Lua puts in
-- front of it ('[string "Catalog.lua"]:299: ' or 'Catalog.lua:299: '), which means
-- nothing to the user. The plugin's log keeps the full text.
function Result.plainMessage(err)
    local message = tostring(err)
    local stripped = message:gsub('^%[string "[^"]*"%]:%d+: ', "", 1)
    if stripped == message then
        stripped = message:gsub("^[%w_%./%-]+%.lua:%d+: ", "", 1)
    end
    return stripped
end

return Result
