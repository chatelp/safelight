"""What Safelight changed on each photo, so the user can check it or put it back.

After every edit an AI client makes, the hub sorts the settings that changed into kinds
(geometry, white balance, exposure...). The kinds the user listed in Settings (To Check)
go into the photo's "To check" field in the catalog, and Lightroom's smart collection and
the app's list follow that field. For Revert, the hub keeps, per photo, each setting's
value from before Safelight's first change and after its last one, in
`<Safelight home>/changes/`, one file per photo. A setting someone else changed between
two of Safelight's changes starts again from that value: Revert never puts back a value
from before the user's own work.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .history import _LEGACY_KEYS, TOO_LARGE

LOGGER = logging.getLogger("safelight.changes")

KEEP_DAYS = 90
# The plugin reads the values of at most this many photos per edit (Develop.lua).
VALUES_PHOTOS = 1000
# The History name of undo_straighten's edits: they put photos back, not change them.
PUT_BACK = "Safelight: Put back"


@dataclass(frozen=True)
class Kind:
    id: str
    # The word in the catalog's fields and in the app (docs/DESIGN.md: plain words).
    word: str
    # In the default To Check list.
    default: bool


KINDS = (
    Kind("geometry", "Geometry", True),
    Kind("white_balance", "White Balance", True),
    Kind("exposure", "Exposure", True),
    Kind("profile", "Profile", True),
    Kind("preset", "Preset", True),
    Kind("masks", "Masks", True),
    Kind("remove", "Remove", True),
    Kind("tone", "Tone", False),
    Kind("color", "Color", False),
    Kind("detail", "Detail", False),
)
KIND_IDS = tuple(kind.id for kind in KINDS)
DEFAULT_KINDS = tuple(kind.id for kind in KINDS if kind.default)
WORDS = {kind.id: kind.word for kind in KINDS}
DEFAULT_EXPOSURE_EV = 0.5

_EXACT = {
    "WhiteBalance": "white_balance",
    "Temperature": "white_balance",
    "Tint": "white_balance",
    "IncrementalTemperature": "white_balance",
    "IncrementalTint": "white_balance",
    "Exposure2012": "exposure",
    "Exposure": "exposure",
    "CameraProfile": "profile",
    "ConvertToGrayscale": "profile",
    "Look": "profile",
    "MaskGroupBasedCorrections": "masks",
    "GradientBasedCorrections": "masks",
    "CircularGradientBasedCorrections": "masks",
    "PaintBasedCorrections": "masks",
    "RetouchInfo": "remove",
    "RetouchAreas": "remove",
    "Contrast2012": "tone",
    "Highlights2012": "tone",
    "Shadows2012": "tone",
    "Whites2012": "tone",
    "Blacks2012": "tone",
    "Contrast": "tone",
    "Highlights": "tone",
    "Shadows": "tone",
    "Whites": "tone",
    "Blacks": "tone",
    "Brightness": "tone",
    "FillLight": "tone",
    "HighlightRecovery": "tone",
    "Clarity2012": "tone",
    "Clarity": "tone",
    "Texture": "tone",
    "Dehaze": "tone",
    "Vibrance": "color",
    "Saturation": "color",
    "ShadowTint": "color",
    "RedHue": "color",
    "RedSaturation": "color",
    "GreenHue": "color",
    "GreenSaturation": "color",
    "BlueHue": "color",
    "BlueSaturation": "color",
    "Sharpness": "detail",
    "LuminanceSmoothing": "detail",
    "ColorNoiseReduction": "detail",
    "AutoLateralCA": "detail",
    "EnableDetail": "detail",
}
_PREFIXES = (
    ("Perspective", "geometry"),
    ("Upright", "geometry"),
    ("Crop", "geometry"),
    ("ToneCurve", "tone"),
    ("Parametric", "tone"),
    ("HueAdjustment", "color"),
    ("SaturationAdjustment", "color"),
    ("LuminanceAdjustment", "color"),
    ("ColorGrade", "color"),
    ("SplitToning", "color"),
    ("GrayMixer", "color"),
    ("Sharpen", "detail"),
    ("LuminanceNoise", "detail"),
    ("ColorNoise", "detail"),
    ("LensProfile", "detail"),
    ("LensManual", "detail"),
    ("Defringe", "detail"),
)
# Settings holding a list of areas: no list before means an empty one.
LIST_KEYS = frozenset(
    {
        "MaskGroupBasedCorrections",
        "GradientBasedCorrections",
        "CircularGradientBasedCorrections",
        "PaintBasedCorrections",
        "RetouchInfo",
        "RetouchAreas",
    }
)


# Where Lightroom keeps the details of an Upright correction: they follow the settings
# above (PerspectiveUpright, UprightFourSegmentsCount) and are no change of their own.
_DETAILS = ("UprightFourSegments_", "UprightTransform_", "UprightPreview", "UprightVersion")


def kind_of(key: str) -> str | None:
    """The kind of change a Develop setting belongs to, None for one outside the list."""
    if key.startswith(_DETAILS):
        return None
    if key in _EXACT:
        return _EXACT[key]
    for prefix, kind in _PREFIXES:
        if key.startswith(prefix):
            return kind
    return None


def group_of(key: str) -> str:
    """The settings Revert puts back together: a kind's settings depend on each other
    (WhiteBalance and Temperature, the crop and the transform), so a kind is put back
    only when none of its settings changed since."""
    if key.startswith(_DETAILS):
        return "geometry"
    return kind_of(key) or key


def same(a: Any, b: Any) -> bool:
    """Equal values, numbers within a rounding error (JSON may round the last digit)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, int | float) and isinstance(b, int | float):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b, strict=True))
    return a == b


def words(kinds: list[str] | tuple[str, ...] | set[str]) -> list[str]:
    """Kinds in the words of the catalog's fields, in the order of the To Check list."""
    return [WORDS[k] for k in KIND_IDS if k in kinds]


# -- the record of one photo --------------------------------------------------------------


def _name(photo_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", photo_id)


@dataclass
class Record:
    """Safelight's changes to one photo since the user last checked it."""

    uuid: str
    before: dict[str, Any]
    after: dict[str, Any]
    # Keys a value was missing for before Safelight's change (a mask added).
    added: list[str]
    preset: str | None = None
    clients: list[str] | None = None
    updated: float = 0.0

    def kinds(self, exposure_ev: float) -> set[str]:
        """The kinds of the settings that differ from before, Exposure from `exposure_ev`."""
        out: set[str] = set()
        for key in self.after:
            kind = kind_of(key)
            if kind is None:
                continue
            if kind == "exposure":
                old, new = self.before.get(key, 0), self.after.get(key)
                if (
                    isinstance(old, int | float)
                    and isinstance(new, int | float)
                    and abs(new - old) < exposure_ev - 1e-9
                ):
                    continue
            out.add(kind)
        if self.preset and self.after:
            out.add("preset")
        return out

    def to_json(self) -> dict[str, Any]:
        return {
            "uuid": self.uuid,
            "before": self.before,
            "after": self.after,
            "added": self.added,
            "preset": self.preset,
            "clients": self.clients or [],
            "updated": self.updated,
        }

    @classmethod
    def from_json(cls, data: Any) -> Record | None:
        if not isinstance(data, dict) or not isinstance(data.get("uuid"), str):
            return None
        before, after = data.get("before"), data.get("after")
        if not isinstance(before, dict) or not isinstance(after, dict):
            return None
        added = [k for k in data.get("added") or [] if isinstance(k, str)]
        clients = [c for c in data.get("clients") or [] if isinstance(c, str)]
        preset = data.get("preset") if isinstance(data.get("preset"), str) else None
        updated = data.get("updated")
        return cls(
            uuid=data["uuid"],
            before=before,
            after=after,
            added=added,
            preset=preset,
            clients=clients,
            updated=float(updated) if isinstance(updated, int | float) else 0.0,
        )

    def revert_values(self) -> tuple[dict[str, dict[str, Any]], list[str]]:
        """What Revert writes: `{key: {"expect": Safelight's value, "put": the value
        before, "group": the settings put back together}}`; and the settings it cannot
        put back (too large to have been kept, or missing before and not a list)."""
        values: dict[str, dict[str, Any]] = {}
        cannot: list[str] = []
        for key, now in self.after.items():
            if now == TOO_LARGE or self.before.get(key) == TOO_LARGE:
                cannot.append(key)
            elif key in self.added:
                if key in LIST_KEYS:
                    values[key] = {"expect": now, "put": [], "group": group_of(key)}
                elif kind_of(key) is not None:
                    cannot.append(key)  # a detail with no value before does no harm
            elif key in self.before:
                values[key] = {"expect": now, "put": self.before[key], "group": group_of(key)}
        return values, sorted(cannot)


class ChangeStore:
    """The records of the photos Safelight changed, one JSON file each."""

    def __init__(self, folder: Path | None) -> None:
        self.folder = folder
        # Without a folder (tests, a hub without a home): kept in memory.
        self._memory: dict[str, Record] = {}

    def _path(self, uuid: str) -> Path | None:
        return self.folder / f"{_name(uuid)}.json" if self.folder else None

    def get(self, uuid: str) -> Record | None:
        path = self._path(uuid)
        if path is None or not path.exists():
            return self._memory.get(uuid) if self.folder is None else None
        try:
            return Record.from_json(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None

    def put(self, record: Record) -> None:
        if not record.after:
            self.forget([record.uuid])
            return
        path = self._path(record.uuid)
        if path is None:
            self._memory[record.uuid] = record
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                path.parent.chmod(0o700)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(record.to_json()), encoding="utf-8")
            os.replace(tmp, path)
        except (OSError, TypeError, ValueError):
            LOGGER.exception("Cannot keep Safelight's changes to %s", record.uuid)

    def forget_kind(self, uuids: list[str], kind: str) -> None:
        """Forgets the values of one kind of change (put back by other means)."""
        for uuid in uuids:
            record = self.get(uuid)
            if record is None:
                continue
            for key in [k for k in record.after if group_of(k) == kind]:
                record.after.pop(key, None)
                record.before.pop(key, None)
                if key in record.added:
                    record.added.remove(key)
            self.put(record)

    def forget(self, uuids: list[str]) -> None:
        for uuid in uuids:
            path = self._path(uuid)
            if path is None:
                self._memory.pop(uuid, None)
            else:
                with contextlib.suppress(OSError):
                    path.unlink()

    def prune(self, keep_days: int = KEEP_DAYS) -> None:
        if self.folder is None or not self.folder.exists():
            return
        limit = time.time() - keep_days * 86400
        for path in self.folder.glob("*.json"):
            with contextlib.suppress(OSError):
                if path.stat().st_mtime < limit:
                    path.unlink()

    def add(
        self,
        changes: list[dict[str, Any]],
        *,
        command: str,
        client: str,
        result: dict[str, Any] | None = None,
    ) -> list[Record]:
        """Takes in the values an edit changed; returns the updated records."""
        out = []
        preset = (result or {}).get("preset") if command == "develop.apply_preset" else None
        for change in changes:
            if not isinstance(change, dict) or not isinstance(change.get("uuid"), str):
                continue
            before = change.get("before") if isinstance(change.get("before"), dict) else {}
            after = change.get("after") if isinstance(change.get("after"), dict) else {}
            record = self.get(change["uuid"]) or Record(change["uuid"], {}, {}, [])
            for key in set(before) | set(after):
                if key in _LEGACY_KEYS and after.get(key) is None:
                    continue  # dropped by Lightroom with an older process
                if key in LIST_KEYS and key not in after:
                    after = {**after, key: []}  # the last mask deleted: an empty list
                old, new = before.get(key), after.get(key)
                if key not in record.after or not same(record.after[key], old):
                    # Safelight's first change to it, or someone changed it since.
                    record.before.pop(key, None)
                    if key in record.added:
                        record.added.remove(key)
                    if key in before:
                        record.before[key] = old
                    else:
                        record.added.append(key)
                if key in after:
                    record.after[key] = new
                else:
                    record.after.pop(key, None)  # gone: nothing to put back
                    record.before.pop(key, None)
                    if key in record.added:
                        record.added.remove(key)
                    continue
                back = (key in record.added and new in ([], {})) or (
                    key in record.before and same(record.before[key], new)
                )
                if back:  # back to where it was before Safelight
                    record.after.pop(key, None)
                    record.before.pop(key, None)
                    if key in record.added:
                        record.added.remove(key)
            if isinstance(preset, str):
                record.preset = preset
            if not record.after:
                record.preset = None
            record.clients = list(dict.fromkeys([*(record.clients or []), client]))
            record.updated = time.time()
            self.put(record)
            out.append(record)
        return out
