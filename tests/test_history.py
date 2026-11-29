"""Safelight's History: kept on disk 90 days, with the values before and after a change."""

import asyncio
import json
from datetime import date, timedelta

import pytest

from safelight import history
from safelight.history import HistoryStore, describe, group_changes, value_text
from safelight.protocol import APP_CLIENT as APP

from .test_tools import lightroom

pytestmark = pytest.mark.anyio


def _change(title="Set Exposure", **extra):
    return {"kind": "change", "state": "succeeded", "client": "claude-ai", "title": title, **extra}


def test_entries_and_values_are_kept_on_disk_and_read_back(tmp_path):
    store = HistoryStore(tmp_path)
    values = {"params": {"settings": {"Exposure": 0.3}}, "photos": ["A"], "changes": []}
    first = store.add(_change(), values)
    store.add({**_change("Read Develop settings"), "kind": "read"})
    assert first["has_values"] is True

    again = HistoryStore(tmp_path)
    page = again.page()
    assert [e["title"] for e in page["entries"]] == ["Set Exposure"]  # reads hidden
    assert [e["title"] for e in again.page(show="all")["entries"]] == [
        "Read Develop settings",
        "Set Exposure",
    ]
    entry = again.entry(first["id"])
    assert entry["params"] == {"settings": {"Exposure": 0.3}}
    assert entry["photos_ids"] == ["A"]
    assert again.entry("2026-01-01-nothing") is None


def test_filters_pages_and_clients(tmp_path):
    store = HistoryStore(tmp_path)
    for index in range(5):
        store.add(_change(f"Change {index}", client="claude-ai" if index % 2 else "cursor"))
    store.add(_change("Export", state="failed", client="cursor"))
    assert store.page(show="failed")["entries"][0]["title"] == "Export"
    assert [e["title"] for e in store.page(client="claude-ai")["entries"]] == [
        "Change 3",
        "Change 1",
    ]
    first = store.page(limit=4)
    assert len(first["entries"]) == 4 and first["next"] == first["entries"][-1]["id"]
    rest = store.page(limit=4, before=first["next"])
    assert [e["title"] for e in rest["entries"]] == ["Change 1", "Change 0"]
    assert rest["next"] is None
    assert first["clients"] == ["claude-ai", "cursor"]


def test_days_older_than_90_are_deleted(tmp_path):
    old = (date.today() - timedelta(days=91)).isoformat()
    recent = (date.today() - timedelta(days=89)).isoformat()
    for day in (old, recent):
        entry = {"id": f"{day}-abc", "time": day, "title": day, "kind": "change"}
        (tmp_path / f"{day}.jsonl").write_text(json.dumps(entry) + "\n")
        (tmp_path / f"{day}.values.jsonl").write_text(json.dumps({"id": entry["id"]}) + "\n")
    store = HistoryStore(tmp_path)
    assert [e["title"] for e in store.page()["entries"]] == [recent]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        f"{recent}.jsonl",
        f"{recent}.values.jsonl",
    ]


def test_titles_in_plain_words():
    assert describe("develop.apply", {"settings": {"Exposure": 0.3, "Highlights": -20}}) == (
        "Set Exposure and Highlights"
    )
    assert describe("develop.apply", {"settings": {"Exposure": 0.3}, "relative": True}) == (
        "Changed Exposure"
    )
    assert describe("develop.apply", {"settings": {}, "history_name": "Safelight: Put back"}) == (
        "Put back"
    )
    assert describe("metadata.set", {"fields": {"validated": True}}) == "Validated"
    assert describe("metadata.set", {"fields": {"label": "red"}}) == "Set the color label to red"
    assert describe("keywords.add", {"keywords": ["Biennale 2026"]}) == (
        "Added the keyword “Biennale 2026”"
    )
    assert describe("snapshots.create", {"name": "Before"}) == "Made the snapshot “Before”"
    assert describe("photos.search", {}) == "Searched the catalog"


def test_values_as_lightroom_shows_them_grouped_by_change():
    assert value_text("Exposure2012", 0.3) == "+0.30"
    assert value_text("Exposure2012", 0) == "0.00"
    assert value_text("Highlights2012", -20) == history.MINUS + "20"
    assert value_text("Temperature", 5500) == "5500"
    assert value_text("CropTop", 0.0125) == "0.013"
    assert value_text("ConvertToGrayscale", True) == "Yes"
    assert value_text("MaskGroupBasedCorrections", [{"What": "Mask"}]) == "changed"
    assert value_text("Exposure2012", None) == "—"

    same = {"before": {"Exposure2012": 0}, "after": {"Exposure2012": 0.3}}
    groups = group_changes(
        [
            {"uuid": "A", **same},
            {"uuid": "B", **same},
            {"uuid": "C", "before": {"Exposure2012": 0.15}, "after": {"Exposure2012": 0.45}},
        ]
    )
    assert [(g["count"], g["photos"]) for g in groups] == [(2, ["A", "B"]), (1, ["C"])]
    assert groups[0]["values"] == [
        {"key": "Exposure2012", "label": "Exposure", "before": "0.00", "after": "+0.30"}
    ]


async def test_changes_are_kept_with_their_values_and_not_passed_on(safelight_home):
    async with lightroom(safelight_home, threshold=3) as (catalog, client):
        ids = list(catalog.photos)[:2]
        changed = await client.run(
            "develop.apply",
            {"uuids": ids, "settings": {"Exposure": 0.3}},
            client="claude-ai",
        )
        assert changed["state"] == "succeeded"
        assert "changes" not in changed["result"]  # for History only

        page = await client._call_hub("GET", "/v1/history", None, 5, None)
        entry = page["entries"][0]
        assert entry["title"] == "Set Exposure"
        assert entry["client"] == "claude-ai" and entry["photos"] == 2
        assert entry["outcome"] == {"requested": 2, "updated": 2}
        detail = await client._call_hub("GET", f"/v1/history/{entry['id']}", None, 5, None)
        assert detail["groups"] == [
            {
                "count": 2,
                "photos": ids,
                "values": [
                    {"key": "Exposure2012", "label": "Exposure", "before": "0.00", "after": "+0.30"}
                ],
            }
        ]
        assert detail["file_names"] == {i: catalog.photos[i]["file_name"] for i in ids}

        # The window's reads stay out; its validations are in, with the values.
        await client.run("safelight.photos", {"state": "to_check"}, client=APP)
        await client.run(
            "metadata.set", {"uuids": ids[:1], "fields": {"validated": True}}, client=APP
        )
        page = await client._call_hub("GET", "/v1/history?show=all", None, 5, None)
        assert [e["title"] for e in page["entries"]] == ["Validated", "Set Exposure"]
        validated = await client._call_hub(
            "GET", f"/v1/history/{page['entries'][0]['id']}", None, 5, None
        )
        assert validated["groups"][0]["values"] == [
            {"key": "validated", "label": "Validated", "before": "No", "after": "Yes"}
        ]

        # Above the limit: the approval is kept, and so is a change the user declined.
        everything = list(catalog.photos)[2:]
        asked = await client.run(
            "develop.apply", {"uuids": everything, "settings": {"Contrast": 10}}, client="cursor"
        )
        assert asked["state"] == "confirmation_required"
        token = asked["confirmation"]["token"]
        await client.run(
            "develop.apply",
            {"uuids": everything, "settings": {"Contrast": 10}},
            client="cursor",
            confirm=token,
        )
        declined = await client.run("develop.reset", {"uuids": everything}, client="cursor")
        await client.decide(declined["confirmation"]["approval_id"], "declined")

        for _ in range(100):
            hub_history = (
                await client._call_hub("GET", "/v1/history?client=cursor", None, 5, None)
            )["entries"]
            if len(hub_history) == 2:
                break
            await asyncio.sleep(0.05)
        assert hub_history[0]["kind"] == history.DECLINED
        assert hub_history[0]["title"] == "Reset Develop settings"
        assert hub_history[1]["approval"]["by"] == "client"
        assert hub_history[1]["approval"]["affected"] == len(everything)
