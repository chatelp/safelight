# Safelight menu bar app

Native macOS app (SwiftUI `MenuBarExtra`, macOS 14 or later). While it is open it runs
the Safelight hub as its own child process; AI clients open it when they need the hub.
It shows whether Safelight is connected to Lightroom Classic, which AI clients use it,
what they did recently, and lets the user change settings and set things up.

| Path | Contents |
|---|---|
| `Package.swift` | Swift package: `SafelightCore` (logic, tested) and `Safelight` (the app) |
| `Sources/SafelightCore/` | Hub API client and models, activity wording, AI client configuration, running the hub (`HubHost`), plugin install |
| `Sources/Safelight/` | `SafelightApp` (menu bar entry, windows), `AppModel` (state, polling, actions), `StatusView` (popover), `MainWindow` and `LibraryModel` (the main window), `HistoryView` and `HistoryModel` (its History page), `ConnectionView` (its Connection page), `SettingsView` (the Settings window) |
| `Tests/SafelightCoreTests/` | Swift Testing tests |
| `Design/` | Icons, menu bar template images, colors (see [docs/DESIGN.md](../docs/DESIGN.md)) |

## Build and run

```bash
swift test --package-path app      # tests
./scripts/build_app.sh             # builds build/Safelight.app
open build/Safelight.app
```

Opening the app once registers it with macOS, so relays can then open it by its bundle
id (`open -g -b io.github.chatelp.safelight`). `SAFELIGHT_OPEN_APP=0` stops a relay from
opening it; relays never open it when `SAFELIGHT_HOME` points elsewhere (tests).

`build_app.sh` compiles the asset catalog with `actool`, bundles the Lightroom plugin,
and points the app at this checkout's `.venv/bin/safelight` for starting the hub.
Signing, notarization, an embedded hub and the `.dmg` come with roadmap lot L7.

To check the popover layout without clicking in the menu bar:

```bash
build/Safelight.app/Contents/MacOS/Safelight --render-preview /tmp/preview.png
```

It draws the popover with sample data in light and dark appearance. Native controls
(switches, steppers, menus) show as placeholders in this rendering.

The main window holds lists and scroll views, which that rendering can't draw. To see it
with sample data and no hub, run:

```bash
build/Safelight.app/Contents/MacOS/Safelight --sample-window
```

It opens the window on sample photos and prints its window number, for
`screencapture -l <number>` (which needs the screen recording permission). Add
`--history` to open it on the History page, and `--save-window <file.png>` to have the
window draw itself to a file and quit, without that permission. Both also work without
`--sample-window`.

## What it does

- **Menu bar icon**: hub stopped, waiting for Lightroom, connected, or working (animated,
  shown only after 300 ms and for at least 1.2 s; no animation with Reduce Motion).
- **Hub**: started with `safelight hub --host app --parent-pid <app>` when the app opens,
  started again if it stops (after three failed starts in a row the app waits for
  Restart Hub), stopped when the app quits. A hub an AI client's relay started on its own
  (app closed or not installed) is replaced by the app's once it has no job running.
- **Popover**, kept light: the state, approvals, how many photos are to check and to
  edit by hand (a click opens the window on that list), the last three changes (from
  History), Read-only mode, Open Safelight (⌘0), Settings… (⌘,) and Quit. Restart Hub
  shows when the hub is not running.
- **Approvals**: changes waiting for the user's approval show at the top of the popover
  and as a notification with Approve / Decline. The AI client's relay waits up to
  2 minutes for the answer, then asks in the AI client instead.
- **Main window** (Open Safelight in the menu, ⌘0, or a click on the Dock icon):
  Safelight's three lists of photos, named like its smart collections in Lightroom and
  holding the same photos: to check, to edit by hand, validated. Lightroom's
  previews (kept on disk, so they show while Lightroom is closed), the kinds of change
  (with an All Changes menu to show one kind), the reason Safelight gave, and an
  inspector with the values before and after. Validate (one photo or several, ⌘↩) sets
  the Validated field and takes Safelight's color off; Revert puts back what Safelight
  changed and moves the photos to To edit by hand, where Mark as Done takes them out;
  above the user's limit the window asks first. Show in Lightroom (⌘L) selects the
  photos in Lightroom's Library. The lists are read again
  every 5 seconds while the window is open.
- **History** (in the main window's sidebar): what AI clients did in the catalog, kept
  90 days by the hub, also while Lightroom is closed. Changes, Everything (reads too) or
  Failed, for all AI clients or one. A strip shows how much happened each day (a click
  keeps that day). Below, one card per work session: what one AI client did without a
  pause of 20 minutes, its changes first, what it looked at in one line, a few photos. A
  card opens on its steps in time order, and a change on its approval, the values before
  and after (photos that changed the same way share a row) and the first photos. Amber
  means changed, grey only looked at, red failed.
- **Connection** (in the main window's sidebar, or a click on its status line): AI
  clients → Safelight → Lightroom Classic, one card each; the card that breaks the chain
  turns red with its fix. It registers Safelight with Claude Desktop, Claude Code, Cursor
  and Codex (each configuration file is backed up first), restarts the hub, shows its log,
  opens Lightroom Classic and installs the plugin into Lightroom's Modules folder. The
  window opens on it at the first launch.
- **Settings window** (⌘,), in tabs: General (open at login; Show Safelight in: Menu Bar
  and Dock, Menu Bar Only, which shows the Dock icon only while the window is open, or Dock
  Only, without the lamp), AI Access (read-only mode, confirmation threshold, snapshot
  before a geometry change), To Check (the kinds of change that put a photo in To check),
  Colors (Safelight's color by state; changing one recolors the photos in its lists that
  have its color), Collections (names of Safelight's smart collections; a rename or a
  deletion in Lightroom shows here), Lenses (real names of lenses Lightroom names wrongly).
  Check its layout in the sample window (`--sample-window`, then ⌘,).
