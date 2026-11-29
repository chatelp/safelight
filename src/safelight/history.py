"""Safelight's History: what AI clients did in the catalog, kept on disk for 90 days.

One entry per command an AI client (or the user, through the app) ran, per change the
user declined, and per change Safelight made on its own. Changes keep the photos and,
for edits and metadata, the exact values before and after (the plugin reads them around
the change), so a change can be looked at later and put back.

Each day has two files in the history folder: `YYYY-MM-DD.jsonl` with the entries shown
in the list (small), and `YYYY-MM-DD.values.jsonl` with each entry's parameters, photos
and values (read only when an entry is opened). Files older than 90 days are deleted.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import secrets
from datetime import date, datetime, timedelta
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger("safelight.history")

KEEP_DAYS = 90
# At most this many photo ids are kept with an entry, and this many photos per group of
# values when an entry is opened.
MAX_PHOTOS = 5000
GROUP_PHOTOS = 200
PAGE_SIZE = 100
# Entries listed (the newest); past this, the oldest reads leave the list first.
MAX_ENTRIES = 100_000
SHOW = ("changes", "all", "failed")
# Kinds of entries: a change to the catalog, a read, a change the user declined, and a
# change Safelight made on its own (its upkeep).
CHANGE, READ, DECLINED, SAFELIGHT = "change", "read", "declined", "safelight"
MINUS = "\u2212"  # as Lightroom writes negative values
_DAY_FILE = re.compile(r"^(\d{4}-\d{2}-\d{2})(\.values)?\.jsonl$")


def _now() -> datetime:
    return datetime.now().astimezone()


class HistoryStore:
    """The entries of the last 90 days, newest first. Without a folder, kept in memory."""

    def __init__(self, folder: Path | None = None, keep_days: int = KEEP_DAYS) -> None:
        self.folder = folder
        self.keep_days = keep_days
        self._entries: list[dict[str, Any]] = []  # oldest first
        self._values: dict[str, dict[str, Any]] = {}  # in memory only (no folder)
        self._pruned: date | None = None
        if folder is not None:
            self.prune()
            self._entries = self._load()
            self._trim()

    # -- writing --------------------------------------------------------------------------

    def add(self, entry: dict[str, Any], values: dict[str, Any] | None = None) -> dict[str, Any]:
        now = _now()
        day = now.date().isoformat()
        entry = {
            "id": f"{day}-{secrets.token_hex(5)}",
            "time": now.isoformat("T", "seconds"),
            **entry,
        }
        entry["has_values"] = bool(values)
        self._entries.append(entry)
        self._trim()
        if values:
            values = {"id": entry["id"], **values}
        if self.folder is None:
            if values:
                self._values[entry["id"]] = values
            return entry
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            if values:
                with (self.folder / f"{day}.values.jsonl").open("a", encoding="utf-8") as out:
                    out.write(json.dumps(values, ensure_ascii=False, default=str) + "\n")
            with (self.folder / f"{day}.jsonl").open("a", encoding="utf-8") as out:
                out.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        except OSError as error:
            LOGGER.warning("Cannot write History: %s", error)
        if self._pruned != now.date():
            self.prune()
        return entry

    def _trim(self) -> None:
        if len(self._entries) <= MAX_ENTRIES:
            return
        excess = len(self._entries) - MAX_ENTRIES * 9 // 10  # room for the next ones
        kept = []
        for entry in self._entries:  # oldest first
            if excess > 0 and entry.get("kind") == READ:
                excess -= 1
                continue
            kept.append(entry)
        self._entries = kept[-MAX_ENTRIES:]

    def prune(self) -> None:
        """Deletes the days older than `keep_days`."""
        today = _now().date()
        self._pruned = today
        oldest = (today - timedelta(days=self.keep_days)).isoformat()
        self._entries = [e for e in self._entries if e["id"][:10] > oldest]
        if self.folder is None or not self.folder.is_dir():
            return
        for path in self.folder.iterdir():
            match = _DAY_FILE.match(path.name)
            if match and match.group(1) <= oldest:
                with contextlib.suppress(OSError):
                    path.unlink()

    def _load(self) -> list[dict[str, Any]]:
        assert self.folder is not None
        if not self.folder.is_dir():
            return []
        days = sorted(
            path
            for path in self.folder.iterdir()
            if (match := _DAY_FILE.match(path.name)) and not match.group(2)
        )
        entries = []
        for path in days:
            with contextlib.suppress(OSError):
                for line in path.read_text(encoding="utf-8").splitlines():
                    with contextlib.suppress(ValueError):
                        entry = json.loads(line)
                        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                            entries.append(entry)
        return entries

    # -- reading --------------------------------------------------------------------------

    def page(
        self,
        *,
        show: str = "changes",
        client: str | None = None,
        before: str | None = None,
        limit: int = PAGE_SIZE,
    ) -> dict[str, Any]:
        """The newest entries (after the entry `before`, for the next page), with the AI
        clients found in History for the client menu."""
        if show not in SHOW:
            show = "changes"
        clients = sorted({e.get("client") for e in self._entries if e.get("client")})
        shown = []
        started = before is None
        for entry in reversed(self._entries):
            if not started:
                started = entry["id"] == before
                continue
            if client and entry.get("client") != client:
                continue
            if show == "changes" and entry.get("kind") == READ:
                continue
            if show == "failed" and entry.get("state") not in ("failed", "cancelled"):
                continue
            shown.append(entry)
            if len(shown) > limit:
                break
        more = len(shown) > limit
        shown = shown[:limit]
        return {
            "entries": shown,
            "next": shown[-1]["id"] if more else None,
            "clients": clients,
            "keep_days": self.keep_days,
        }

    def entry(self, entry_id: str) -> dict[str, Any] | None:
        """One entry with its parameters, photos and values, grouped for display."""
        found = next((e for e in reversed(self._entries) if e["id"] == entry_id), None)
        if found is None:
            return None
        values = self._read_values(entry_id) if found.get("has_values") else None
        out = dict(found)
        if values:
            out["params"] = values.get("params")
            out["photos_ids"] = values.get("photos") or []
            out["groups"] = group_changes(values.get("changes") or [], found.get("command"))
            out["file_names"] = file_names(values.get("changes") or [])
        return out

    def _read_values(self, entry_id: str) -> dict[str, Any] | None:
        if self.folder is None:
            return self._values.get(entry_id)
        path = self.folder / f"{entry_id[:10]}.values.jsonl"
        marker = json.dumps(entry_id)
        with contextlib.suppress(OSError), path.open(encoding="utf-8") as lines:
            for line in lines:
                if marker in line[:80]:
                    with contextlib.suppress(ValueError):
                        return json.loads(line)
        return None


# -- what the hub records ----------------------------------------------------------------


def job_entry(
    command: str,
    params: dict[str, Any],
    *,
    mutating: bool,
    client: str,
    state: str,
    result: Any = None,
    error: dict[str, Any] | None = None,
    approval: dict[str, Any] | None = None,
    changes: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The History entry of a finished command, and its values (None for a read)."""
    result = result if isinstance(result, dict) else {}
    entry: dict[str, Any] = {
        "kind": CHANGE if mutating else READ,
        "state": state,
        "client": client,
        "command": command,
        "title": describe(command, params),
        "photos": photo_count(params, result),
    }
    if command == "develop.apply_preset" and isinstance(result.get("preset"), str):
        entry["title"] = f"Applied the preset “{result['preset']}”"
    if error:
        entry["error"] = {"code": error.get("code"), "message": error.get("message")}
    if approval:
        entry["approval"] = approval
    if mutating:
        notes = outcome(result)
        if notes:
            entry["outcome"] = notes
    if not mutating:
        return entry, None
    ids = photo_ids(params, result, changes)
    values = {"params": _small(params), "photos": ids[:MAX_PHOTOS], "changes": changes or []}
    return entry, values


def photo_count(params: dict[str, Any], result: dict[str, Any]) -> int | None:
    for key in ("requested", "total", "affected", "shown"):
        if isinstance(result.get(key), int) and not isinstance(result.get(key), bool):
            return result[key]
    uuids = params.get("uuids")
    if isinstance(uuids, list) and uuids:
        return len(uuids)
    return None


def photo_ids(
    params: dict[str, Any], result: dict[str, Any], changes: list[dict[str, Any]] | None
) -> list[str]:
    ids: list[str] = []
    for change in changes or []:
        if isinstance(change, dict) and isinstance(change.get("uuid"), str):
            ids.append(change["uuid"])
    for uuid in params.get("uuids") or []:
        if isinstance(uuid, str):
            ids.append(uuid)
    for key in ("changed", "validated"):
        for uuid in result.get(key) or []:
            if isinstance(uuid, str):
                ids.append(uuid)
    return list(dict.fromkeys(ids))


def outcome(result: dict[str, Any]) -> dict[str, int] | None:
    """How many photos changed, failed, were missing or left alone because validated."""
    out = {}
    for key in ("requested", "updated"):
        if isinstance(result.get(key), int) and not isinstance(result.get(key), bool):
            out[key] = result[key]
    for key in ("failures", "missing", "validated"):
        if isinstance(result.get(key), list) and result[key]:
            out[key] = len(result[key])
    return out or None


def _small(params: dict[str, Any]) -> dict[str, Any]:
    """The parameters without the photo ids (kept apart) and without huge values."""
    out = {}
    for key, value in params.items():
        if key in ("uuids", "dry_run"):
            continue
        text = json.dumps(value, default=str)
        out[key] = value if len(text) <= 20_000 else f"({len(text)} characters, not kept)"
    return out


# -- plain words -------------------------------------------------------------------------

_TITLES = {
    "system.ping": "Checked the connection",
    "catalog.info": "Read Lightroom's state",
    "photos.get": "Read photo details",
    "photos.search": "Searched the catalog",
    "photos.preview": "Looked at a preview",
    "photos.show": "Showed photos in Lightroom",
    "photos.rotate": "Rotated photos",
    "photos.create_virtual_copies": "Made virtual copies",
    "collections.list": "Listed collections",
    "collections.photos": "Read a collection",
    "collections.add": "Added photos to a collection",
    "collections.remove_photos": "Removed photos from a collection",
    "collections.delete": "Deleted a collection",
    "safelight.collections": "Updated Safelight's collections",
    "safelight.photos": "Listed Safelight's photos",
    "safelight.tidy": "Took Safelight's color off validated photos",
    "keywords.list": "Listed keywords",
    "develop.get": "Read Develop settings",
    "develop.copy": "Copied Develop settings from another photo",
    "develop.auto_tone": "Applied Auto Tone",
    "develop.auto_white_balance": "Set white balance to Auto",
    "develop.reset": "Reset Develop settings",
    "develop.apply_preset": "Applied a preset",
    "presets.list": "Listed presets",
    "snapshots.list": "Listed snapshots",
    "masks.list": "Read masks",
    "masks.adjust": "Changed a mask",
    "masks.create": "Added a mask",
    "masks.invert": "Inverted a mask",
    "masks.delete": "Deleted a mask",
    "export.photos": "Exported photos",
}

_FIELD_NAMES = {
    "rating": "rating",
    "pick": "flag",
    "label": "color label",
    "title": "title",
    "caption": "caption",
    "headline": "headline",
    "copyright": "copyright",
    "creator": "creator",
    "location": "location",
    "city": "city",
    "state": "state",
    "country": "country",
    "country_code": "country code",
    "event": "event",
    "alt_text": "alt text",
    "extended_description": "extended description",
    "gps": "location on the map",
    "gps_altitude": "altitude",
    "validated": "Validated",
    "geometry_by": "Geometry",
    "reject_reason": "reason for rejecting",
    "safelight_label": "Safelight's color",
}


def _quoted(items: list[Any]) -> str:
    names = [f"“{item}”" for item in items if isinstance(item, str) and item]
    return _joined(names)


def _joined(names: list[str], most: int = 3) -> str:
    if len(names) > most:
        names = [*names[: most - 1], f"{len(names) - most + 1} more"]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def describe(command: str, params: dict[str, Any]) -> str:
    """A short sentence in plain words (docs/DESIGN.md) for an entry's title."""
    name = params.get("history_name")
    if command in ("develop.apply", "develop.copy") and isinstance(name, str) and name.strip():
        named = name.removeprefix("Safelight: ").strip()
        if named and named != "Develop":
            return named
    if command == "develop.apply":
        settings = params.get("settings") if isinstance(params.get("settings"), dict) else {}
        labels = list(dict.fromkeys(label(key) for key in settings))
        verb = "Changed" if params.get("relative") else "Set"
        return f"{verb} {_joined(labels)}" if labels else "Changed Develop settings"
    if command == "metadata.set":
        fields = params.get("fields") if isinstance(params.get("fields"), dict) else {}
        if list(fields) == ["validated"]:
            return "Validated" if fields["validated"] is True else "Took Validated off"
        if list(fields) == ["label"] and isinstance(fields["label"], str):
            color = fields["label"]
            if color == "none":
                return "Took the color label off"
            return f"Set the color label to {color}"
        if list(fields) == ["rating"]:
            return f"Set the rating to {fields['rating']}"
        names = [_FIELD_NAMES.get(key, key) for key in fields]
        return f"Changed {_joined(names)}" if names else "Changed metadata"
    if command in ("keywords.add", "keywords.remove"):
        keywords = params.get("keywords") if isinstance(params.get("keywords"), list) else []
        verb = "Added" if command == "keywords.add" else "Removed"
        noun = "keyword" if len(keywords) == 1 else "keywords"
        return f"{verb} the {noun} {_quoted(keywords)}" if keywords else f"{verb} keywords"
    if command == "collections.create":
        name = params.get("name")
        if isinstance(name, str) and name:
            return f"Created the collection “{name}”"
        return "Created a collection"
    if command.startswith("snapshots."):
        snapshot = params.get("name")
        named = f"the snapshot “{snapshot}”" if isinstance(snapshot, str) else "a snapshot"
        verb = {"create": "Made", "apply": "Went back to", "delete": "Deleted"}.get(
            command.split(".", 1)[1]
        )
        if verb:
            return f"{verb} {named}"
    if command in _TITLES:
        return _TITLES[command]
    if command.startswith(("system.", "inspect.")):
        return "Checked Lightroom"
    return command


# Names as Lightroom shows them, for the settings whose key does not say it plainly.
_LABELS = {
    "Exposure2012": "Exposure",
    "Contrast2012": "Contrast",
    "Highlights2012": "Highlights",
    "Shadows2012": "Shadows",
    "Whites2012": "Whites",
    "Blacks2012": "Blacks",
    "Clarity2012": "Clarity",
    "Temperature": "Temp",
    "PerspectiveVertical": "Vertical",
    "PerspectiveHorizontal": "Horizontal",
    "PerspectiveRotate": "Rotate",
    "PerspectiveAspect": "Aspect",
    "PerspectiveScale": "Scale",
    "PerspectiveX": "Offset X",
    "PerspectiveY": "Offset Y",
    "PerspectiveUpright": "Upright",
    "PerspectiveUprightBy": "Upright",
    "UprightTransform_0": "Upright",
    "CropAngle": "Angle",
    "ConvertToGrayscale": "Black & White",
    "CameraProfile": "Profile",
    "LensProfileEnable": "Lens Corrections",
    "AutoLateralCA": "Chromatic Aberration",
    "MaskGroupBasedCorrections": "Masks",
    "RetouchInfo": "Remove",
    "RedEyeInfo": "Red Eye",
    "orientation": "Orientation",
}


def label(key: str) -> str:
    if key in _LABELS:
        return _LABELS[key]
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", key.removesuffix("2012"))
    return words.replace("_", " ").strip() or key


@cache
def _ranges() -> dict[str, list[float]]:
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(
            resources.files("safelight").joinpath("data/develop_ranges.json").read_text("utf-8")
        )
        out: dict[str, list[float]] = {}
        for part in ("common", "raw"):
            out.update(data.get(part) or {})
        return out
    return {}


def value_text(key: str, value: Any) -> str:
    """A value as Lightroom shows it: "+0.30" for Exposure, a minus sign for
    negative values."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, int | float):
        low, high = (_ranges().get(key) or [0, 100])[:2]
        span = high - low
        if span <= 1:
            decimals = 3  # crop edges
        elif span <= 10:
            decimals = 2  # exposure
        else:
            decimals = 0 if float(value).is_integer() else 1
        text = f"{abs(value):.{decimals}f}"
        if value < 0:
            return MINUS + text
        return ("+" + text) if low < 0 and value > 0 else text
    if isinstance(value, str):
        return value or "—"
    return "changed"


def group_changes(
    changes: list[dict[str, Any]], command: str | None = None
) -> list[dict[str, Any]]:
    """Photos whose values changed the same way, together: biggest group first."""
    groups: dict[str, dict[str, Any]] = {}
    for change in changes:
        if not isinstance(change, dict):
            continue
        before = change.get("before") if isinstance(change.get("before"), dict) else {}
        after = change.get("after") if isinstance(change.get("after"), dict) else {}
        keys = sorted(set(before) | set(after), key=label)
        rows = []
        for key in keys:
            old, new = before.get(key), after.get(key)
            shown = label(key) if command != "metadata.set" else _FIELD_NAMES.get(key, key)
            rows.append(
                {
                    "key": key,
                    "label": shown[:1].upper() + shown[1:],
                    "before": value_text(key, old),
                    "after": value_text(key, new),
                }
            )
        signature = json.dumps(rows, sort_keys=True)
        group = groups.setdefault(signature, {"count": 0, "photos": [], "values": rows})
        group["count"] += 1
        if len(group["photos"]) < GROUP_PHOTOS and isinstance(change.get("uuid"), str):
            group["photos"].append(change["uuid"])
    return sorted(groups.values(), key=lambda g: -g["count"])


def file_names(changes: list[dict[str, Any]]) -> dict[str, str]:
    out = {}
    for change in changes:
        if not isinstance(change, dict):
            continue
        uuid, name = change.get("uuid"), change.get("file_name")
        if isinstance(uuid, str) and isinstance(name, str):
            out[uuid] = name
    return out
