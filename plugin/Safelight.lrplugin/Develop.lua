-- Develop commands: read and change settings, presets, snapshots, auto adjustments.
-- Settings go through the catalog (any photo, in batches); auto tone and slider ranges
-- need the Develop module (one photo at a time).
local LrApplication = import "LrApplication"
local LrDevelopController = import "LrDevelopController"
local LrTasks = import "LrTasks"

local Batch = require "Batch"
local DevelopModule = require "DevelopModule"
local DevelopRanges = require "DevelopRanges"
local Logger = require "Logger"
local Metadata = require "Metadata"
local Photos = require "Photos"
local Result = require "Result"

local Develop = {}

-- Develop settings of Process Version 2012 and later store these sliders under a
-- "2012" key; the plain names only drive photos still on Process Version 1 or 2.
local PV2012_KEYS = {
    Exposure = "Exposure2012",
    Contrast = "Contrast2012",
    Highlights = "Highlights2012",
    Shadows = "Shadows2012",
    Whites = "Whites2012",
    Blacks = "Blacks2012",
    Clarity = "Clarity2012",
}
local LEGACY_PROCESS_VERSIONS = { ["5.0"] = true, ["5.7"] = true }

local RAW_FORMATS = { RAW = true, DNG = true }

local function isRaw(photo)
    return RAW_FORMATS[photo:getRawMetadata("fileFormat")] == true
end

local function settingKey(name, current)
    local modern = PV2012_KEYS[name]
    if modern and not LEGACY_PROCESS_VERSIONS[tostring(current.ProcessVersion)] then
        return modern
    end
    return name
end

local function rangeFor(key, raw)
    local byFormat = raw and DevelopRanges.raw or DevelopRanges.non_raw
    return byFormat[key] or DevelopRanges.common[key]
end

local function clamp(value, range)
    if not range then
        return value, false
    end
    if value < range[1] then
        return range[1], true
    end
    if value > range[2] then
        return range[2], true
    end
    return value, false
end

-- Computes the settings to write on one photo. `changes` maps setting names (plain or
-- "2012") to values; with relative = true, numbers are added to the current values.
-- Numbers are clamped to the photo's slider range. Returns the table and the notes.
local function resolveSettings(photo, current, changes, relative)
    local raw = isRaw(photo)
    local out, notes = {}, {}
    for name, value in pairs(changes) do
        local key = settingKey(name, current)
        if type(value) == "number" then
            if relative then
                local base = current[key]
                if type(base) ~= "number" then
                    error("Cannot change '" .. name .. "' relatively: it has no numeric value")
                end
                value = base + value
            end
            local clamped, wasClamped = clamp(value, rangeFor(key, raw))
            if wasClamped then
                notes[#notes + 1] = name .. " limited to " .. tostring(clamped)
            end
            out[key] = clamped
        else
            if relative then
                error("Only numeric settings can be changed relatively ('" .. name .. "' is not)")
            end
            out[key] = value
        end
    end
    return out, notes
end

-- develop.get {uuids|target, keys?}: current settings of the first photo.
function Develop.get(params)
    local photos = Photos.resolve(params)
    local photo = photos[1]
    local settings = photo:getDevelopSettings() or {}
    local out = settings
    if type(params.keys) == "table" and #params.keys > 0 then
        out = {}
        for _, name in ipairs(params.keys) do
            local key = settingKey(name, settings)
            out[name] = settings[key]
        end
    else
        -- Masks have their own command; keep the answer readable.
        out = {}
        for key, value in pairs(settings) do
            if key ~= "MaskGroupBasedCorrections" then
                out[key] = value
            end
        end
    end
    return {
        uuid = Photos.uuid(photo),
        format = photo:getRawMetadata("fileFormat"),
        process_version = settings.ProcessVersion,
        settings = out,
    }
end

-- develop.apply {uuids|target, settings, relative?, history_name?, snapshot?, dry_run?}
-- With `snapshot`, each photo first gets a snapshot of that name (its settings before).
function Develop.apply(params, job)
    if type(params.settings) ~= "table" or next(params.settings) == nil then
        error("settings must be a non-empty object")
    end
    local photos, missing = Photos.resolve(params)
    if params.dry_run then
        local action = params.history_name and params.history_name:gsub("^Safelight: ", "")
            or "Change develop settings"
        return Batch.plan(photos, action .. " on " .. #photos .. " photos", missing)
    end
    local notes = {}
    local result = Batch.write(params.history_name or "Safelight: Develop", photos, job, function(photo)
        if type(params.snapshot) == "string" and params.snapshot ~= "" then
            -- Never overwrite: running the same change twice keeps the first "before".
            local exists = false
            for _, snapshot in ipairs(photo:getDevelopSnapshots() or {}) do
                if snapshot.name == params.snapshot then
                    exists = true
                end
            end
            if not exists then
                photo:createDevelopSnapshot(params.snapshot, false)
            end
        end
        local current = photo:getDevelopSettings() or {}
        local settings, photoNotes = resolveSettings(photo, current, params.settings, params.relative == true)
        photo:applyDevelopSettings(settings, params.history_name)
        if #photoNotes > 0 then
            notes[Photos.uuid(photo)] = photoNotes
        end
    end)
    result.missing = missing
    result.notes = notes
    if result.cancelled then
        return Result.stoppedBatch(result)
    end
    return result
end

-- develop.white_balance_auto {uuids|target, dry_run?}: Auto white balance, computed now.
function Develop.autoWhiteBalance(params, job)
    local photos, missing = Photos.resolve(params)
    if params.dry_run then
        return Batch.plan(photos, "Set white balance to Auto on " .. #photos .. " photos", missing)
    end
    local result = Batch.write("Safelight: Auto White Balance", photos, job, function(photo)
        photo:applyDevelopSettings({ WhiteBalance = "Auto" }, "Safelight: Auto White Balance", true)
    end)
    result.missing = missing
    if result.cancelled then
        return Result.stoppedBatch(result)
    end
    return result
end

-- develop.auto_tone {uuids|target, dry_run?}: Lightroom's Auto Tone, one photo at a time in
-- the Develop module (the catalog API only knows the legacy auto flags).
function Develop.autoTone(params, job)
    local photos, missing = Photos.resolve(params)
    if params.dry_run then
        return Batch.plan(photos, "Apply Auto Tone to " .. #photos .. " photos", missing)
    end
    local done = 0
    for index, photo in ipairs(photos) do
        if job.progress(index - 1, #photos, "Auto Tone") then
            return Result.cancelled("Stopped after " .. done .. " of " .. #photos .. " photos")
        end
        DevelopModule.withPhoto(photo, function()
            LrDevelopController.setAutoTone()
        end)
        done = done + 1
    end
    job.progress(done, #photos, "Auto Tone")
    return { requested = #photos, updated = done, missing = missing }
end

-- develop.reset {uuids|target, dry_run?}: reset all develop settings (undoable in history).
function Develop.reset(params, job)
    local photos, missing = Photos.resolve(params)
    if params.dry_run then
        return Batch.plan(photos, "Reset all develop settings of " .. #photos .. " photos", missing)
    end
    local done = 0
    for index, photo in ipairs(photos) do
        if job.progress(index - 1, #photos, "Reset") then
            return Result.cancelled("Stopped after " .. done .. " of " .. #photos .. " photos")
        end
        DevelopModule.withPhoto(photo, function()
            LrDevelopController.resetAllDevelopAdjustments()
        end)
        done = done + 1
    end
    job.progress(done, #photos, "Reset")
    return { requested = #photos, updated = done, missing = missing }
end

-- develop.copy {from: uuid, uuids|target, keys?, dry_run?}: copy settings from one photo.
-- Without keys, copies everything except crop, masks, spot removal and local fixes.
local NOT_COPIED_BY_DEFAULT = {
    CropTop = true, CropLeft = true, CropBottom = true, CropRight = true, CropAngle = true,
    CropConstrainAspectRatio = true, MaskGroupBasedCorrections = true, RedEyeInfo = true,
    orientation = true,
}
function Develop.copy(params, job)
    if type(params.from) ~= "string" then
        error("from must be the id of the photo to copy from")
    end
    local source = Photos.catalog():findPhotoByUuid(params.from)
    if not source then
        error("No photo found with id " .. params.from)
    end
    local photos, missing = Photos.resolve(params)
    local sourceSettings = source:getDevelopSettings() or {}
    local settings = {}
    if type(params.keys) == "table" and #params.keys > 0 then
        for _, name in ipairs(params.keys) do
            local key = settingKey(name, sourceSettings)
            settings[key] = sourceSettings[key]
        end
    else
        for key, value in pairs(sourceSettings) do
            if not NOT_COPIED_BY_DEFAULT[key] then
                settings[key] = value
            end
        end
    end
    if params.dry_run then
        return Batch.plan(photos, "Copy develop settings to " .. #photos .. " photos", missing)
    end
    local result = Batch.write("Safelight: Copy Settings", photos, job, function(photo)
        photo:applyDevelopSettings(settings, "Safelight: Copy Settings")
    end)
    result.missing = missing
    if result.cancelled then
        return Result.stoppedBatch(result)
    end
    return result
end

-- Equal settings, numbers within a rounding error (values travel as JSON, whose numbers
-- keep 14 digits); an empty list and no list are the same.
local function near(a, b)
    if type(a) == "number" and type(b) == "number" then
        return math.abs(a - b) <= 1e-9 * math.max(1, math.abs(a), math.abs(b))
    end
    local emptyA = a == nil or (type(a) == "table" and next(a) == nil)
    local emptyB = b == nil or (type(b) == "table" and next(b) == nil)
    if emptyA and emptyB then
        return true
    end
    if type(a) ~= "table" or type(b) ~= "table" then
        return a == b
    end
    for key, value in pairs(a) do
        if not near(value, b[key]) then
            return false
        end
    end
    for key, _ in pairs(b) do
        if a[key] == nil then
            return false
        end
    end
    return true
end

-- safelight.revert {uuids|target, values = {uuid = {key = {expect, put}}}, labels, dry_run?}:
-- Revert. Puts back the settings Safelight changed, as they were before; the hub sends
-- the values it kept (src/safelight/changes.py). Settings are put back by `group` (a kind
-- of change: WhiteBalance with Temperature and Tint, the crop with the transform), and a
-- group only while all its settings still have Safelight's value (`expect`): a group the
-- user changed since stays as the user left it.
-- Keys are Lightroom's own (no plain names). The photo then leaves To check and its kinds
-- go to To edit by hand. A photo Lightroom did not put back stays in To check.
function Develop.revert(params, job)
    if type(params.values) ~= "table" then
        error("values are required")
    end
    local labels = Metadata.checkLabels(params.labels)
    local photos, missing = Photos.resolve(params)
    if params.dry_run then
        return Batch.plan(photos, "Revert Safelight's changes on " .. #photos .. " photos", missing)
    end
    local applied, kept = {}, {}
    local result = Batch.write("Safelight: Revert", photos, job, function(photo)
        local uuid = Photos.uuid(photo)
        local values = params.values[uuid]
        if type(values) ~= "table" then
            error("Safelight has no values from before for this photo")
        end
        local current = photo:getDevelopSettings() or {}
        local changedSince = {}
        for key, value in pairs(values) do
            if type(value) ~= "table" or not near(current[key], value.expect) then
                changedSince[type(value) == "table" and value.group or key] = true
            end
        end
        local settings, keys, left = {}, {}, {}
        for key, value in pairs(values) do
            if type(value) == "table" and not changedSince[value.group or key] then
                settings[key] = value.put
                keys[#keys + 1] = key
            else
                left[#left + 1] = key
            end
        end
        if #keys > 0 then
            photo:applyDevelopSettings(settings, "Safelight: Revert")
        end
        applied[photo] = settings
        if #left > 0 then
            table.sort(left)
            kept[uuid] = left
        end
    end)
    -- Checked once Lightroom has written them: a setting it did not take keeps the photo
    -- in To check, reported as a failure.
    local done, failures = {}, result.failures or {}
    for _, photo in ipairs(photos) do
        local settings = applied[photo]
        if settings then
            local now = photo:getDevelopSettings() or {}
            local wrong = {}
            for key, value in pairs(settings) do
                if not near(now[key], value) then
                    wrong[#wrong + 1] = key
                end
            end
            if #wrong == 0 then
                done[#done + 1] = photo
            else
                table.sort(wrong)
                failures[#failures + 1] = { uuid = Photos.uuid(photo),
                    error = "Lightroom did not put back " .. table.concat(wrong, ", ") }
            end
        end
    end
    if #done > 0 then
        Batch.writeOnce("Safelight: Revert", function()
            for _, photo in ipairs(done) do
                local ok, err = LrTasks.pcall(function()
                    local own = Metadata.readOwn(photo)
                    Metadata.setState(photo, own, Metadata.toEditChange(Metadata.wordsOf(own.toCheck)), labels)
                end)
                if not ok then
                    Logger.error("Revert: lists of " .. tostring(Photos.uuid(photo)) .. ": " .. tostring(err))
                end
            end
        end)
    end
    local reverted = {}
    for _, photo in ipairs(done) do
        reverted[#reverted + 1] = Photos.uuid(photo)
    end
    result.updated = #done
    result.failures = failures
    result.reverted = reverted
    result.kept = next(kept) ~= nil and kept or nil -- an empty table would be a JSON list
    result.missing = missing
    if result.cancelled then
        return Result.stoppedBatch(result)
    end
    return result
end

-- presets.list {}: develop presets, by folder.
function Develop.listPresets(_)
    local presets = {}
    for _, folder in ipairs(LrApplication.developPresetFolders() or {}) do
        local folderName = folder:getName()
        for _, preset in ipairs(folder:getDevelopPresets() or {}) do
            presets[#presets + 1] = { uuid = preset:getUuid(), name = preset:getName(), folder = folderName }
        end
    end
    return { count = #presets, presets = presets }
end

-- develop.apply_preset {preset_uuid, uuids|target, amount?, dry_run?}
function Develop.applyPreset(params, job)
    local preset = LrApplication.developPresetByUuid(tostring(params.preset_uuid))
    if not preset then
        error("No develop preset with id " .. tostring(params.preset_uuid))
    end
    local photos, missing = Photos.resolve(params)
    if params.dry_run then
        return Batch.plan(photos, "Apply preset '" .. preset:getName() .. "' to " .. #photos .. " photos", missing)
    end
    local amount = tonumber(params.amount)
    local result = Batch.write("Safelight: Preset " .. preset:getName(), photos, job, function(photo)
        photo:applyDevelopPreset(preset, nil, amount)
    end)
    result.preset = preset:getName()
    result.missing = missing
    if result.cancelled then
        return Result.stoppedBatch(result)
    end
    return result
end

-- snapshots.list {uuids|target}
function Develop.listSnapshots(params)
    local photo = Photos.resolve(params)[1]
    local snapshots = {}
    for _, snapshot in ipairs(photo:getDevelopSnapshots() or {}) do
        snapshots[#snapshots + 1] = { id = snapshot.snapshotID, name = snapshot.name }
    end
    return { uuid = Photos.uuid(photo), snapshots = snapshots }
end

-- snapshots.create {name, uuids|target, dry_run?}: one snapshot per photo.
function Develop.createSnapshot(params, job)
    if type(params.name) ~= "string" or params.name == "" then
        error("name is required")
    end
    local photos, missing = Photos.resolve(params)
    if params.dry_run then
        return Batch.plan(photos, "Create snapshot '" .. params.name .. "' on " .. #photos .. " photos", missing)
    end
    local result = Batch.write("Safelight: Snapshot", photos, job, function(photo)
        photo:createDevelopSnapshot(params.name, params.update_existing == true)
    end)
    result.missing = missing
    if result.cancelled then
        return Result.stoppedBatch(result)
    end
    return result
end

local function findSnapshot(photo, params)
    for _, snapshot in ipairs(photo:getDevelopSnapshots() or {}) do
        if snapshot.snapshotID == params.snapshot_id or (params.name and snapshot.name == params.name) then
            return snapshot
        end
    end
    return nil
end

-- snapshots.apply {uuids|target, snapshot_id | name}
function Develop.applySnapshot(params)
    local photo = Photos.resolve(params)[1]
    local snapshot = findSnapshot(photo, params)
    if not snapshot then
        error("No snapshot with this id or name on this photo")
    end
    Batch.writeOnce("Safelight: Apply Snapshot", function()
        photo:applyDevelopSnapshot(snapshot.snapshotID)
    end)
    return { uuid = Photos.uuid(photo), applied = snapshot.name }
end

-- snapshots.delete {uuids|target, snapshot_id | name}
function Develop.deleteSnapshot(params)
    local photo = Photos.resolve(params)[1]
    local snapshot = findSnapshot(photo, params)
    if not snapshot then
        error("No snapshot with this id or name on this photo")
    end
    if params.dry_run then
        return { dry_run = true, affected = 1, summary = "Delete snapshot '" .. snapshot.name .. "'" }
    end
    Batch.writeOnce("Safelight: Delete Snapshot", function()
        photo:deleteDevelopSnapshot(snapshot.snapshotID)
    end)
    return { uuid = Photos.uuid(photo), deleted = snapshot.name }
end

-- inspect.develop_ranges {uuids|target}: real slider ranges for one photo (Develop module).
function Develop.captureRanges(params)
    local photo = Photos.resolve(params)[1]
    local settings = photo:getDevelopSettings() or {}
    local names = {}
    for key, value in pairs(settings) do
        if type(value) == "number" then
            names[#names + 1] = key
        end
    end
    for plain, _ in pairs(PV2012_KEYS) do
        names[#names + 1] = plain
    end
    local ranges, unavailable = {}, {}
    DevelopModule.withPhoto(photo, function()
        for _, name in ipairs(names) do
            local ok, low, high = LrTasks.pcall(LrDevelopController.getRange, name)
            if ok and type(low) == "number" and type(high) == "number" then
                ranges[name] = { low, high }
            else
                unavailable[#unavailable + 1] = name
            end
        end
    end)
    -- The 2012 keys share the range of their plain name in the Develop module.
    for plain, modern in pairs(PV2012_KEYS) do
        if ranges[plain] and not ranges[modern] then
            ranges[modern] = ranges[plain]
        end
    end
    table.sort(unavailable)
    return { format = photo:getRawMetadata("fileFormat"), ranges = ranges, unavailable = unavailable }
end

-- Safelight's History: the settings an edit changed on each photo, before and after.
-- The router reads them around every command that changes edits; the hub keeps them on
-- disk and does not pass them on to the AI client.
local HISTORY_PHOTOS = 1000
-- A setting bigger than this many values (a mask painted with many strokes) is not kept:
-- Lightroom's own History still has it.
local MAX_NODES = 20000
local TOO_LARGE = "(not kept: too large)"

-- A value JSON can carry: string keys, finite numbers, no functions, arrays without
-- holes. `budget.left` counts down the values copied.
local function plain(value, depth, budget)
    budget.left = budget.left - 1
    if budget.left < 0 then
        return nil
    end
    local kind = type(value)
    if kind == "number" then
        if value ~= value or value == math.huge or value == -math.huge then
            return nil
        end
        return value
    end
    if kind == "string" or kind == "boolean" then
        return value
    end
    if kind ~= "table" or depth > 12 then
        return nil
    end
    local count, isArray = 0, true
    for key, _ in pairs(value) do
        count = count + 1
        if type(key) ~= "number" or key < 1 or key % 1 ~= 0 then
            isArray = false
        end
    end
    local out = {}
    if isArray and count == #value then
        for index = 1, count do
            local child = plain(value[index], depth + 1, budget)
            if child == nil then
                child = false -- keeps the array an array
            end
            out[index] = child
        end
    else
        for key, child in pairs(value) do
            out[tostring(key)] = plain(child, depth + 1, budget)
        end
    end
    return out
end

-- A setting's value for History, or a note when it is too large to keep.
local function kept(value)
    local budget = { left = MAX_NODES }
    local out = plain(value, 0, budget)
    if budget.left < 0 then
        return TOO_LARGE
    end
    return out
end

local function same(a, b)
    if a == b then
        return true
    end
    if type(a) ~= "table" or type(b) ~= "table" then
        return false
    end
    for key, value in pairs(a) do
        if not same(value, b[key]) then
            return false
        end
    end
    for key, _ in pairs(b) do
        if a[key] == nil then
            return false
        end
    end
    return true
end

local function settingsOf(photo)
    local ok, settings = LrTasks.pcall(function()
        return photo:getDevelopSettings()
    end)
    return ok and type(settings) == "table" and settings or nil
end

-- The photos' settings now, to compare after the edit: at most 1,000 photos. Also
-- returns how many photos are left out past that (nil when none).
function Develop.settingsBefore(photos, job)
    local out = {}
    local count = math.min(#photos, HISTORY_PHOTOS)
    for index = 1, count do
        if job and index % 100 == 1 and count > 100 then
            job.progress(index - 1, count, "Reading the settings before the change")
        end
        out[#out + 1] = { photo = photos[index], settings = settingsOf(photos[index]) }
    end
    local limited = #photos > count and (#photos - count) or nil
    return out, limited
end

-- { {uuid, file_name, before = {key = value}, after = {key = value}} } for the photos
-- whose settings changed since `Develop.settingsBefore`.
function Develop.changes(before)
    local out = {}
    for _, item in ipairs(before) do
        local now = item.settings and settingsOf(item.photo)
        if now then
            local old, new, changed = {}, {}, false
            for key, value in pairs(item.settings) do
                if not same(value, now[key]) then
                    old[key], new[key], changed = kept(value), kept(now[key]), true
                end
            end
            for key, value in pairs(now) do
                if item.settings[key] == nil then
                    new[key], changed = kept(value), true
                end
            end
            if changed then
                out[#out + 1] = {
                    uuid = Photos.uuid(item.photo),
                    file_name = item.photo:getFormattedMetadata("fileName"),
                    before = old,
                    after = new,
                }
            end
        end
    end
    return out
end

return Develop
