"""Safelight's History: what AI clients did in the catalog, kept on disk for 90 days.

One entry per command an AI client (or the user, through the app) ran, per change the
user declined in Safelight, and per change Safelight made on its own. Changes keep the photos and,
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
from datetime import date, datetime, timedelta
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

from .sessions import SAMPLE_PHOTOS, Session, Sessions

LOGGER = logging.getLogger("safelight.history")

KEEP_DAYS = 90
# At most this many photo ids are kept with an entry, and this many photos per group of
# values when an entry is opened.
MAX_PHOTOS = 5000
GROUP_PHOTOS = 200
PAGE_SIZE = 100
SESSIONS_PAGE = 20
# Entries listed (the newest); past this, the oldest reads leave the list first.
MAX_ENTRIES = 100_000
SHOW = ("changes", "all", "failed")
# Kinds of entries: a change to the catalog, a read, a change the user declined in
# Safelight (a refusal in the AI client is not seen by the hub), and a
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
        self._seq = 0
        if folder is not None:
            self.prune()
            self._entries = self._load()
            self._trim()
        self._sessions: Sessions | None = None  # built when first asked for

    # -- writing --------------------------------------------------------------------------

    def add(self, entry: dict[str, Any], values: dict[str, Any] | None = None) -> dict[str, Any]:
        now = _now()
        day = now.date().isoformat()
        # Ids sort in the order entries were added (the day, then milliseconds and a
        # counter), so a page can follow one that is no longer in the list.
        self._seq = (self._seq + 1) % 0x1000
        millis = int(now.timestamp() * 1000) % 0x10000000000
        entry = {
            "id": f"{day}-{millis:010x}{self._seq:03x}",
            "time": now.isoformat("T", "seconds"),
            **entry,
        }
        entry["has_values"] = bool(values and (values.get("changes") or values.get("photos")))
        self._entries.append(entry)
        if self._sessions is not None:
            self._sessions.add(entry)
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
        self._sessions = None

    def prune(self) -> None:
        """Deletes the days older than `keep_days`."""
        today = _now().date()
        self._pruned = today
        oldest = (today - timedelta(days=self.keep_days)).isoformat()
        kept = [e for e in self._entries if e["id"][:10] > oldest]
        if len(kept) != len(self._entries):
            self._entries = kept
            self._sessions = None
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
        for entry in reversed(self._entries):
            if before is not None and entry["id"] >= before:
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

    def sessions(
        self,
        *,
        show: str = "changes",
        client: str | None = None,
        day: str | None = None,
        before: str | None = None,
        limit: int = SESSIONS_PAGE,
    ) -> dict[str, Any]:
        """The newest work sessions (see sessions.py), and how much happened each day."""
        if self._sessions is None:
            self._sessions = Sessions(self._entries)
        found, more = self._sessions.newest(
            show=show if show in SHOW else "changes",
            client=client,
            day=day,
            before=before,
            limit=limit,
        )
        for session in found:
            self._find_photos(session)
        return {
            "sessions": [session.as_dict() for session in found],
            "next": found[-1].id if more else None,
            "days": self._sessions.days(client),
            "clients": sorted({e.get("client") for e in self._entries if e.get("client")}),
            "keep_days": self.keep_days,
        }

    def _find_photos(self, session: Session) -> None:
        """A few photos of the changes recorded before entries had a `sample`."""
        if session.changed or session.photos_searched:
            return
        session.photos_searched = True
        changes = [e for step in session.steps for e in step.entries if e.get("has_values")]
        for entry in changes[:SAMPLE_PHOTOS]:
            values = self._read_values(entry["id"]) or {}
            photos = values.get("photos")
            for photo in photos if isinstance(photos, list) else []:
                if photo not in session.changed and len(session.changed) < SAMPLE_PHOTOS:
                    session.changed.append(photo)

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
    values: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The History entry of a finished command, and its values (None for a read).
    `values`: what the plugin read around an edit, `{changes, changes_limited}`."""
    result = result if isinstance(result, dict) else {}
    params = params if isinstance(params, dict) else {}
    values = values if isinstance(values, dict) else {}
    changes = [c for c in values.get("changes") or [] if isinstance(c, dict)]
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
        if command == "photos.preview" and photo_ids(params, {}, None):
            entry["sample"] = photo_ids(params, {}, None)[:SAMPLE_PHOTOS]
        return entry, None
    limited = values.get("changes_limited")
    if isinstance(limited, int) and not isinstance(limited, bool) and limited > 0:
        entry["values_missing"] = limited  # photos past the plugin's limit
    ids = photo_ids(params, result, changes)
    if ids:
        entry["sample"] = ids[:SAMPLE_PHOTOS]
    kept = {"params": _small(params), "photos": ids[:MAX_PHOTOS], "changes": _capped(changes)}
    return entry, kept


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
    def strings(value: Any) -> list[str]:
        return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []

    ids = [
        c["uuid"] for c in changes or [] if isinstance(c, dict) and isinstance(c.get("uuid"), str)
    ]
    ids += strings(params.get("uuids"))
    for key in ("changed", "validated"):
        ids += strings(result.get(key))
    return list(dict.fromkeys(ids))


TOO_LARGE = "(not kept: too large)"
MAX_VALUE_CHARS = 200_000


def _capped(changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The values, with any single one too large to keep replaced by a note."""
    out = []
    for change in changes:
        kept = dict(change)
        for side in ("before", "after"):
            values = change.get(side)
            if not isinstance(values, dict):
                kept[side] = {}
                continue
            kept[side] = {
                key: value
                if not isinstance(value, dict | list)
                or len(json.dumps(value, default=str)) <= MAX_VALUE_CHARS
                else TOO_LARGE
                for key, value in values.items()
            }
        out.append(kept)
    return out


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
    "safelight.revert": "Reverted Safelight's changes",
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
        if "label" in fields:  # the hub records an AI client's color as the user's
            fields = {k: v for k, v in fields.items() if k != "safelight_label"}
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
    if command == "safelight.state":
        return {
            "check": "Put in To check",
            "to_edit": "Moved to To edit by hand",
            "done": "Marked as done",
        }.get(params.get("action"), "Changed Safelight's lists")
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
        if float(value).is_integer():
            decimals = 2 if 1 < span <= 10 else 0  # "0.00" for Exposure, "1" for a switch
        elif span <= 1:
            decimals = 3  # crop edges
        elif span <= 10:
            decimals = 2  # exposure
        else:
            decimals = 1
        text = f"{abs(value):.{decimals}f}"
        if value < 0:
            return MINUS + text
        return ("+" + text) if low < 0 and value > 0 else text
    if isinstance(value, str):
        return value or "—"
    return "changed"


# Settings of Lightroom's older processes (before 2012). Lightroom drops them when an
# edit moves a photo to the current process (Auto Tone does): kept on disk, but not
# shown, since Lightroom no longer shows them either.
_LEGACY_KEYS = frozenset(
    {
        "Exposure",
        "Contrast",
        "Highlights",
        "Shadows",
        "Whites",
        "Blacks",
        "Clarity",
        "Brightness",
        "FillLight",
        "HighlightRecovery",
    }
)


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
            if command != "metadata.set" and key in _LEGACY_KEYS and new is None:
                continue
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
