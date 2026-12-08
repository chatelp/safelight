"""A small in-memory Lightroom catalog for the fake plugin.

Implements the plugin commands the MCP tools rely on, with the same parameters and
answers as plugin/Safelight.lrplugin (see docs/PLUGIN_COMMANDS.md), so the tools can be
tested, and clients developed, without Lightroom.
"""

from __future__ import annotations

import base64
import copy
import io
import json
from functools import cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter

from ..changes import KINDS, same
from ..policy import EDITING_COMMANDS, VALIDATED_ERROR
from ..upright import RESET_SETTINGS
from .fake_plugin import CommandError, Handler, Progress

# The parameters each plugin command accepts, shared with the plugin's router.
COMMANDS_JSON = Path(__file__).resolve().parents[3] / "plugin/Safelight.lrplugin/commands.json"


@cache
def declared_commands() -> dict[str, Any] | None:
    """The plugin's commands.json, or None outside a checkout of the repository."""
    try:
        return json.loads(COMMANDS_JSON.read_text(encoding="utf-8"))
    except OSError:
        return None


def check_params(command: str, params: dict[str, Any]) -> str | None:
    """Why the params do not fit the command, like the plugin's router; None when they do."""
    declared = declared_commands()
    if declared is None:
        return None
    spec = declared["commands"].get(command)
    if spec is None:
        return f"No parameters are declared for {command} in commands.json"
    known = {*declared.get("common", []), *spec.get("params", [])}
    if spec.get("photos"):
        known |= {"uuids", "target"}
    present = {key for key, value in params.items() if value is not None}  # JSON null: absent
    unknown = sorted(present - known)
    if unknown:
        return (
            f"Unknown parameter for {command}: {', '.join(unknown)} "
            f"(accepted: {', '.join(sorted(known))})"
        )
    if spec.get("photos"):
        uuids, target = params.get("uuids"), params.get("target")
        ids = isinstance(uuids, list) and len(uuids) > 0
        if uuids is not None and target is not None:
            return f"{command}: give photo ids (uuids) or a target, not both"
        if not ids and target not in ("selected", "active"):
            problem = f'{command} needs photos: photo ids (uuids), or target "selected" or "active"'
            if not present:
                problem += ". An AI app started before a Safelight update may send this: restart it"
            return problem
    return None


# Photos 2 and 3 are a burst: 1 s apart, same scene (3 is the sharper frame).
CAPTURE_TIMES = [
    "2026-11-20T10:00:00+01:00",
    "2026-11-20T10:00:30+01:00",
    "2026-11-20T10:00:31+01:00",
    "2026-11-20T10:01:30+01:00",
    "2026-11-20T10:02:00+01:00",
    "2026-11-20T10:02:30+01:00",
    "2026-11-20T10:03:00+01:00",
    "2026-11-20T10:03:30+01:00",
]
COLORS = [(200, 80, 60), (60, 140, 200), (90, 170, 90), (220, 190, 60), (150, 90, 190)]


class FakeCatalog:
    def __init__(self, count: int = 8) -> None:
        self.photos: dict[str, dict[str, Any]] = {}
        for index in range(count):
            uuid = f"FAKE-{index + 1:04d}"
            self.photos[uuid] = {
                "uuid": uuid,
                "file_name": f"DSC{index + 1:05d}.ARW",
                "format": "RAW",
                "rating": index % 6,
                "pick": 0,
                "label": None,
                "title": None,
                "keywords": [],
                "settings": {"Exposure2012": 0.0, "Contrast2012": 0, "Temperature": 5500},
                "masks": [],
                "snapshots": [],
                "captured_at": CAPTURE_TIMES[index % len(CAPTURE_TIMES)],
                "camera": "ILCE-7M3",
                "lens": "DT 17mm F4 SAM" if index == 7 else "FE 24-70mm F4 ZA OSS",
                "validated": False,
                "geometry_by": None,
                "reject_reason": None,
                "safelight_label": None,
                "to_check": None,
                "to_edit": None,
                "focal_length_mm": [24, 35, 35, 50, 70, 85, 24, 135][index % 8],
                "aperture": [1.8, 2.8, 2.8, 4.0, 5.6, 1.4, 8.0, 2.0][index % 8],
            }
        self.selected = list(self.photos)[:2]
        self.presets = [
            {"uuid": "PRESET-1", "name": "Punchy", "folder": "Mine"},
            {"uuid": "PRESET-2", "name": "Soft black and white", "folder": "Shared"},
        ]
        self.exports: list[dict[str, Any]] = []
        self.collections: list[dict[str, Any]] = [
            {"id": 1, "name": "Portfolio", "kind": "collection", "photos": []}
        ]
        self.safelight_set: dict[str, str] | None = None
        # Safelight's set and collections as they are in "Lightroom", by key: their name,
        # or None once the user deleted one (found by id, like the plugin).
        self.lightroom_collections: dict[str, str | None] = {}
        self.lists_migrated = False

    # -- helpers ----------------------------------------------------------------------------

    def _resolve(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        if params.get("uuids"):
            missing = [u for u in params["uuids"] if u not in self.photos]
            if missing:
                raise CommandError("COMMAND_FAILED", f"No photo found with these ids: {missing}")
            return [self.photos[u] for u in params["uuids"]]
        if params.get("target") not in ("selected", "active"):
            raise CommandError("COMMAND_FAILED", "Say which photos: uuids, or a target.")
        ids = self.selected[:1] if params.get("target") == "active" else self.selected
        if not ids:
            raise CommandError("COMMAND_FAILED", "No photo selected in Lightroom.")
        return [self.photos[u] for u in ids]

    @staticmethod
    def _summary(photo: dict[str, Any]) -> dict[str, Any]:
        keys = (
            "uuid",
            "file_name",
            "format",
            "rating",
            "pick",
            "label",
            "title",
            "captured_at",
            "camera",
            "lens",
            "validated",
            "geometry_by",
            "reject_reason",
            "safelight_label",
            "to_check",
            "to_edit",
            "focal_length_mm",
            "aperture",
        )
        out = {key: photo[key] for key in keys}
        out["keywords"] = ", ".join(photo["keywords"]) or None
        return out

    @staticmethod
    def _plan(photos: list[dict[str, Any]], summary: str) -> dict[str, Any]:
        return {"dry_run": True, "affected": len(photos), "summary": summary, "missing": []}

    # -- commands ---------------------------------------------------------------------------

    async def info(self, _: dict[str, Any], __: Progress) -> Any:
        return {
            "lightroom_version": "16.0.1 (fake)",
            "module": "library",
            "active_photo": self.selected[0] if self.selected else None,
            "selected_count": len(self.selected),
        }

    async def get(self, params: dict[str, Any], _: Progress) -> Any:
        photos = self._resolve(params)
        limit = int(params.get("limit", 100))
        return {"total": len(photos), "photos": [self._summary(p) for p in photos[:limit]]}

    async def search(self, params: dict[str, Any], _: Progress) -> Any:
        found = list(self.photos.values())
        search = params.get("search") or {}
        criteria = search.get("items", [search])
        for criterion in criteria:
            if criterion.get("criteria") == "rating" and criterion.get("operation") == ">=":
                found = [p for p in found if p["rating"] >= criterion["value"]]
            if criterion.get("criteria") == "lens" and criterion.get("operation") == "==":
                found = [p for p in found if p["lens"] == criterion["value"]]
        limit = int(params.get("limit", 50))
        return {"total": len(found), "photos": [self._summary(p) for p in found[:limit]]}

    async def preview(self, params: dict[str, Any], _: Progress) -> Any:
        photo = self._resolve(params)[0]
        size = int(params.get("size", 256))
        number = int(photo["uuid"][-4:])
        scene = 2 if number == 3 else number  # photo 3 is the same scene as photo 2
        image = Image.new("RGB", (size, size * 2 // 3), COLORS[scene % len(COLORS)])
        draw = ImageDraw.Draw(image)
        height = size * 2 // 3
        for step in range(scene + 1):  # a different pattern of bars per scene
            x = (step * 53 + scene * 29) % size
            top = (scene * 41 + step * 13) % (height // 2)
            draw.rectangle((x, top, x + size // 16, top + height // 3), fill=(20, 20, 20))
        horizon = height // 3 + (scene * 23) % (height // 2)
        draw.line((0, horizon, size, horizon), fill=(240, 240, 240), width=3)
        if number in (2, 5):  # photo 2: slightly soft burst frame; photo 5: blurred
            image = image.filter(ImageFilter.GaussianBlur(1 if number == 2 else 6))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG")
        data = buffer.getvalue()
        return {"uuid": photo["uuid"], "bytes": len(data), "data": base64.b64encode(data).decode()}

    async def develop_get(self, params: dict[str, Any], _: Progress) -> Any:
        photo = self._resolve(params)[0]
        return {
            "uuid": photo["uuid"],
            "format": photo["format"],
            "settings": dict(photo["settings"]),
        }

    async def develop_apply(self, params: dict[str, Any], progress: Progress) -> Any:
        photos = self._resolve(params)
        if params.get("dry_run"):
            action = (params.get("history_name") or "Change develop settings").removeprefix(
                "Safelight: "
            )
            return self._plan(photos, f"{action} on {len(photos)} photos")
        for index, photo in enumerate(photos):
            await progress(index, len(photos), "Develop")
            snapshot = params.get("snapshot")
            if snapshot and all(s["name"] != snapshot for s in photo["snapshots"]):
                photo["snapshots"].append(
                    {"id": f"S{len(photo['snapshots']) + 1}", "name": snapshot}
                )
            for name, value in params["settings"].items():
                key = {"Exposure": "Exposure2012", "Contrast": "Contrast2012"}.get(name, name)
                if params.get("relative"):
                    value = photo["settings"].get(key, 0) + value
                photo["settings"][key] = value
        return {"requested": len(photos), "updated": len(photos), "failures": []}

    async def metadata_set(self, params: dict[str, Any], _: Progress) -> Any:
        photos = self._resolve(params)
        if params.get("dry_run"):
            return self._plan(photos, f"Change metadata of {len(photos)} photos")
        geometry = params["fields"].get("geometry_by", "none")
        if geometry not in ("safelight", "user", "by_hand", "none"):
            raise CommandError("COMMAND_FAILED", "Invalid value for 'geometry_by'")
        changes = []
        for photo in photos:
            before = {name: self._field(photo, name) for name in params["fields"]}
            for name, value in params["fields"].items():
                if (name in ("geometry_by", "label", "safelight_label") and value == "none") or (
                    name == "reject_reason" and not value
                ):
                    value = None
                photo[name] = value
            after = {name: self._field(photo, name) for name in params["fields"]}
            changed = [name for name in before if before[name] != after[name]]
            if changed:
                changes.append(
                    {
                        "uuid": photo["uuid"],
                        "file_name": photo["file_name"],
                        "before": {name: before[name] for name in changed},
                        "after": {name: after[name] for name in changed},
                    }
                )
        return {
            "requested": len(photos),
            "updated": len(photos),
            "failures": [],
            "changes": changes,
        }

    @staticmethod
    def _field(photo: dict[str, Any], name: str) -> Any:
        """A field as metadata.set takes it (as the plugin reads it back for History)."""
        value = photo.get(name)
        if name in ("label", "geometry_by", "safelight_label"):
            return value or "none"
        if name in ("rating", "pick"):
            return value or 0
        if name in ("gps", "gps_altitude"):
            return value if value is not None else (False if name == "gps" else None)
        if name not in ("validated",):
            return value or ""
        if name == "validated":
            return value is True
        return value

    async def keywords_add(self, params: dict[str, Any], _: Progress) -> Any:
        photos = self._resolve(params)
        if params.get("dry_run"):
            return self._plan(photos, "Add keywords")
        for photo in photos:
            photo["keywords"].extend(k for k in params["keywords"] if k not in photo["keywords"])
        return {"requested": len(photos), "updated": len(photos), "keywords_not_created": []}

    async def masks_list(self, params: dict[str, Any], _: Progress) -> Any:
        photo = self._resolve(params)[0]
        return {"uuid": photo["uuid"], "masks": photo["masks"]}

    async def snapshots_list(self, params: dict[str, Any], _: Progress) -> Any:
        photo = self._resolve(params)[0]
        return {"uuid": photo["uuid"], "snapshots": photo["snapshots"]}

    # -- develop, continued: same checks on parameters as the plugin ------------------------

    @staticmethod
    def _batch(photos: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
        return {"requested": len(photos), "updated": len(photos), "failures": [], **extra}

    async def develop_copy(self, params: dict[str, Any], _: Progress) -> Any:
        source = self.photos.get(params.get("from", ""))
        if source is None:
            raise CommandError("COMMAND_FAILED", f"No photo found with id {params.get('from')}")
        photos = self._resolve(params)
        if params.get("dry_run"):
            return self._plan(photos, f"Copy develop settings to {len(photos)} photos")
        keys = params.get("keys") or list(source["settings"])
        for photo in photos:
            for name in keys:
                key = {"Exposure": "Exposure2012", "Contrast": "Contrast2012"}.get(name, name)
                photo["settings"][key] = source["settings"][key]
        return self._batch(photos)

    async def auto_tone(self, params: dict[str, Any], _: Progress) -> Any:
        photos = self._resolve(params)
        if params.get("dry_run"):
            return self._plan(photos, f"Apply Auto Tone to {len(photos)} photos")
        for photo in photos:
            photo["settings"]["Exposure2012"] = 0.35
        return self._batch(photos)

    async def auto_white_balance(self, params: dict[str, Any], _: Progress) -> Any:
        photos = self._resolve(params)
        if params.get("dry_run"):
            return self._plan(photos, f"Set white balance to Auto on {len(photos)} photos")
        for photo in photos:
            photo["settings"]["WhiteBalance"] = "Auto"
        return self._batch(photos)

    async def develop_reset(self, params: dict[str, Any], _: Progress) -> Any:
        photos = self._resolve(params)
        if params.get("dry_run"):
            return self._plan(photos, f"Reset all develop settings of {len(photos)} photos")
        for photo in photos:
            photo["settings"] = {}
        return self._batch(photos)

    async def presets_list(self, _: dict[str, Any], __: Progress) -> Any:
        return {"count": len(self.presets), "presets": self.presets}

    async def apply_preset(self, params: dict[str, Any], _: Progress) -> Any:
        preset = next((p for p in self.presets if p["uuid"] == params.get("preset_uuid")), None)
        if preset is None:
            raise CommandError("COMMAND_FAILED", "No develop preset with this id")
        photos = self._resolve(params)
        if params.get("dry_run"):
            return self._plan(photos, f"Apply preset to {len(photos)} photos")
        for photo in photos:
            photo["preset"] = (preset["name"], params.get("amount"))
            # A preset changes settings, as in Lightroom.
            if preset["uuid"] == "PRESET-2":
                photo["settings"]["ConvertToGrayscale"] = True
            else:
                photo["settings"]["Contrast2012"] = 20
        return self._batch(photos, preset=preset["name"])

    async def snapshots_create(self, params: dict[str, Any], _: Progress) -> Any:
        if not params.get("name"):
            raise CommandError("COMMAND_FAILED", "name is required")
        photos = self._resolve(params)
        if params.get("dry_run"):
            return self._plan(photos, f"Create snapshot on {len(photos)} photos")
        for photo in photos:
            photo["snapshots"].append(
                {"id": f"S{len(photo['snapshots']) + 1}", "name": params["name"]}
            )
        return self._batch(photos)

    def _snapshot(self, params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        photo = self._resolve(params)[0]  # the first photo only, like the plugin
        for item in photo["snapshots"]:
            if params.get("name") == item["name"]:
                return photo, item
        raise CommandError("COMMAND_FAILED", "No snapshot with this id or name on this photo")

    async def snapshots_apply(self, params: dict[str, Any], _: Progress) -> Any:
        photo, item = self._snapshot(params)
        photo["applied_snapshot"] = item["name"]
        return {"uuid": photo["uuid"], "applied": item["name"]}

    async def snapshots_delete(self, params: dict[str, Any], _: Progress) -> Any:
        photo, item = self._snapshot(params)
        if params.get("dry_run"):
            return {"dry_run": True, "affected": 1, "summary": "Delete snapshot"}
        photo["snapshots"].remove(item)
        return {"uuid": photo["uuid"], "deleted": item["name"]}

    # -- masks --------------------------------------------------------------------------------

    def _mask(self, params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        photo = self._resolve(params)[0]
        for mask in photo["masks"]:
            if params.get("mask_id") in (mask["id"], mask["name"]):
                return photo, mask
        raise CommandError("COMMAND_FAILED", f"No mask '{params.get('mask_id')}' on this photo")

    async def masks_create(self, params: dict[str, Any], _: Progress) -> Any:
        if params.get("kind") not in ("subject", "sky", "background", "people"):
            raise CommandError("COMMAND_FAILED", "kind must be subject, sky, background or people")
        photo = self._resolve(params)[0]
        if params.get("dry_run"):
            return {"dry_run": True, "affected": 1, "summary": "Create a mask"}
        mask = {
            "id": f"M{len(photo['masks']) + 1}",
            "name": params["kind"],
            "inverted": False,
            "adjustments": {},
        }
        photo["masks"].append(mask)
        return {"uuid": photo["uuid"], "mask_id": mask["id"], "kind": params["kind"]}

    async def masks_adjust(self, params: dict[str, Any], _: Progress) -> Any:
        if not params.get("adjustments"):
            raise CommandError("COMMAND_FAILED", "adjustments must be a non-empty object")
        photo, mask = self._mask(params)
        if params.get("dry_run"):
            return {"dry_run": True, "affected": 1, "summary": "Adjust mask"}
        for name, value in params["adjustments"].items():
            base = mask["adjustments"].get(name, 0) if params.get("relative") else 0
            mask["adjustments"][name] = base + value
        return {"uuid": photo["uuid"], "mask": dict(mask)}

    async def masks_invert(self, params: dict[str, Any], _: Progress) -> Any:
        photo, mask = self._mask(params)
        if params.get("dry_run"):
            return {"dry_run": True, "affected": 1, "summary": "Invert mask"}
        mask["inverted"] = not mask["inverted"]
        return {"uuid": photo["uuid"], "inverted": mask["id"]}

    async def masks_delete(self, params: dict[str, Any], _: Progress) -> Any:
        photo, mask = self._mask(params)
        if params.get("dry_run"):
            return {"dry_run": True, "affected": 1, "summary": "Delete mask"}
        photo["masks"].remove(mask)
        return {"uuid": photo["uuid"], "deleted": mask["id"]}

    # -- keywords, organization, export -------------------------------------------------------

    async def keywords_remove(self, params: dict[str, Any], _: Progress) -> Any:
        if not params.get("keywords"):
            raise CommandError("COMMAND_FAILED", "keywords must be a non-empty list")
        photos = self._resolve(params)
        if params.get("dry_run"):
            return self._plan(photos, f"Remove keywords from {len(photos)} photos")
        known = {k for photo in self.photos.values() for k in photo["keywords"]}
        for photo in photos:
            photo["keywords"] = [k for k in photo["keywords"] if k not in params["keywords"]]
        missing = [k for k in params["keywords"] if k not in known]
        return self._batch(photos, keywords_not_found=missing)

    async def keywords_list(self, params: dict[str, Any], _: Progress) -> Any:
        found = sorted({k for photo in self.photos.values() for k in photo["keywords"]})
        query = (params.get("query") or "").lower()
        found = [k for k in found if query in k.lower()]
        return {"total": len(found), "keywords": found[: int(params.get("limit", 500))]}

    async def rotate(self, params: dict[str, Any], _: Progress) -> Any:
        if params.get("direction") not in ("left", "right"):
            raise CommandError("COMMAND_FAILED", "direction must be left or right")
        photos = self._resolve(params)
        if params.get("dry_run"):
            return self._plan(photos, f"Rotate {len(photos)} photos")
        for photo in photos:
            photo["rotation"] = params["direction"]
        return self._batch(photos)

    async def create_virtual_copies(self, params: dict[str, Any], _: Progress) -> Any:
        photos = self._resolve(params)
        if params.get("dry_run"):
            return self._plan(photos, f"Create a virtual copy of {len(photos)} photos")
        copies = []
        for photo in photos:
            uuid = f"{photo['uuid']}-COPY"
            self.photos[uuid] = {**photo, "uuid": uuid, "copy_name": params.get("name")}
            copies.append(uuid)
        return {"requested": len(photos), "copies": copies, "missing": []}

    async def export(self, params: dict[str, Any], _: Progress) -> Any:
        if params.get("format", "JPEG") not in ("JPEG", "TIFF", "PNG", "DNG", "ORIGINAL"):
            raise CommandError("COMMAND_FAILED", "unknown format")
        if not str(params.get("destination", "")).startswith("/"):
            raise CommandError("COMMAND_FAILED", "destination must be an absolute folder path")
        if params.get("if_exists", "rename") not in ("rename", "overwrite", "skip"):
            raise CommandError("COMMAND_FAILED", "if_exists must be rename, overwrite or skip")
        photos = self._resolve(params)
        if params.get("dry_run"):
            return self._plan(photos, f"Export {len(photos)} photos")
        self.exports.append(params)
        files = [f"{params['destination']}/{p['file_name']}" for p in photos]
        return {"destination": params["destination"], "files": files, "failures": []}

    async def collections_list(self, _: dict[str, Any], __: Progress) -> Any:
        return {
            "count": len(self.collections),
            "collections": [
                {k: v for k, v in c.items() if k != "photos"} for c in self.collections
            ],
        }

    # -- Safelight's lists, like the plugin (Metadata.lua) --------------------------------

    @staticmethod
    def _changed_words(current: str | None, add: Any, remove: Any) -> str | None:
        def words(text: Any) -> list[str]:
            out: list[str] = []
            for part in (text or "").split(",") if isinstance(text, str) else []:
                word = part.strip()
                if word and word.lower() not in (w.lower() for w in out):
                    out.append(word)
            return out

        removed = {w.lower() for w in remove or [] if isinstance(w, str)}
        kept = [w for w in words(current) if w.lower() not in removed]
        for word in add or []:
            if (
                isinstance(word, str)
                and word.strip()
                and word.lower() not in (w.lower() for w in kept)
            ):
                kept.append(word.strip())
        order = [k.word.lower() for k in KINDS]

        def rank(item: tuple[int, str]) -> tuple[int, int]:
            index, word = item
            return (order.index(word.lower()) if word.lower() in order else len(order), index)

        ordered = [w for _, w in sorted(enumerate(kept), key=rank)]
        return ", ".join(ordered) or None

    @staticmethod
    def _words(text: Any) -> list[str]:
        return [w.strip() for w in text.split(",") if w.strip()] if isinstance(text, str) else []

    @staticmethod
    def _is_safelight_color(photo: dict[str, Any], legacy: str | None) -> bool:
        label = photo["label"] or "none"
        if label == "none":
            return True
        record = photo.get("safelight_label")
        if record == "user":
            return False
        if record:
            return label == record
        return bool(legacy and legacy != "none" and label == legacy) and photo["geometry_by"] in (
            "safelight",
            "by_hand",
        )

    def _recolor(self, photo: dict[str, Any], labels: dict[str, Any]) -> None:
        if not self._is_safelight_color(photo, labels.get("legacy")):
            photo["safelight_label"] = "user"
            return
        if photo["validated"]:
            return
        want = "none"
        if photo["to_check"]:
            want = labels["to_check"]
        elif photo["to_edit"]:
            want = labels["to_edit"]
        photo["label"] = None if want == "none" else want
        photo["safelight_label"] = None if want == "none" else want

    def _set_state(self, photo: dict[str, Any], change: dict[str, Any], labels: dict[str, Any]):
        photo["to_check"] = self._changed_words(
            photo["to_check"], change.get("add_check"), change.get("remove_check")
        )
        photo["to_edit"] = self._changed_words(
            photo["to_edit"], change.get("add_edit"), change.get("remove_edit")
        )
        geometry = change.get("geometry")
        if geometry and photo["geometry_by"] == geometry[0]:
            photo["geometry_by"] = geometry[1]
        self._recolor(photo, labels)

    @staticmethod
    def _to_edit_change(words: list[str]) -> dict[str, Any]:
        has = any(w.lower() == "geometry" for w in words)
        return {
            "remove_check": words,
            "add_edit": words,
            "geometry": ("safelight", "by_hand") if has else None,
        }

    @staticmethod
    def _done_change(words: list[str]) -> dict[str, Any]:
        has = any(w.lower() == "geometry" for w in words)
        return {"remove_edit": words, "geometry": ("by_hand", "user") if has else None}

    async def state(self, params: dict[str, Any], _: Progress) -> Any:
        action = params.get("action")
        if action not in ("check", "to_edit", "done"):
            raise CommandError("COMMAND_FAILED", "action must be check, to_edit or done")
        labels = params.get("labels")
        if not isinstance(labels, dict):
            raise CommandError("COMMAND_FAILED", "labels are required")
        photos = self._resolve(params)
        if params.get("dry_run"):
            if action == "done":
                return self._plan(photos, f"Mark {len(photos)} photos as done")
            return self._plan(photos, f"Change Safelight's lists for {len(photos)} photos")
        for photo in photos:
            if action == "check":
                change = {"add_check": params.get("add"), "remove_check": params.get("remove")}
            elif action == "to_edit":
                add = params.get("add")
                change = self._to_edit_change(
                    add if add is not None else self._words(photo["to_check"])
                )
            else:
                remove = params.get("remove")
                change = self._done_change(
                    remove if remove is not None else self._words(photo["to_edit"])
                )
            self._set_state(photo, change, labels)
        return {"requested": len(photos), "updated": len(photos), "failures": [], "missing": []}

    async def revert(self, params: dict[str, Any], _: Progress) -> Any:
        """Like the plugin: puts back the settings that still have Safelight's value."""
        values = params.get("values")
        labels = params.get("labels")
        if not isinstance(values, dict) or not isinstance(labels, dict):
            raise CommandError("COMMAND_FAILED", "values and labels are required")
        photos = self._resolve(params)
        if params.get("dry_run"):
            return self._plan(photos, f"Revert Safelight's changes on {len(photos)} photos")
        failures, reverted, kept = [], [], {}
        for photo in photos:
            wanted = values.get(photo["uuid"])
            if not isinstance(wanted, dict):
                failures.append(
                    {
                        "uuid": photo["uuid"],
                        "error": "Safelight has no values from before for this photo",
                    }
                )
                continue
            state = self._edit_state(photo)

            def near(now: Any, expect: Any) -> bool:
                return same(now, expect) or (now in (None, [], {}) and expect in (None, [], {}))

            changed_since = {
                value.get("group", key) if isinstance(value, dict) else key
                for key, value in wanted.items()
                if not isinstance(value, dict) or not near(state.get(key), value.get("expect"))
            }
            left = []
            for key, value in wanted.items():
                if not isinstance(value, dict):
                    left.append(key)
                    continue
                if value.get("group", key) not in changed_since:
                    if key == "MaskGroupBasedCorrections":
                        photo["masks"] = copy.deepcopy(value.get("put") or [])
                    else:
                        photo["settings"][key] = value.get("put")
                else:
                    left.append(key)
            if left:
                kept[photo["uuid"]] = sorted(left)
            self._set_state(photo, self._to_edit_change(self._words(photo["to_check"])), labels)
            reverted.append(photo["uuid"])
        return {
            "requested": len(photos),
            "updated": len(reverted),
            "failures": failures,
            "reverted": reverted,
            **({"kept": kept} if kept else {}),  # the plugin leaves it out when empty
            "missing": [],
        }

    async def tidy(self, params: dict[str, Any], _: Progress) -> Any:
        """Like the plugin: validated photos lose the color Safelight gave them and leave
        its lists; a color the user changed since is theirs; Safelight's own colors are
        commands; photos straightened before the lists existed join them, once."""
        changed, cleared, recolored = [], [], []
        commands: dict[str, list[str]] = {"validated": [], "to_edit": [], "done": []}
        legacy = params["legacy_label"]
        labels = params.get("labels")
        migrate = isinstance(labels, dict) and not self.lists_migrated
        migrated = 0
        for photo in self.photos.values():
            label = photo["label"] or "none"
            record = photo.get("safelight_label")
            mine = record
            if not mine and photo["geometry_by"] in ("safelight", "by_hand"):
                mine = legacy if legacy != "none" and label == legacy else None
            if photo["validated"]:
                if record == "user":
                    pass
                elif record and label != record:
                    photo["safelight_label"] = "user"
                elif mine:
                    validated_label = params["validated_label"]
                    photo["label"] = None if validated_label == "none" else validated_label
                    photo["safelight_label"] = None
                    changed.append(photo["uuid"])
                if photo["to_check"] or photo["to_edit"]:
                    photo["to_check"] = photo["to_edit"] = None
                    cleared.append(photo["uuid"])
                continue
            pre = (photo["geometry_by"], photo["to_check"], photo["to_edit"])
            if record and record != "user" and label != record:
                command = None
                if labels and record == labels["to_check"] and photo["to_check"]:
                    if label == "none":
                        command = "validated"
                    elif label == labels["to_edit"]:
                        command = "to_edit"
                elif (
                    labels
                    and record == labels["to_edit"]
                    and photo["to_edit"]
                    and not photo["to_check"]
                    and label == "none"
                ):
                    command = "done"
                if command is None:
                    photo["safelight_label"] = "user"
                else:
                    with_legacy = {**labels, "legacy": legacy}
                    if command == "validated":
                        photo["validated"] = True
                        photo["to_check"] = photo["to_edit"] = None
                        photo["safelight_label"] = "user"  # any color from now on is theirs
                    elif command == "to_edit":
                        photo["safelight_label"] = label
                        words = self._words(photo["to_check"])
                        self._set_state(photo, self._to_edit_change(words), with_legacy)
                    else:
                        photo["safelight_label"] = None
                        words = self._words(photo["to_edit"])
                        self._set_state(photo, self._done_change(words), with_legacy)
                    commands[command].append(photo["uuid"])
            elif labels and record and record != "user" and (photo["to_check"] or photo["to_edit"]):
                # Safelight's color changed in Settings: its photos in a list follow it.
                wanted = labels["to_check"] if photo["to_check"] else labels["to_edit"]
                if wanted != record:
                    self._recolor(photo, {**labels, "legacy": legacy})
                    recolored.append(photo["uuid"])
            # The Geometry field and the lists say the same; once, photos straightened
            # before the lists join To check. Only list fields: the color stays.
            geometry, to_check, to_edit = pre
            in_edit = "geometry" in (w.lower() for w in self._words(to_edit))
            commanded = photo["uuid"] in [u for found in commands.values() for u in found]
            if geometry == "by_hand" and not in_edit:
                if photo["geometry_by"] == "by_hand" and not photo["validated"] and not commanded:
                    photo["to_edit"] = self._changed_words(photo["to_edit"], ["Geometry"], None)
            elif migrate and geometry == "safelight" and not to_check:
                photo["to_check"] = "Geometry"
                migrated += 1
        if migrate:
            self.lists_migrated = True
        validated = [
            u for u in params.get("check") or [] if self.photos.get(u, {}).get("validated")
        ]
        return {
            "changed": changed,
            "validated": validated,
            "cleared": cleared,
            "commands": commands,
            "migrated": migrated,
            "recolored": recolored,
        }

    async def safelight_collections(self, params: dict[str, Any], _: Progress) -> Any:
        """Like the plugin: Safelight's collection set and smart collections, by name."""
        changed = self.safelight_set != {"set": params["set"], **params["names"]}
        self.safelight_set = {"set": params["set"], **params["names"]}
        wanted = {k: v for k, v in params["names"].items() if isinstance(v, str) and v}
        has_set = self.lightroom_collections.get("set")
        # Like the plugin, which keeps the ids of the collections it was given only.
        self.lightroom_collections = dict(wanted)
        if wanted or has_set:
            self.lightroom_collections["set"] = params["set"]  # made only to hold one
        ids = {"set": 100, **{key: 101 + i for i, key in enumerate(params["names"])}}
        return {"changed": changed, "ids": ids}

    async def collections_state(self, _: dict[str, Any], __: Progress) -> Any:
        """Like the plugin: Safelight's collections as they are now, found by id."""
        out = {
            key: {"deleted": True} if name is None else {"name": name}
            for key, name in self.lightroom_collections.items()
        }
        return {"known": bool(out), "collections": out or []}

    async def safelight_photos(self, params: dict[str, Any], _: Progress) -> Any:
        """Like the plugin: the photos in one of Safelight's states (its smart collections)."""
        rules = {
            "to_check": lambda p: bool(p["to_check"]) and not p["validated"],
            "by_hand": lambda p: bool(p["to_edit"]) and not p["validated"],
            "validated": lambda p: p["validated"],
        }
        rule = rules.get(params.get("state"))
        if rule is None:
            raise CommandError("COMMAND_FAILED", "state must be to_check, by_hand or validated")
        found = [p for p in self.photos.values() if rule(p)]
        offset = max(0, int(params.get("offset", 0)))
        limit = max(1, min(int(params.get("limit", 100)), 500))
        return {
            "state": params["state"],
            "total": len(found),
            "offset": offset,
            "limit": limit,
            "photos": [self._summary(p) for p in found[offset : offset + limit]],
        }

    async def show(self, params: dict[str, Any], _: Progress) -> Any:
        """Like the plugin: selects the photos (the fake has no smart collections to show)."""
        photos = self._resolve(params)
        self.selected = [p["uuid"] for p in photos]
        return {"shown": len(photos), "source": "All Photographs", "missing": []}

    async def collections_delete(self, params: dict[str, Any], _: Progress) -> Any:
        found = [c for c in self.collections if c["id"] == params.get("collection_id")]
        if not found:
            raise CommandError("COMMAND_FAILED", "No such collection")
        if params.get("dry_run"):
            return {"dry_run": True, "affected": len(found[0]["photos"]), "summary": "Delete"}
        self.collections.remove(found[0])
        return {"deleted": found[0]["name"]}

    def handlers(self) -> dict[str, Handler]:
        return {
            name: self._checked(
                name,
                self._without_validated(self._recorded(handler))
                if name in EDITING_COMMANDS
                else handler,
            )
            for name, handler in self._handlers().items()
        }

    def _edit_state(self, photo: dict[str, Any]) -> dict[str, Any]:
        """A photo's settings as the plugin reads them (masks are one of them)."""
        # Lightroom reports every setting, also those still at their default.
        state = {**RESET_SETTINGS, **copy.deepcopy(photo["settings"])}
        state["MaskGroupBasedCorrections"] = copy.deepcopy(photo["masks"])
        return state

    def _recorded(self, handler: Handler) -> Handler:
        """Like the plugin's router: the settings that changed, before and after, for
        Safelight's History (the hub keeps them and does not pass them on)."""

        async def recorded(params: dict[str, Any], progress: Progress) -> Any:
            if params.get("dry_run"):
                return await handler(params, progress)
            try:
                photos = self._resolve(params)
            except CommandError:
                return await handler(params, progress)  # the handler refuses it
            before = {p["uuid"]: self._edit_state(p) for p in photos}
            result = await handler(params, progress)
            changes = []
            for photo in photos:
                old, new = before[photo["uuid"]], self._edit_state(photo)
                keys = [k for k in sorted(set(old) | set(new)) if old.get(k) != new.get(k)]
                if keys:
                    changes.append(
                        {
                            "uuid": photo["uuid"],
                            "file_name": photo["file_name"],
                            "before": {k: old[k] for k in keys if k in old},
                            "after": {k: new[k] for k in keys if k in new},
                        }
                    )
            if isinstance(result, dict):
                result["changes"] = changes
            return result

        return recorded

    @staticmethod
    def _checked(name: str, handler: Handler) -> Handler:
        """Like the plugin's router: parameters not declared in commands.json are refused."""

        async def checked(params: dict[str, Any], progress: Progress) -> Any:
            problem = check_params(name, params)
            if problem:
                raise CommandError("BAD_REQUEST", problem)
            return await handler(params, progress)

        return checked

    def _without_validated(self, handler: Handler) -> Handler:
        """Like the plugin's router: validated photos are taken out of edits."""

        async def guarded(params: dict[str, Any], progress: Progress) -> Any:
            if params.get("uuids"):
                ids = [u for u in params["uuids"]]
            elif params.get("target") == "active":
                ids = self.selected[:1]
            elif params.get("target") == "selected":
                ids = list(self.selected)
            else:
                return await handler(params, progress)  # the handler refuses it
            validated = [u for u in ids if self.photos.get(u, {}).get("validated")]
            if not validated:
                return await handler(params, progress)
            kept = [u for u in ids if u not in validated]
            failures = [{"uuid": u, "error": VALIDATED_ERROR} for u in validated]
            if not kept:
                if params.get("dry_run"):
                    return {
                        "dry_run": True,
                        "affected": 0,
                        "validated": validated,
                        "summary": "Nothing to change: the user validated these photos",
                        "missing": [],
                    }
                return {"requested": len(validated), "updated": 0, "failures": failures}
            result = await handler({**params, "uuids": kept, "target": None}, progress)
            result["validated"] = validated
            if not params.get("dry_run"):
                result["requested"] = result.get("requested", 0) + len(validated)
                result["failures"] = [*(result.get("failures") or []), *failures]
            return result

        return guarded

    def _handlers(self) -> dict[str, Handler]:
        return {
            "catalog.info": self.info,
            "photos.get": self.get,
            "photos.search": self.search,
            "photos.preview": self.preview,
            "photos.show": self.show,
            "develop.get": self.develop_get,
            "develop.apply": self.develop_apply,
            "metadata.set": self.metadata_set,
            "keywords.add": self.keywords_add,
            "masks.list": self.masks_list,
            "snapshots.list": self.snapshots_list,
            "develop.copy": self.develop_copy,
            "develop.auto_tone": self.auto_tone,
            "develop.auto_white_balance": self.auto_white_balance,
            "develop.reset": self.develop_reset,
            "develop.apply_preset": self.apply_preset,
            "presets.list": self.presets_list,
            "snapshots.create": self.snapshots_create,
            "snapshots.apply": self.snapshots_apply,
            "snapshots.delete": self.snapshots_delete,
            "masks.create": self.masks_create,
            "masks.adjust": self.masks_adjust,
            "masks.invert": self.masks_invert,
            "masks.delete": self.masks_delete,
            "keywords.remove": self.keywords_remove,
            "keywords.list": self.keywords_list,
            "photos.rotate": self.rotate,
            "photos.create_virtual_copies": self.create_virtual_copies,
            "export.photos": self.export,
            "collections.list": self.collections_list,
            "collections.delete": self.collections_delete,
            "safelight.tidy": self.tidy,
            "safelight.collections": self.safelight_collections,
            "safelight.photos": self.safelight_photos,
            "safelight.collections_state": self.collections_state,
            "safelight.state": self.state,
            "safelight.revert": self.revert,
        }
