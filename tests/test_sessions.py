"""History as work sessions: one card per sitting of an AI client."""

from datetime import datetime, timedelta, timezone

from safelight.history import HistoryStore, job_entry
from safelight.sessions import Sessions

START = datetime(2026, 12, 25, 14, 0, tzinfo=timezone(timedelta(hours=1)))


def _entries(*items):
    """(minute, client, kind, title[, more]) as History entries."""
    out = []
    for index, (minute, client, kind, title, *more) in enumerate(items):
        when = START + timedelta(minutes=minute)
        out.append(
            {
                "id": f"{when.date()}-{index:013x}",
                "time": when.isoformat("T", "seconds"),
                "client": client,
                "kind": kind,
                "state": "succeeded",
                "title": title,
                **(more[0] if more else {}),
            }
        )
    return out


def _only(entries):
    sessions, more = Sessions(entries).newest(show="all")
    assert len(sessions) == 1 and not more
    return sessions[0].as_dict()


def test_looks_in_a_row_are_one_step():
    session = _only(
        _entries(
            (0, "claude-ai", "read", "Searched the catalog"),
            *[(1, "claude-ai", "read", "Looked at a preview") for _ in range(30)],
            (2, "claude-ai", "change", "Set Exposure", {"photos": 12}),
        )
    )
    assert [s["kind"] for s in session["steps"]] == ["change", "look"]  # newest first
    assert [(i["title"], i["count"]) for i in session["steps"][1]["looked"]] == [
        ("Looked at a preview", 30),
        ("Searched the catalog", 1),
    ]
    assert session["looks"] == 31 and session["changes"] == 1
    assert session["highlights"][0]["title"] == "Set Exposure"
    assert session["highlights"][0]["photos"] == 12


def test_the_same_change_again_and_again_is_one_step():
    items = []
    for minute in range(5):
        items.append((minute, "claude-ai", "read", "Looked at a preview"))
        items.append((minute, "claude-ai", "change", "Exported photos", {"photos": 1}))
    session = _only(_entries(*items))
    change, look = session["steps"]
    assert change["count"] == 5 and change["looks"] == 4 and len(change["entries"]) == 5
    assert look["count"] == 1
    assert session["highlights"] == [
        {
            "kind": "change",
            "state": "succeeded",
            "title": "Exported photos",
            "command": None,
            "count": 5,
            "photos": None,  # maybe the same photo five times
        }
    ]


def test_a_pause_or_another_client_starts_a_session():
    entries = _entries(
        (0, "claude-ai", "change", "A"),
        (5, "cursor", "change", "B"),
        (15, "claude-ai", "change", "C"),
        (60, "claude-ai", "change", "D"),
    )
    sessions, _ = Sessions(entries).newest()
    assert [(s.client, s.counts["changes"]) for s in sessions] == [
        ("claude-ai", 1),
        ("cursor", 1),
        ("claude-ai", 2),
    ]


def test_filters_days_and_pages():
    entries = _entries(
        (0, "claude-ai", "read", "Looked at a preview"),
        (60, "claude-ai", "change", "A"),
        (120, "cursor", "change", "B", {"state": "failed"}),
        (180, "cursor", "read", "Searched the catalog", {"state": "failed"}),
        (24 * 60, "claude-ai", "declined", "Reset", {"state": "declined"}),
    )
    sessions = Sessions(entries)

    def titles(**options):
        return [s.steps[0].first["title"] for s in sessions.newest(**options)[0]]

    assert titles() == ["Reset", "B", "A"]
    assert titles(show="failed") == ["Searched the catalog", "B"]
    assert titles(client="cursor", show="all") == ["Searched the catalog", "B"]
    assert titles(day="2026-12-25") == ["B", "A"]
    first, more = sessions.newest(limit=2)
    assert more and [s.id for s in sessions.newest(before=first[-1].id)[0]] == [entries[1]["id"]]
    assert sessions.days() == [
        {"date": "2026-12-25", "looks": 1, "changes": 1, "failed": 2, "declined": 0},
        {"date": "2026-12-26", "looks": 0, "changes": 0, "failed": 0, "declined": 1},
    ]
    assert sessions.days("cursor") == [
        {"date": "2026-12-25", "looks": 0, "changes": 0, "failed": 2, "declined": 0}
    ]


def test_the_activity_strip_covers_the_session():
    items = [(m, "claude-ai", "read", "Looked at a preview") for m in range(0, 200, 10)]
    session = _only(_entries(*items, (199, "claude-ai", "change", "A")))
    assert len(session["bars"]) == 40
    assert sum(bar["looks"] for bar in session["bars"]) == 20
    assert session["bars"][-1]["changes"] == 1
    assert len(_only(_entries((0, "x", "change", "A")))["bars"]) == 1


def test_the_store_keeps_sessions_up_to_date(tmp_path):
    store = HistoryStore(tmp_path)
    assert store.sessions()["sessions"] == []
    entry, values = job_entry(
        "develop.apply",
        {"uuids": ["A", "B"], "settings": {"Exposure2012": 0.3}},
        mutating=True,
        client="claude-ai",
        state="succeeded",
    )
    store.add(entry, values)
    looked, _ = job_entry(
        "photos.preview", {"uuids": ["C"]}, mutating=False, client="claude-ai", state="succeeded"
    )
    store.add(looked)
    page = store.sessions()
    assert page["sessions"][0]["photos_ids"] == ["A", "B", "C"]
    assert page["clients"] == ["claude-ai"] and page["next"] is None
    assert HistoryStore(tmp_path).sessions() == page


def test_photos_of_changes_recorded_before_the_sample(tmp_path):
    store = HistoryStore(tmp_path)
    store.add(
        {"kind": "change", "state": "succeeded", "client": "claude-ai", "title": "Set Exposure"},
        {"params": {}, "photos": ["A", "B"], "changes": []},
    )
    assert store.sessions()["sessions"][0]["photos_ids"] == ["A", "B"]


def test_odd_entries_are_left_out():
    sessions = Sessions([{"id": "x"}, {"id": "y", "time": "soon"}, {"id": "z", "time": None}])
    assert not sessions.all
