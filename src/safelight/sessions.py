"""History as work sessions: what one AI client (or the user) did in one sitting.

An AI client looks at hundreds of photos for a few changes, so a plain list hides what
matters. A session puts together everything a client did without a long pause. Inside it,
reads in a row become one step ("Looked at 312 previews"), and so does the same change
made again and again.

Sessions are built entry by entry as History grows, so listing them stays quick.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta
from typing import Any

PAUSE = timedelta(minutes=20)  # a client quiet for longer starts a new session
BARS = 40  # parts of a session's activity strip
MAX_STEPS = 100  # steps listed per session, the newest
MAX_STEP_ENTRIES = 50  # changes listed per step, the newest
MAX_HIGHLIGHTS = 4
SAMPLE_PHOTOS = 8


def is_look(entry: dict[str, Any]) -> bool:
    """A read that worked: only context. A failed one is worth its own line."""
    return entry.get("kind") == "read" and entry.get("state") == "succeeded"


def _failed(entry: dict[str, Any]) -> bool:
    return entry.get("state") in ("failed", "cancelled")


def _part(entry: dict[str, Any]) -> str:
    """What the entry counts as in the strips: looks, changes, failed or declined."""
    if _failed(entry):
        return "failed"
    if entry.get("kind") == "declined":
        return "declined"
    return "looks" if entry.get("kind") == "read" else "changes"


def _counts() -> dict[str, int]:
    return {"looks": 0, "changes": 0, "failed": 0, "declined": 0}


def _add_photos(photos: list[str], entry: dict[str, Any]) -> None:
    sample = entry.get("sample")
    for photo in sample if isinstance(sample, list) else []:
        if isinstance(photo, str) and len(photos) < SAMPLE_PHOTOS and photo not in photos:
            photos.append(photo)


def _add_look(looked: dict[str, dict[str, Any]], entry: dict[str, Any]) -> None:
    title = entry["title"]
    item = looked.setdefault(title, {"title": title, "command": entry.get("command"), "count": 0})
    item["count"] += 1


def _by_count(items: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(items.values(), key=lambda item: -item["count"])


class Step:
    """Consecutive looks, or the same change made one or more times."""

    def __init__(self, entry: dict[str, Any]) -> None:
        self.look = is_look(entry)
        self.first = entry
        self.end: str = entry["time"]
        self.count = 0
        self.looks = 0  # taken between the same changes
        self.looked: dict[str, dict[str, Any]] = {}
        self.photos: list[str] = []
        self.entries: list[dict[str, Any]] = []
        self.add(entry)

    def takes(self, entry: dict[str, Any]) -> bool:
        if self.look or is_look(entry):
            return self.look and is_look(entry)
        return all(self.first.get(k) == entry.get(k) for k in ("kind", "state", "title"))

    def add(self, entry: dict[str, Any]) -> None:
        self.end = entry["time"]
        self.count += 1
        _add_photos(self.photos, entry)
        if self.look:
            _add_look(self.looked, entry)
        else:
            self.entries.append(entry)
            del self.entries[:-MAX_STEP_ENTRIES]

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.first["id"],
            "kind": "look" if self.look else self.first.get("kind"),
            "start": self.first["time"],
            "end": self.end,
            "count": self.count,
        }
        if self.look:
            out["looked"] = _by_count(self.looked)
            out["photos_ids"] = self.photos
        else:
            out["looks"] = self.looks
            out["entries"] = self.entries[::-1]
        return out


class Session:
    def __init__(self, entry: dict[str, Any], when: datetime) -> None:
        self.id: str = entry["id"]
        self.client = entry.get("client")
        self.start = self.end = when
        self.counts = _counts()
        self.steps: list[Step] = []
        self.looked: dict[str, dict[str, Any]] = {}
        self.minutes: dict[int, dict[str, int]] = {}
        self.changed: list[str] = []  # a few photos it changed, then a few it looked at
        self.seen: list[str] = []
        self.photos_searched = False  # see HistoryStore._find_photos
        self.highlights: dict[tuple[Any, ...], dict[str, Any]] = {}

    def add(self, entry: dict[str, Any], when: datetime) -> None:
        self.end = max(self.end, when)
        part = _part(entry)
        self.counts[part] += 1
        minute = max(0, int((when - self.start).total_seconds() // 60))
        self.minutes.setdefault(minute, _counts())[part] += 1
        _add_photos(self.seen if entry.get("kind") == "read" else self.changed, entry)
        self._step(entry)
        if is_look(entry):
            _add_look(self.looked, entry)
        else:
            key = (entry.get("kind"), entry.get("state"), entry.get("title"))
            found = self.highlights.setdefault(
                key,
                {
                    **{k: entry.get(k) for k in ("kind", "state", "title", "command")},
                    "count": 0,
                    "photos": entry.get("photos"),
                },
            )
            found["count"] += 1
            if found["count"] > 1:
                found["photos"] = None  # maybe the same photos: a sum would mislead

    def _step(self, entry: dict[str, Any]) -> None:
        steps = self.steps
        if steps and steps[-1].takes(entry):
            steps[-1].add(entry)
            return
        # Look, change, look, same change…: one step, with the looks counted in it.
        if len(steps) > 1 and steps[-1].look and steps[-2].takes(entry):
            between = steps.pop()
            steps[-1].looks += between.count
            steps[-1].add(entry)
            return
        steps.append(Step(entry))

    def _bars(self) -> list[dict[str, int]]:
        length = max(self.minutes) + 1
        parts = min(BARS, length)
        bars = [_counts() for _ in range(parts)]
        for minute, counts in self.minutes.items():
            bar = bars[minute * parts // length]
            for key, count in counts.items():
                bar[key] += count
        return bars

    def as_dict(self) -> dict[str, Any]:
        ranked = sorted(self.highlights.values(), key=lambda h: -(h["photos"] or h["count"]))
        done = [h for h in ranked if h["state"] == "succeeded"]
        # What failed or was declined always shows, in half of the lines at least.
        other = [h for h in ranked if h["state"] != "succeeded"]
        kept = other[: max(MAX_HIGHLIGHTS // 2, MAX_HIGHLIGHTS - len(done))]
        shown = done[: MAX_HIGHLIGHTS - len(kept)] + kept
        photos = list(dict.fromkeys(self.changed + self.seen))[:SAMPLE_PHOTOS]
        return {
            "id": self.id,
            "client": self.client,
            "start": self.start.isoformat("T", "seconds"),
            "end": self.end.isoformat("T", "seconds"),
            **self.counts,
            "looked": _by_count(self.looked),
            "highlights": shown,
            "highlights_more": len(ranked) - len(shown),
            "photos_ids": photos,
            "bars": self._bars(),
            "steps": [step.as_dict() for step in self.steps[: -MAX_STEPS - 1 : -1]],
            "steps_more": max(0, len(self.steps) - MAX_STEPS),
        }


class Sessions:
    """Every session of the entries kept, oldest first."""

    def __init__(self, entries: list[dict[str, Any]]) -> None:
        self.all: OrderedDict[str, Session] = OrderedDict()
        self._last: dict[Any, Session] = {}
        self._days: dict[str, dict[Any, dict[str, int]]] = {}
        for entry in entries:
            self.add(entry)

    def add(self, entry: dict[str, Any]) -> None:
        try:
            when = datetime.fromisoformat(entry["time"])
        except (KeyError, TypeError, ValueError):
            return
        client = entry.get("client")
        if (
            when.tzinfo is None
            or not all(isinstance(entry.get(k), str) for k in ("id", "kind", "state", "title"))
            or not isinstance(client, str | None)
        ):
            return  # a damaged line
        session = self._last.get(client)
        if session is None or when - session.end > PAUSE:
            session = Session(entry, when)
            self.all[session.id] = session
            self._last[client] = session
        session.add(entry, when)
        # A session belongs to the day it started, also in the strip of days.
        day = self._days.setdefault(session.id[:10], {})
        day.setdefault(client, _counts())[_part(entry)] += 1

    def days(self, client: str | None = None) -> list[dict[str, Any]]:
        """How much happened each day, oldest first (days without anything are left out)."""
        out = []
        for day, clients in sorted(self._days.items()):
            total = _counts()
            for name, counts in clients.items():
                if client is None or name == client:
                    for key, count in counts.items():
                        total[key] += count
            if any(total.values()):
                out.append({"date": day, **total})
        return out

    def newest(
        self,
        *,
        show: str = "changes",
        client: str | None = None,
        day: str | None = None,
        before: str | None = None,
        limit: int = 20,
    ) -> tuple[list[Session], bool]:
        """The newest sessions that match, and whether there are more."""
        found: list[Session] = []
        for session in reversed(self.all.values()):
            if before is not None and session.id >= before:
                continue
            if client and session.client != client:
                continue
            if day and session.id[:10] != day:
                continue
            counts = session.counts
            if show == "failed" and not counts["failed"]:
                continue
            if show == "changes" and not (
                counts["changes"]
                or counts["declined"]
                or any(h["kind"] != "read" for h in session.highlights.values())
            ):
                continue
            if len(found) == limit:
                return found, True
            found.append(session)
        return found, False
