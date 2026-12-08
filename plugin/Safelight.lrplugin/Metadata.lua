-- Metadata and keyword commands.
local LrPrefs = import "LrPrefs"
local LrTasks = import "LrTasks"
local Batch = require "Batch"
local Logger = require "Logger"
local Photos = require "Photos"
local Result = require "Result"

local Metadata = {}

-- Friendly field names -> setRawMetadata keys, with a validator for each value.
local function isString(value)
    return type(value) == "string"
end

local FIELDS = {
    rating = { key = "rating", valid = function(v) return type(v) == "number" and v >= 0 and v <= 5 and v % 1 == 0 end },
    pick = { key = "pickStatus", valid = function(v) return v == -1 or v == 0 or v == 1 end },
    label = { key = "colorNameForLabel", valid = function(v)
        return v == "red" or v == "yellow" or v == "green" or v == "blue" or v == "purple" or v == "none"
    end },
    title = { key = "title", valid = isString },
    caption = { key = "caption", valid = isString },
    headline = { key = "headline", valid = isString },
    copyright = { key = "copyright", valid = isString },
    creator = { key = "creator", valid = isString },
    location = { key = "location", valid = isString },
    city = { key = "city", valid = isString },
    state = { key = "stateProvince", valid = isString },
    country = { key = "country", valid = isString },
    country_code = { key = "isoCountryCode", valid = isString },
    event = { key = "event", valid = isString },
    alt_text = { key = "altTextAccessibility", valid = isString },
    extended_description = { key = "extDescrAccessibility", valid = isString },
    gps = { key = "gps", valid = function(v)
        return v == false or (type(v) == "table" and type(v.latitude) == "number" and type(v.longitude) == "number")
    end },
    gps_altitude = { key = "gpsAltitude", valid = function(v) return type(v) == "number" end },
    -- Safelight's own fields (MetadataDefinition.lua).
    validated = { plugin = "validated", valid = function(v) return type(v) == "boolean" end,
        convert = function(v) return v and "yes" or nil end },
    geometry_by = { plugin = "geometry", valid = function(v)
        return v == "safelight" or v == "user" or v == "by_hand" or v == "none"
    end, convert = function(v) return v ~= "none" and v or nil end },
    reject_reason = { plugin = "rejectReason", valid = isString,
        convert = function(v) return v ~= "" and v or nil end },
    -- The color Safelight gave the photo; "user": its color is the user's.
    safelight_label = { plugin = "safelightLabel", valid = function(v)
        return v == "red" or v == "yellow" or v == "green" or v == "blue" or v == "purple"
            or v == "user" or v == "none"
    end, convert = function(v) return v ~= "none" and v or nil end },
}

-- A field's value now, in the words metadata.set takes (for Safelight's History, so a
-- change can be put back): "none" for no color, false for not validated.
local function readField(photo, name, field)
    local value
    if field.plugin then
        value = photo:getPropertyForPlugin(_PLUGIN, field.plugin)
    else
        local ok, raw = LrTasks.pcall(function()
            return photo:getRawMetadata(field.key)
        end)
        if ok then
            value = raw
        else
            local okFormatted, formatted = LrTasks.pcall(function()
                return photo:getFormattedMetadata(field.key)
            end)
            value = okFormatted and formatted or nil
        end
    end
    if name == "validated" then
        return value == "yes"
    end
    if name == "label" or name == "geometry_by" or name == "safelight_label" then
        return (value == nil or value == "") and "none" or value
    end
    if name == "rating" or name == "pick" then
        return tonumber(value) or 0
    end
    if name == "gps" then
        if type(value) == "table" and type(value.latitude) == "number" then
            return { latitude = value.latitude, longitude = value.longitude }
        end
        return false
    end
    if name == "gps_altitude" then
        return tonumber(value)
    end
    return type(value) == "string" and value or ""
end

local function fieldNames()
    local names = {}
    for name, _ in pairs(FIELDS) do
        names[#names + 1] = name
    end
    table.sort(names)
    return table.concat(names, ", ")
end

-- metadata.set {uuids|target, fields = {rating = 4, label = "red", ...}, dry_run?}
function Metadata.set(params, job)
    if type(params.fields) ~= "table" or next(params.fields) == nil then
        error("fields must be a non-empty object. Known fields: " .. fieldNames())
    end
    local changes = {}
    for name, value in pairs(params.fields) do
        local field = FIELDS[name]
        if not field then
            error("Unknown field '" .. tostring(name) .. "'. Known fields: " .. fieldNames())
        end
        if not field.valid(value) then
            error("Invalid value for '" .. name .. "'")
        end
        if field.key == "gps" and value == false then
            value = nil -- removes the location
        end
        if field.convert then
            value = field.convert(value)
        end
        changes[#changes + 1] = { name = name, field = field, key = field.key, plugin = field.plugin, value = value }
    end
    local photos, missing = Photos.resolve(params)
    if params.dry_run then
        return Batch.plan(photos, "Change metadata of " .. #photos .. " photos", missing)
    end
    local function read(photo)
        local values = {}
        for _, change in ipairs(changes) do
            local ok, value = LrTasks.pcall(readField, photo, change.name, change.field)
            values[change.name] = { ok = ok, value = value }
        end
        return values
    end
    local function same(a, b)
        if type(a) == "table" and type(b) == "table" then
            return a.latitude == b.latitude and a.longitude == b.longitude
        end
        return a == b
    end
    -- The values before are read in the write gate, just before the change; the values
    -- after once the gate is closed, when Lightroom shows them (for Safelight's History).
    local before, limited = {}, 0
    local okWrite, result = LrTasks.pcall(Batch.write, "Safelight: Metadata", photos, job, function(photo)
        if #before < 5000 then
            before[#before + 1] = { photo = photo, values = read(photo) }
        else
            limited = limited + 1
        end
        for _, change in ipairs(changes) do
            if change.plugin then
                photo:setPropertyForPlugin(_PLUGIN, change.plugin, change.value)
            else
                photo:setRawMetadata(change.key, change.value)
            end
        end
    end)
    local history = {}
    for _, item in ipairs(before) do
        local after = read(item.photo)
        local old, new, changed = {}, {}, false
        for name, was in pairs(item.values) do
            local now = after[name]
            if was.ok and now.ok and not same(was.value, now.value) then
                old[name], new[name], changed = was.value, now.value, true
            end
        end
        if changed then
            local okName, fileName = LrTasks.pcall(function()
                return item.photo:getFormattedMetadata("fileName")
            end)
            history[#history + 1] = { uuid = Photos.uuid(item.photo),
                file_name = okName and fileName or nil, before = old, after = new }
        end
    end
    limited = limited > 0 and limited or nil
    if not okWrite then -- earlier chunks may have been written: their values go to History
        return Result.failed(result, history, limited)
    end
    result.missing = missing
    result.changes = history
    result.changes_limited = limited
    if result.cancelled then
        local stopped = Result.stoppedBatch(result)
        stopped.changes = history -- the photos changed before it stopped
        stopped.changes_limited = limited
        return stopped
    end
    return result
end

-- -- Safelight's lists: To check and To edit by hand ------------------------------------
-- A photo's To check field names the kinds of change Safelight made that the user checks
-- ("Geometry, White Balance"); its To edit by hand field, the corrections the user makes
-- (after a Revert, or when Safelight left them to the user). The smart collections and
-- the app's lists follow these fields, and Safelight's color shows them: the To check
-- color while there is something to check, else the To edit by hand color while there is
-- something to edit, else none. A color the user gave a photo is never changed.

local COLORS = { red = true, yellow = true, green = true, blue = true, purple = true, none = true }
-- In the order of the To Check list in Settings (src/safelight/changes.py, KINDS).
local KIND_ORDER = { "Geometry", "White Balance", "Exposure", "Profile", "Preset", "Masks",
    "Remove", "Tone", "Color", "Detail" }

local function trim(text)
    return (text:gsub("^%s+", ""):gsub("%s+$", ""))
end

-- The words of a list field ("Geometry, White Balance"), each once.
local function wordsOf(text)
    local out, seen = {}, {}
    if type(text) ~= "string" then
        return out
    end
    for part in text:gmatch("[^,]+") do
        local word = trim(part)
        if word ~= "" and not seen[word:lower()] then
            seen[word:lower()] = true
            out[#out + 1] = word
        end
    end
    return out
end

local function hasWord(list, word)
    for _, each in ipairs(list or {}) do
        if type(each) == "string" and each:lower() == word:lower() then
            return true
        end
    end
    return false
end

local function rank(word)
    for index, kind in ipairs(KIND_ORDER) do
        if kind:lower() == word:lower() then
            return index
        end
    end
    return #KIND_ORDER + 1
end

-- The field's words without `remove`, with `add`, in the order of the To Check list;
-- nil when none is left.
local function changedWords(current, add, remove)
    local list = {}
    for _, word in ipairs(wordsOf(current)) do
        if not hasWord(remove, word) then
            list[#list + 1] = word
        end
    end
    for _, word in ipairs(add or {}) do
        if type(word) == "string" and trim(word) ~= "" and not hasWord(list, word) then
            list[#list + 1] = trim(word)
        end
    end
    local order = {}
    for index, word in ipairs(list) do
        order[word] = rank(word) * 1000 + index
    end
    table.sort(list, function(a, b)
        return order[a] < order[b]
    end)
    return #list > 0 and table.concat(list, ", ") or nil
end

local function labelOf(photo)
    local label = photo:getRawMetadata("colorNameForLabel")
    if label == nil or label == "" or label == "gray" then
        return "none" -- Lightroom reports "gray" for no label
    end
    return label
end

local OWN = { "geometry", "validated", "safelightLabel", "toCheck", "toEdit" }

-- Safelight's fields of one photo (a field Lightroom does not know yet reads as nil).
local function readOwn(photo)
    local own = {}
    for _, name in ipairs(OWN) do
        local ok, value = LrTasks.pcall(function()
            return photo:getPropertyForPlugin(_PLUGIN, name)
        end)
        own[name] = ok and value ~= "" and value or nil
    end
    return own
end

-- Whether the photo's color is one Safelight gave it (or it has none). Photos marked
-- before Safelight recorded its colors count when they have `legacy` and its Geometry field.
local function isSafelightColor(own, label, legacy)
    if label == "none" then
        return true
    end
    if own.safelightLabel == "user" then
        return false
    end
    if own.safelightLabel then
        return label == own.safelightLabel
    end
    return legacy ~= nil and legacy ~= "none" and label == legacy
        and (own.geometry == "safelight" or own.geometry == "by_hand")
end

-- Gives the photo the color of its lists, unless its color is the user's (then recorded
-- as the user's). In a write gate. Returns the photo's color then.
local function recolor(photo, own, labels)
    local label = labelOf(photo)
    if not isSafelightColor(own, label, labels.legacy) then
        if own.safelightLabel ~= "user" then
            photo:setPropertyForPlugin(_PLUGIN, "safelightLabel", "user")
            own.safelightLabel = "user"
        end
        return label
    end
    if own.validated == "yes" then
        return label -- safelight.tidy takes Safelight's color off validated photos
    end
    local want = "none"
    if own.toCheck then
        want = labels.to_check
    elseif own.toEdit then
        want = labels.to_edit
    end
    if want ~= label then
        photo:setRawMetadata("colorNameForLabel", want)
    end
    local record = want ~= "none" and want or nil
    if own.safelightLabel ~= record then
        photo:setPropertyForPlugin(_PLUGIN, "safelightLabel", record)
        own.safelightLabel = record
    end
    return want
end

-- Changes one photo's lists, in a write gate. `change`: add_check, remove_check,
-- add_edit, remove_edit (lists of words), geometry = {from, to} for the Geometry field.
local function setState(photo, own, change, labels)
    local check = changedWords(own.toCheck, change.add_check, change.remove_check)
    local edit = changedWords(own.toEdit, change.add_edit, change.remove_edit)
    if check ~= own.toCheck then
        photo:setPropertyForPlugin(_PLUGIN, "toCheck", check)
    end
    if edit ~= own.toEdit then
        photo:setPropertyForPlugin(_PLUGIN, "toEdit", edit)
    end
    if change.geometry and own.geometry == change.geometry.from then
        photo:setPropertyForPlugin(_PLUGIN, "geometry", change.geometry.to)
        own.geometry = change.geometry.to
    end
    own.toCheck, own.toEdit = check, edit
    return recolor(photo, own, labels)
end

-- What a To check field's words become in the To edit by hand field, and back.
local function toEditChange(words)
    return {
        remove_check = words,
        add_edit = words,
        geometry = hasWord(words, "Geometry") and { from = "safelight", to = "by_hand" } or nil,
    }
end

local function doneChange(words)
    return {
        remove_edit = words,
        geometry = hasWord(words, "Geometry") and { from = "by_hand", to = "user" } or nil,
    }
end

local function checkLabels(labels)
    if type(labels) ~= "table" then
        error("labels are required")
    end
    for _, key in ipairs({ "to_check", "to_edit" }) do
        if not COLORS[labels[key]] then
            error("labels." .. key .. " must be a color or none")
        end
    end
    if labels.legacy ~= nil and not COLORS[labels.legacy] then
        error("labels.legacy must be a color or none")
    end
    return labels
end

-- A list of words; nil when absent ("all" for to_edit and done).
local function wordList(value, name)
    if value == nil then
        return nil
    end
    if type(value) ~= "table" then
        error(name .. " must be a list of words")
    end
    for _, word in ipairs(value) do
        if type(word) ~= "string" then
            error(name .. " must be a list of words")
        end
    end
    return value
end

Metadata.readOwn = readOwn
Metadata.setState = setState
Metadata.checkLabels = checkLabels
Metadata.toEditChange = toEditChange
Metadata.wordsOf = wordsOf

local ACTIONS = {
    check = "Safelight: To Check",
    to_edit = "Safelight: To Edit by Hand",
    done = "Safelight: Mark as Done",
}

-- safelight.state {uuids|target, action, add?, remove?, labels, dry_run?}: changes
-- Safelight's lists. "check": `add` and `remove` the kinds in To check (the hub, after an
-- AI client's edit); "to_edit": moves the kinds `add` (all when absent) from To check to
-- To edit by hand; "done" (Mark as Done): takes the corrections `remove` (all when
-- absent) out of To edit by hand. Develop settings are not changed.
function Metadata.state(params, job)
    local name = ACTIONS[params.action]
    if not name then
        error("action must be check, to_edit or done")
    end
    local labels = checkLabels(params.labels)
    local add, remove = wordList(params.add, "add"), wordList(params.remove, "remove")
    local photos, missing = Photos.resolve(params)
    if params.dry_run then
        local verb = params.action == "done" and "Mark " .. #photos .. " photos as done"
            or "Change Safelight's lists for " .. #photos .. " photos"
        return Batch.plan(photos, verb, missing)
    end
    local result = Batch.write(name, photos, job, function(photo)
        local own = readOwn(photo)
        local change
        if params.action == "check" then
            change = { add_check = add, remove_check = remove }
        elseif params.action == "to_edit" then
            change = toEditChange(add or wordsOf(own.toCheck))
        else
            change = doneChange(remove or wordsOf(own.toEdit))
        end
        setState(photo, own, change, labels)
    end)
    result.missing = missing
    if result.cancelled then
        return Result.stoppedBatch(result)
    end
    return result
end

-- safelight.tidy {validated_label, legacy_label, labels?, check?}: keeps Safelight's
-- colors and lists true to what the user did.
--   * Validated photos lose the color Safelight gave them (or get `validated_label`) and
--     leave its lists; a color the user changed since is left alone and recorded as the
--     user's ("user").
--   * With `labels`, Safelight's colors are also commands (only on photos in its lists):
--     taking the To check color off validates the photo; giving it the To edit by hand
--     color moves it there; taking that color off marks it as done.
--   * Once per catalog, photos straightened before the lists existed join them.
-- `check`: photo ids, of which the validated ones are returned (the app's list).
local function photosWith(catalog, field)
    local ok, found = LrTasks.pcall(function()
        return catalog:findPhotosWithProperty(_PLUGIN.id, field)
    end)
    return ok and found or {}
end

local function batchOwn(catalog, photos, fields)
    local ok, values = LrTasks.pcall(function()
        return catalog:batchGetPropertyForPlugin(photos, _PLUGIN.id, fields)
    end)
    return ok and values or {}
end

local function migrated(catalog)
    local all = LrPrefs.prefsForPlugin().listsMigrated or {}
    return all[catalog:getPath()] == true
end

local function setMigrated(catalog)
    local prefs = LrPrefs.prefsForPlugin()
    local all = prefs.listsMigrated or {}
    all[catalog:getPath()] = true
    prefs.listsMigrated = all
end

function Metadata.tidy(params)
    if not COLORS[params.validated_label] or not COLORS[params.legacy_label] then
        error("validated_label and legacy_label must be colors or none")
    end
    local labels
    if params.labels ~= nil then
        labels = checkLabels(params.labels)
    end
    local catalog = Photos.catalog()
    local migrate = labels ~= nil and not migrated(catalog)
    local fields = { "safelightLabel", "validated", "toCheck", "toEdit", "geometry" }
    local found, seen = {}, {}
    for _, field in ipairs(fields) do
        for _, photo in ipairs(photosWith(catalog, field)) do
            if not seen[photo] then
                seen[photo] = true
                found[#found + 1] = photo
            end
        end
    end
    local plans = {}
    if #found > 0 then
        local own = batchOwn(catalog, found, { "validated", "geometry", "safelightLabel" })
        local lists = batchOwn(catalog, found, { "toCheck", "toEdit" })
        local raw = catalog:batchGetRawMetadata(found, { "colorNameForLabel" }) or {}
        for _, photo in ipairs(found) do
            local values = own[photo] or {}
            local list = lists[photo] or {}
            local toCheck = list.toCheck ~= "" and list.toCheck or nil
            local toEdit = list.toEdit ~= "" and list.toEdit or nil
            local label = (raw[photo] or {}).colorNameForLabel
            if label == nil or label == "" or label == "gray" then
                label = "none"
            end
            local record = values.safelightLabel
            local mine = record
            if not mine and (values.geometry == "safelight" or values.geometry == "by_hand") then
                mine = params.legacy_label ~= "none" and params.legacy_label or nil
                if label ~= mine then
                    mine = nil -- not a color Safelight gave
                end
            end
            if values.validated == "yes" then
                if record == "user" then
                    mine = nil -- the user's color
                elseif record and label ~= record then
                    plans[#plans + 1] = { photo = photo, record = "user" }
                elseif mine then
                    plans[#plans + 1] = { photo = photo, color = mine }
                end
                if toCheck or toEdit then
                    plans[#plans + 1] = { photo = photo, clear = true }
                end
            elseif record and record ~= "user" and label ~= record then
                local command
                if labels and record == labels.to_check and toCheck and label == "none" then
                    command = "validated"
                elseif labels and record == labels.to_check and toCheck and label == labels.to_edit then
                    command = "to_edit"
                elseif labels and record == labels.to_edit and toEdit and not toCheck and label == "none" then
                    command = "done"
                end
                if command then
                    plans[#plans + 1] = { photo = photo, command = command, label = label }
                else
                    plans[#plans + 1] = { photo = photo, record = "user" }
                end
            elseif labels and record and record ~= "user" and (toCheck or toEdit) then
                -- Safelight's color changed in Settings: its photos in a list follow it.
                local wanted = toCheck and labels.to_check or labels.to_edit
                if wanted ~= record then
                    plans[#plans + 1] = { photo = photo, recolor = record }
                end
            end
            -- A Geometry field set to To straighten by hand (in the Metadata panel, or by an
            -- AI client) puts Geometry in To edit by hand. Once per catalog, photos
            -- straightened before the lists join To check. Only list fields are written:
            -- the photo's color stays as it is.
            if values.validated ~= "yes" then
                if values.geometry == "by_hand" and not hasWord(wordsOf(toEdit), "Geometry") then
                    plans[#plans + 1] = { photo = photo, geometry = "by_hand" }
                elseif migrate and values.geometry == "safelight" and not toCheck then
                    plans[#plans + 1] = { photo = photo, migrate = true }
                end
            end
        end
    end
    local changed, cleared, migratedCount = {}, {}, 0
    local withLegacy = labels and { to_check = labels.to_check, to_edit = labels.to_edit,
        legacy = params.legacy_label }
    local commands = { validated = {}, to_edit = {}, done = {} }
    local commanded = {}
    local recolored = {}
    -- In the write gate; checked again there: the user may have changed it meanwhile.
    local function apply(plan)
        local photo = plan.photo
        if plan.color then
            if labelOf(photo) == plan.color then
                photo:setRawMetadata("colorNameForLabel", params.validated_label)
                changed[#changed + 1] = Photos.uuid(photo)
            end
            photo:setPropertyForPlugin(_PLUGIN, "safelightLabel", nil)
        elseif plan.record then
            photo:setPropertyForPlugin(_PLUGIN, "safelightLabel", plan.record)
        elseif plan.clear then
            photo:setPropertyForPlugin(_PLUGIN, "toCheck", nil)
            photo:setPropertyForPlugin(_PLUGIN, "toEdit", nil)
            cleared[#cleared + 1] = Photos.uuid(photo)
        elseif plan.recolor and labels then
            local own = readOwn(photo)
            if own.safelightLabel == plan.recolor and labelOf(photo) == plan.recolor then
                recolor(photo, own, withLegacy)
                recolored[#recolored + 1] = Photos.uuid(photo)
            end
        elseif plan.migrate then
            photo:setPropertyForPlugin(_PLUGIN, "toCheck", "Geometry")
            migratedCount = migratedCount + 1
        elseif plan.geometry == "by_hand" then
            local own = readOwn(photo)
            -- Not after a color command on the same photo in this run (validated, done).
            if own.geometry == "by_hand" and own.validated ~= "yes" and not commanded[photo] then
                photo:setPropertyForPlugin(_PLUGIN, "toEdit", changedWords(own.toEdit, { "Geometry" }))
            end
        elseif plan.command and labelOf(photo) == plan.label then
            local own = readOwn(photo)
            if plan.command == "validated" then
                photo:setPropertyForPlugin(_PLUGIN, "validated", "yes")
                photo:setPropertyForPlugin(_PLUGIN, "toCheck", nil)
                photo:setPropertyForPlugin(_PLUGIN, "toEdit", nil)
                -- Any color the user gives it from now on is theirs.
                photo:setPropertyForPlugin(_PLUGIN, "safelightLabel", "user")
            else
                -- The color the user set is Safelight's: the photo's lists follow it.
                own.safelightLabel = plan.label ~= "none" and plan.label or nil
                photo:setPropertyForPlugin(_PLUGIN, "safelightLabel", own.safelightLabel)
                local change = plan.command == "to_edit" and toEditChange(wordsOf(own.toCheck))
                    or doneChange(wordsOf(own.toEdit))
                setState(photo, own, change, withLegacy)
            end
            local list = commands[plan.command]
            list[#list + 1] = Photos.uuid(photo)
            commanded[photo] = true
        end
    end
    if #plans > 0 then
        Batch.writeOnce("Safelight: Validated", function()
            for _, plan in ipairs(plans) do
                local ok, err = LrTasks.pcall(apply, plan)
                if not ok then -- one photo's error does not stop the others
                    Logger.error("safelight.tidy: " .. tostring(err))
                end
            end
        end)
    end
    if migrate then
        setMigrated(catalog)
    end
    local validated = {}
    for _, uuid in ipairs(type(params.check) == "table" and params.check or {}) do
        local photo = catalog:findPhotoByUuid(tostring(uuid))
        if photo and Photos.isValidated(photo) then
            validated[#validated + 1] = tostring(uuid)
        end
    end
    return { changed = changed, validated = validated, cleared = cleared, commands = commands,
        migrated = migratedCount, recolored = recolored }
end

-- -- Keywords ----------------------------------------------------------------------------

local function splitPath(path)
    local parts = {}
    for raw in tostring(path):gmatch("[^>]+") do
        local part = raw:gsub("^%s+", ""):gsub("%s+$", "")
        if part ~= "" then
            parts[#parts + 1] = part
        end
    end
    return parts
end

local function childNamed(keywords, name)
    local wanted = name:lower()
    for _, keyword in ipairs(keywords or {}) do
        if keyword:getName():lower() == wanted then
            return keyword
        end
    end
    return nil
end

-- Finds an existing keyword by full path "A > B > C" (case-insensitive), or nil.
local function findByPath(path)
    local parts = splitPath(path)
    if #parts == 0 then
        return nil
    end
    local node = childNamed(Photos.catalog():getKeywords(), parts[1])
    for index = 2, #parts do
        if not node then
            return nil
        end
        node = childNamed(node:getChildren(), parts[index])
    end
    return node
end

-- Finds keywords by name anywhere in the hierarchy.
local function findByName(name, out, nodes, prefix)
    for _, keyword in ipairs(nodes or {}) do
        local path = prefix and (prefix .. " > " .. keyword:getName()) or keyword:getName()
        if keyword:getName():lower() == name:lower() then
            out[#out + 1] = { keyword = keyword, path = path }
        end
        findByName(name, out, keyword:getChildren(), path)
    end
    return out
end

-- keywords.list {query?, limit?}: keyword paths, optionally containing `query`.
function Metadata.listKeywords(params)
    local query = params.query and tostring(params.query):lower() or nil
    local limit = math.max(1, math.min(tonumber(params.limit) or 500, 5000))
    local out, total = {}, 0
    local function walk(nodes, prefix, depth)
        if depth > 30 then
            return
        end
        for _, keyword in ipairs(nodes or {}) do
            local path = prefix and (prefix .. " > " .. keyword:getName()) or keyword:getName()
            if not query or path:lower():find(query, 1, true) then
                total = total + 1
                if #out < limit then
                    out[#out + 1] = path
                end
            end
            walk(keyword:getChildren(), path, depth + 1)
        end
    end
    walk(Photos.catalog():getKeywords(), nil, 0)
    return { total = total, keywords = out }
end

-- keywords.add {uuids|target, keywords = {"Places > France > Paris", ...}, dry_run?}
-- Missing keywords are created. Lightroom only lets a new keyword be used once the write
-- that created it has finished, so creation and tagging are two steps.
function Metadata.addKeywords(params, job)
    if type(params.keywords) ~= "table" or #params.keywords == 0 then
        error("keywords must be a non-empty list of keyword paths")
    end
    local photos, missing = Photos.resolve(params)
    if params.dry_run then
        return Batch.plan(photos, "Add " .. #params.keywords .. " keywords to " .. #photos .. " photos", missing)
    end
    local catalog = Photos.catalog()
    local created = {}
    Batch.writeOnce("Safelight: Create Keywords", function()
        for _, path in ipairs(params.keywords) do
            local parts = splitPath(path)
            local parent = nil
            for _, name in ipairs(parts) do
                parent = catalog:createKeyword(name, {}, true, parent, true)
                if not parent then
                    break
                end
            end
            if #parts > 0 then
                created[#created + 1] = { path = path, keyword = parent }
            end
        end
    end)
    -- The objects returned inside the write gate are usable once it has finished; fall back
    -- to a lookup by path, and report keywords Lightroom refused to create.
    local keywords, notCreated = {}, {}
    for _, entry in ipairs(created) do
        local keyword = entry.keyword or findByPath(entry.path)
        if keyword then
            keywords[#keywords + 1] = keyword
        else
            notCreated[#notCreated + 1] = entry.path
        end
    end
    if #keywords == 0 then
        error("Lightroom refused to create these keywords: " .. table.concat(notCreated, ", "))
    end
    local result = Batch.write("Safelight: Add Keywords", photos, job, function(photo)
        for _, keyword in ipairs(keywords) do
            photo:addKeyword(keyword)
        end
    end)
    result.missing = missing
    result.keywords_not_created = notCreated
    if result.cancelled then
        return Result.stoppedBatch(result)
    end
    return result
end

-- keywords.remove {uuids|target, keywords = {"Paris" or "Places > France > Paris"}, dry_run?}
-- A plain name matches that keyword anywhere in the hierarchy; a path matches exactly.
-- Keywords are removed from the photos, not deleted from the catalog.
function Metadata.removeKeywords(params, job)
    if type(params.keywords) ~= "table" or #params.keywords == 0 then
        error("keywords must be a non-empty list of keyword names or paths")
    end
    local keywords, notFound = {}, {}
    for _, request in ipairs(params.keywords) do
        local matches = {}
        if tostring(request):find(">", 1, true) then
            local keyword = findByPath(request)
            if keyword then
                matches[1] = { keyword = keyword }
            end
        else
            matches = findByName(tostring(request), {}, Photos.catalog():getKeywords(), nil)
        end
        if #matches == 0 then
            notFound[#notFound + 1] = tostring(request)
        end
        for _, match in ipairs(matches) do
            keywords[#keywords + 1] = match.keyword
        end
    end
    local photos, missing = Photos.resolve(params)
    if params.dry_run then
        return Batch.plan(photos, "Remove " .. #keywords .. " keywords from " .. #photos .. " photos", missing)
    end
    local result = Batch.write("Safelight: Remove Keywords", photos, job, function(photo)
        for _, keyword in ipairs(keywords) do
            photo:removeKeyword(keyword)
        end
    end)
    result.missing = missing
    result.keywords_not_found = notFound
    if result.cancelled then
        return Result.stoppedBatch(result)
    end
    return result
end

return Metadata
