# Lightroom plugin commands

The commands the Safelight plugin runs inside Lightroom Classic. AI clients do not call
them directly: the MCP tools (roadmap lot L4) are built on top of them. During
development you can run any of them with `uv run safelight call <command> '<json>'`.

## Conventions

- **Photos are addressed by UUID** (`uuid` in every photo description). Commands that
  work on photos take one of:
  - `"uuids": ["…", "…"]` — those photos; unknown ids are listed in `missing`;
  - `"target": "active"` — the active photo;
  - `"target": "selected"` — the photos selected in Lightroom.

  Nothing, an empty `uuids` or both at once is refused: the plugin never guesses which
  photos are meant.
- **Parameters are declared** in `plugin/Safelight.lrplugin/commands.json`: the router
  refuses any other parameter (`BAD_REQUEST`, with the accepted names), and so does the
  fake catalog, which reads the same file. Tests check that every registered command is
  declared and that every `params.<name>` a handler reads is listed.
- **Dry run.** Commands that change photos accept `"dry_run": true` and only answer
  `{affected, summary}`. The hub uses this before asking the user to confirm a large
  change (see `src/safelight/policy.py`).
- **Batches** run in chunks of 50 photos inside catalog write gates, report progress,
  stop between chunks when cancelled, and create one Lightroom undo step per chunk.
  Answers contain `requested`, `updated`, `failures` (`uuid`, `error`) and `missing`.
- **Develop UI path.** Commands marked *(Develop)* open the photo in the Develop module
  (they change what Lightroom shows) and work one photo at a time.
- **Values** are as shown in Lightroom (Exposure in EV, most sliders −100…100).
- **Validated photos.** Commands that change a photo's edits (`develop.*` changes,
  `snapshots.create/apply/delete`, `masks.adjust/create/invert/delete`, `photos.rotate`)
  leave out the photos whose Safelight field *Validated* is set: they are listed in
  `validated` and in `failures` with an error starting `VALIDATED`. The router does it
  for every such command (`EDITING` in `CommandRouter.lua`, `EDITING_COMMANDS` in
  `policy.py`).
- **Values before and after, for History.** For those commands the router reads each
  photo's Develop settings before and after (at most 1,000 photos), and `metadata.set`
  reads the fields it sets, in the words it takes. The plugin's message to the hub then
  carries `history: {changes: [{uuid, file_name, before: {key: value}, after: {key:
  value}}], changes_limited}` beside the result, only for photos and keys that changed,
  also when the command stopped or failed part way (some photos may have changed).
  `changes_limited` counts the photos past the limit. The hub keeps it in History; AI
  clients never see it. A setting too large to keep (a mask with many strokes) is
  replaced by a note.

Policy column: R read-only · M changes the catalog (dry run, confirmation past the
threshold) · S changes the catalog without a dry run · D destructive (always confirmed).

## Catalog and photos

| Command | Policy | Params | Answer |
|---|---|---|---|
| `catalog.info` | R | — | Lightroom version, catalog path, current module, active photo, selection size |
| `photos.get` | R | photos, `limit`, `offset` | photo descriptions (file, format, size, capture date, rating, flag, label, camera, lens, exposure, GPS, title, caption, keywords, position in a stack, and Safelight's fields `validated`, `geometry_by`, `reject_reason`) |
| `photos.search` | R | `search` (one criterion, or `{combine, items: [...]}`), `sort`, `ascending`, `limit`, `offset` | matching photo descriptions and `total` |
| `photos.preview` | R | photo, `size` (64–4096, a minimum) | base64 JPEG rendered by Lightroom with the edits |
| `photos.show` | R | photos, `state` (`to_check`, `by_hand`, `validated`; optional) | selects the photos in the Library module, inside Safelight's smart collection for `state` when it holds them, otherwise in All Photographs; changes what Lightroom shows, not the catalog; used by the app's Show in Lightroom |
| `photos.rotate` | M | photos, `direction` (`left`/`right`) | batch result |
| `photos.create_virtual_copies` | M | photos, `name` | ids of the new copies (one per photo) |

## Collections

| Command | Policy | Params | Answer |
|---|---|---|---|
| `collections.list` | R | — | every collection, smart collection and set, with `id`, `kind`, `parent_id` |
| `collections.photos` | R | `collection_id`, `limit`, `offset` | photo descriptions |
| `collections.create` | S | `name`, `parent_id`, `kind` (`collection`, `collection_set`, `smart_collection`), `search` | the new collection |
| `collections.add` / `collections.remove_photos` | M | `collection_id`, photos | count |
| `collections.delete` | D | `collection_id` | deletes the collection (photos stay in the catalog) |
| `safelight.collections` | S | `set`, `names` (`to_check`, `by_hand`, `validated`; `""` for none) | creates Safelight's collection set and smart collections, or renames them (found again by id, kept per catalog in the plugin's preferences); the set is made only to hold a collection; run by the hub when the names change, after it took in what the user renamed or deleted in Lightroom (`safelight.collections_state`) |
| `safelight.tidy` | S | `validated_label`, `legacy_label`, `labels` (`to_check`, `to_edit`, `legacy`), `check` (photo ids) | photos the user validated lose the color Safelight gave them (or get `validated_label`) and leave its lists (`cleared`); a color the user changed since is recorded as theirs; photos marked before Safelight recorded its colors count as its own with its Geometry field and `legacy_label`. With `labels`, Safelight's colors are commands, only on photos in its lists: its To check color taken off validates the photo, its To edit by hand color set moves it there, that color taken off marks it as done (`commands`: `validated`, `to_edit`, `done`); a Geometry field set to To straighten by hand (Metadata panel, AI client) puts Geometry in To edit by hand; once per catalog, photos whose Geometry field says Straightened by Safelight join To check (`migrated`). Photos joining a list keep their color. A photo in a list whose color is Safelight's but not the one the settings now give its list gets the new one (`recolored`). One photo's error does not stop the others. Answers `changed` and which of `check` are validated; run by the hub every half minute |
| `safelight.state` | M | photos, `action` (`check`, `to_edit`, `done`), `add`, `remove` (lists of kinds, as the fields write them), `labels` (added by the hub) | changes Safelight's lists: `check` adds and removes kinds in To check (the hub, after an AI client's edit); `to_edit` moves kinds (all when `add` is absent) from To check to To edit by hand, and the Geometry field from Straightened by Safelight to To straighten by hand; `done` (Mark as Done) takes corrections (all when `remove` is absent) out of To edit by hand, and the Geometry field from To straighten by hand to Corrected by you. Then gives each photo the color of its lists (none when it is in neither), unless its color is the user's. Batch result |
| `safelight.collections_state` | R | — | Safelight's set and smart collections as they are in Lightroom now, found by id: `known` (whether any is known in this catalog), `collections` maps `set`, `to_check`, `by_hand`, `validated` to `{name}` or `{deleted: true}` (a list when none is known yet); the hub copies a rename or a deletion into the settings, unless that name changed in Settings since it was last given to Lightroom (`collections.json` in Safelight's home keeps those names) |
| `safelight.photos` | R | `state` (`to_check`, `by_hand`, `validated`), `limit`, `offset` | the photos in one of Safelight's states, found with the rules of its smart collections (same summaries as `photos.search`); used by the app's window |

## Metadata and keywords

| Command | Policy | Params | Answer |
|---|---|---|---|
| `metadata.set` | M | photos, `fields`: `rating` (0–5), `pick` (−1, 0, 1), `label` (`red`…`purple`, `none`), `title`, `caption`, `headline`, `copyright`, `creator`, `location`, `city`, `state`, `country`, `country_code`, `event`, `alt_text`, `extended_description`, `gps` (`{latitude, longitude}` or `false`), `gps_altitude`; Safelight's fields `validated` (true/false), `geometry_by` (`safelight`, `user`, `by_hand`, `none`), `reject_reason` (`""` clears it), `safelight_label` (the color Safelight gave the photo, or `user` once the user changed it; hidden in Lightroom; `none` clears it) | batch result |
| `keywords.list` | R | `query`, `limit` | keyword paths (`A > B > C`) |
| `keywords.add` | M | photos, `keywords` (paths; missing ones are created) | batch result, `keywords_not_created` |
| `keywords.remove` | M | photos, `keywords` (a name matches anywhere, a path exactly) | batch result, `keywords_not_found` |

## Develop

| Command | Policy | Params | Answer |
|---|---|---|---|
| `develop.get` | R | photo, `keys` (optional) | settings (masks excluded; plain names such as `Exposure` map to the Process Version 2012 keys) |
| `develop.apply` | M | photos, `settings`, `relative`, `history_name`, `snapshot` | batch result; values clamped to the photo's slider ranges, with `notes`. With `snapshot`, each photo first gets a snapshot of that name, unless it already has one |
| `develop.copy` | M | `from` (uuid), photos, `keys` | copies the settings (by default everything except crop, masks and red eye) |
| `develop.auto_tone` | M | photos *(Develop)* | count |
| `develop.auto_white_balance` | M | photos | batch result |
| `develop.reset` | M | photos *(Develop)* | count (undoable in history) |
| `presets.list` | R | — | develop presets with `uuid`, `name`, `folder` |
| `develop.apply_preset` | M | `preset_uuid`, photos, `amount` (0–200) | batch result |
| `safelight.revert` | M | photos, `values` (`{uuid: {key: {expect, put, group}}}`) and `labels`, both added by the hub | Revert: puts back the settings as they were before (`put`, raw Lightroom keys), by `group` (a kind of change, whose settings depend on each other): a group goes back only when all its settings still have Safelight's value (`expect`); a group the user changed since is left alone and listed in `kept` (absent when none). Checks what Lightroom wrote: a photo it did not put back is a failure and stays in To check; the others leave To check for To edit by hand (`reverted`). Validated photos are left out, like every edit |
| `snapshots.list` | R | photo | snapshots (`id`, `name`) |
| `snapshots.create` | M | photos, `name`, `update_existing` | batch result |
| `snapshots.apply` | S | photo, `snapshot_id` or `name` | applied snapshot |
| `snapshots.delete` | D | photo, `snapshot_id` or `name` | deleted snapshot |

## Masks

| Command | Policy | Params | Answer |
|---|---|---|---|
| `masks.list` | R | photo | masks with `id`, `name`, components (type, inverted) and non-zero adjustments |
| `masks.adjust` | M | photo, `mask_id` (id or name), `adjustments` (`Exposure`, `Contrast`, `Highlights`, `Shadows`, `Whites`, `Blacks`, `Texture`, `Clarity`, `Dehaze`, `Temperature`, `Tint`, `Hue`, `Saturation`, `Sharpness`, `Noise`, `Moire`, `Defringe`, `Grain`, `Amount`), `relative` | the updated mask — works on any photo without the Develop module |
| `masks.create` | M | photo, `kind` (`subject`, `sky`, `background`, `people`) *(Develop)* | id of the new mask |
| `masks.invert` | M | photo, `mask_id` *(Develop)* | — |
| `masks.delete` | D | photo, `mask_id` *(Develop)* | — |

## Export

| Command | Policy | Params | Answer |
|---|---|---|---|
| `export.photos` | M | photos, `destination` (absolute folder), `format` (`JPEG`, `TIFF`, `PNG`, `DNG`, `ORIGINAL`), `quality`, `long_edge_px`, `color_space` (`sRGB`, `AdobeRGB`, `DisplayP3`, `ProPhotoRGB`), `if_exists` (`rename` default, `overwrite`, `skip`), `sharpen` (`screen`, `matte`, `glossy`), `strip_metadata`, `remove_location`, `bit_depth` (TIFF) | absolute path of every exported file, failures |

## System and inspection

| Command | Policy | Purpose |
|---|---|---|
| `system.ping`, `system.list_commands` | R | health check, list of commands |
| `system.progress_test` | R | harmless long command to check progress and cancellation |
| `inspect.*` | R | development: what Lightroom exposes (`inspect.app`, `inspect.develop_settings`, `inspect.raw_metadata`, `inspect.thumbnails`, `inspect.develop_controller`, `inspect.develop_ranges` *(Develop)*) |
