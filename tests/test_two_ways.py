"""Safelight's colors and collections follow Lightroom both ways (Settings ↔ Lightroom)."""

import pytest

from safelight import hub as hub_module

from .test_tools import _until, lightroom

pytestmark = pytest.mark.anyio


async def test_a_new_color_in_settings_recolors_safelight_s_photos(safelight_home, monkeypatch):
    monkeypatch.setattr(hub_module, "UPKEEP_EVERY_S", 0.1)
    async with lightroom(safelight_home) as (catalog, client):
        a, b, c = list(catalog.photos)[:3]
        await client.run(
            "develop.apply", {"uuids": [a, b], "settings": {"Temperature": 4000}}, client="cursor"
        )
        assert await _until(lambda: catalog.photos[a]["label"] == "purple")
        assert await _until(lambda: catalog.photos[b]["label"] == "purple")
        catalog.photos[b]["label"] = "green"  # the user's own color
        catalog.photos[c]["label"] = "purple"  # a purple of the user's, on a photo in no list
        await client.settings({"change_label": "red"})
        assert await _until(lambda: catalog.photos[a]["label"] == "red")
        assert catalog.photos[a]["safelight_label"] == "red"
        assert catalog.photos[b]["label"] == "green" and catalog.photos[c]["label"] == "purple"
        page = await client._call_hub("GET", "/v1/history?show=all", None, 5, None)
        assert "Recolored the photos in Safelight's lists" in [e["title"] for e in page["entries"]]


async def test_collections_renamed_or_deleted_in_lightroom_change_the_settings(
    safelight_home, monkeypatch
):
    monkeypatch.setattr(hub_module, "UPKEEP_EVERY_S", 0.1)
    async with lightroom(safelight_home) as (catalog, client):
        assert await _until(lambda: catalog.lightroom_collections.get("to_check") == "To check")
        catalog.lightroom_collections["to_check"] = "Mes photos à voir"  # renamed in Lightroom
        catalog.lightroom_collections["validated"] = None  # deleted in Lightroom

        async def names():
            return (await client.settings())["collections"]

        for _ in range(100):
            current = await names()
            if current["to_check"] == "Mes photos à voir" and current["validated"] == "":
                break
            await _until(lambda: False, 0.05)
        assert current == {
            "set": "Safelight",
            "to_check": "Mes photos à voir",
            "by_hand": "To edit by hand",
            "validated": "",
        }
        await _until(lambda: False, 0.4)
        assert catalog.lightroom_collections.get("validated") is None  # not made again
        # A name typed in Settings wins over Lightroom's for that name.
        catalog.lightroom_collections["to_check"] = "Renamed again in Lightroom"
        await client.settings({"collections": {"by_hand": "À reprendre"}})
        assert await _until(lambda: catalog.lightroom_collections.get("by_hand") == "À reprendre")
        assert await _until(
            lambda: catalog.lightroom_collections.get("to_check") == "Renamed again in Lightroom"
        )
        assert (await names())["to_check"] in ("Renamed again in Lightroom",)
        # A name typed in Settings later makes it again.
        await client.settings({"collections": {"validated": "Validated"}})
        assert await _until(lambda: catalog.lightroom_collections.get("validated") == "Validated")


async def test_a_hub_started_later_still_follows_what_changed_in_lightroom(tmp_path):
    first = hub_module.Hub(collections_path=tmp_path / "collections.json")
    first._set_pushed(dict(first.settings.collections))
    later = hub_module.Hub(collections_path=tmp_path / "collections.json")
    state = {
        "validated": {"deleted": True},
        "to_check": {"name": "Mine"},
        "set": {"name": "Safelight"},
    }

    async def internal(command, params):
        return {"state": "succeeded", "result": {"collections": state}}

    later._internal = internal
    await later._follow_collections()
    assert later.settings.collections["validated"] == ""
    assert later.settings.collections["to_check"] == "Mine"
