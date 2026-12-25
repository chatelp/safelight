<p align="center"><img src="app/Design/banner.png" alt="A darkroom safelight lighting a row of prints" width="800"></p>

# Safelight for Lightroom Classic

[![M8ven Score](https://m8ven.ai/badge/mcp/chatelp-safelight-7dz4s4?v=93dab9889e040fe309d673784bc87789)](https://m8ven.ai/mcp/chatelp-safelight-7dz4s4?s=readme)

Safelight lets Claude and other AI assistants work in your Adobe Lightroom Classic
catalog. They can look at your photos, cull a shoot, straighten architecture, adjust
Develop settings and masks, write metadata, organize collections and export. Lightroom
does the actual work, and you check the result before it counts.

A darkroom safelight is the lamp you can leave on while you handle paper: you see what
you are doing, and the prints stay safe. Safelight plays that role in your catalog.

> **Status: pre-alpha.** It runs from a development checkout (see
> [Getting started](#getting-started)); there is no installer yet. The first public
> release (1.0) will ship as a signed macOS app.

Safelight is not affiliated with or endorsed by Adobe. Lightroom and Lightroom
Classic are trademarks of Adobe Inc.

## What you can ask

Talk to your AI assistant as you would to an assistant sitting next to you:

- *"Show me yesterday's shoot as a contact sheet and pick the best frame of each burst."*
- *"Find the blurred and overexposed photos from the wedding and flag them as rejects."*
- *"Straighten the photos of the exhibition in the folder 2026-05 Lisbon."*
- *"The sky is too bright on these three: bring it down a bit with a sky mask."*
- *"Add the keywords Travel › Lisbon and a caption to the selected photos."*
- *"Export the five-star photos as 2048 px JPEGs for the web."*

The assistant sees what it does: Lightroom's previews come back to it as images, one
photo at a time or as numbered contact sheets.

## You stay in charge

- **Your approval for big or risky changes.** Past a number of photos you choose (50 by
  default), and always for deletions and overwriting files, Safelight asks you first:
  in its own app, or in the AI assistant. Safelight gives the assistant no way to
  change that number or to turn off read-only mode.
- **Read-only mode.** One switch, and nothing in the catalog can be changed.
- **Validated edits stay as they are.** Once you validate a photo's edits, Safelight
  refuses to change them.
- **Your corrections come first.** Photos you straightened yourself are left alone, and
  Safelight's marks never replace a color label you gave a photo.
- **Easy to go back.** Safelight keeps a snapshot before straightening a photo (unless
  you turn that off), and puts straightened photos back as they were if you ask.
- **Through Lightroom only.** Every change goes through Lightroom's own plugin
  interface. Safelight never writes to the catalog file.

## Checking what the AI did

Photos Safelight changes visibly are marked, so you can find them and look at them:

| State | Color label (default) | What it means |
|---|---|---|
| To check | Purple | Safelight made a visible change (geometry, white balance, exposure, profile, preset, masks, remove). Have a look. |
| To edit by hand | Yellow | You reverted Safelight's change, or Safelight left it to you. Make the correction yourself in Lightroom, then mark it as done. |
| Validated | None | You approved it. Safelight won't change its edits again. |

Each state is a smart collection in Lightroom, in a "Safelight" set, and a list in the
Safelight app's window, with Lightroom's previews, the reason Safelight gave, what it
changed (values before and after) and the buttons **Show in Lightroom**, **Validate**,
**Revert** (puts back what Safelight changed, as it was before) and **Mark as Done**.
Which changes count as visible is yours to choose in the app's Settings (To Check),
like the colors and the collection names; a collection you rename or delete in
Lightroom is renamed or forgotten in Settings too. Safelight's colors work in Lightroom too:
take its purple off to validate a photo, give it its yellow to edit it by hand, take
the yellow off once it is done.

The app's **History** page shows everything AI assistants did in your catalog over the
last 90 days, one card per work session: what it changed, with the values before and
after and who approved it, and what it only looked at.

## How it works

```
Claude Desktop ─┐
Claude Code ────┼─► connector ─► Safelight hub ◄── Safelight plugin (inside Lightroom Classic)
Cursor, Codex ──┘                (on your Mac only)        ▲
                                         ▲            connects when Lightroom opens
                                         │ runs it
                                  Safelight app: status, approvals, photos to check,
                                  settings, connection
```

- The **Safelight app** lives in the menu bar and the Dock. While it is open it runs
  the hub, shows what is connected and what the AI is doing, asks you to approve big
  changes, lists the photos to check, and holds your settings. AI assistants open it
  when they need it; without it, they start the hub alone.
- The **connector** is what the AI assistant starts: it offers Safelight's tools to
  the assistant (through MCP, the standard way assistants use tools) and passes each
  call to the hub.
- The **hub** runs on your Mac independently of Lightroom, so the AI never fails because
  Lightroom is closed: open, close or restart Lightroom whenever you like. When an
  assistant needs Lightroom and it is closed, Safelight opens it (you can turn this off
  in Settings, AI Access). The hub applies the
  safety rules above. Several AI assistants can share it at once.
- The **Lightroom plugin** connects to the hub whenever Lightroom Classic is open and
  runs every command through the Lightroom SDK.

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## What it does

27 tools ([docs/TOOLS.md](docs/TOOLS.md)):

- **Look**: photo previews, numbered contact sheets of up to 48 photos, photo details,
  Develop settings with masks and snapshots.
- **Find**: catalog search by text, keywords, folder, collection, camera, lens, dates,
  rating, flag, exposure settings, GPS and more.
- **Cull**: bursts and near-duplicates grouped with the best frame picked; blurred,
  overexposed, underexposed and tilted photos, and empty borders left by a perspective
  correction or an HDR merge.
- **Straighten**: architecture and exhibitions with Lightroom's Guided Upright, each
  photo with its own guides; when the automatic lines are wrong, the AI picks the right
  ones by eye. Undo puts photos back as they were.
- **Edit**: Develop sliders (absolute or relative), copying settings between photos,
  Auto Tone and Auto White Balance, presets, snapshots, AI masks (subject, sky,
  background, people).
- **Organize**: ratings, flags, labels, titles, captions and other metadata, keywords,
  collections and smart collections, virtual copies, rotation.
- **Export**: format, size, quality, color space, sharpening; existing files are kept
  unless you approve overwriting them.

Long jobs on large shoots report their progress and can be stopped. The AI also gets
Safelight's know-how without being told: methods for common jobs (straightening an
exhibition, sorting duplicates), background on Guided Upright and shift lenses, and
your preferences (colors, snapshots, the real names of adapted lenses Lightroom gets
wrong).

## Getting started

Requirements: macOS 14 or later, Lightroom Classic 14 or later, Xcode 16 or later
(selected with `xcode-select`), [uv](https://docs.astral.sh/uv/), and an AI assistant
that supports MCP (Claude Desktop, Claude Code, Cursor or Codex).

```bash
git clone https://github.com/chatelp/safelight.git
cd safelight
uv sync
./scripts/build_app.sh && open build/Safelight.app
```

Safelight's window opens on its Connection page:

1. **Install Plugin** on the Lightroom Classic card, then restart Lightroom Classic.
2. **Connect** your AI assistant on the AI clients card (Claude Desktop, Claude Code,
   Cursor or Codex). For Claude Desktop, Cursor and Codex, the configuration file is
   backed up first. Restart the assistant.
3. Ask it something, for example *"What does Safelight see in Lightroom?"*

To work on Safelight itself, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Repository layout

| Path | Contents |
|---|---|
| `src/safelight/` | Python package: MCP relay and hub, photo analysis and straightening; recipes and guides in `data/` |
| `plugin/Safelight.lrplugin/` | Lightroom Classic plugin (Lua) |
| `app/` | macOS app (SwiftUI) and design assets |
| `docs/` | Architecture, tools ([TOOLS.md](docs/TOOLS.md)), plugin commands ([PLUGIN_COMMANDS.md](docs/PLUGIN_COMMANDS.md)), Lightroom API map ([LIGHTROOM_API.md](docs/LIGHTROOM_API.md)), design ([DESIGN.md](docs/DESIGN.md)) |
| `scripts/` | Development helpers |
| `tests/` | Python and Lua tests |

## Privacy

Safelight runs on your Mac, with no account and no telemetry. The hub only listens on
your own machine. What its tools read (photo details, previews) goes to the AI
assistant that calls them, and from there to that assistant's provider. See
[PRIVACY.md](PRIVACY.md).

## Credits

Safelight started as a fork of
[lightroom-classic-mcp](https://github.com/4xiomdev/lightroom-classic-mcp) by
4xiom, released under the MIT License. Its Lightroom SDK action code was the
starting point of Safelight's plugin; the transport, server and tooling have been
rewritten since.

## License

MIT. See [LICENSE](LICENSE).
