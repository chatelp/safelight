"""Safelight's lists: To check for every visible change, Revert, To edit by hand."""

import pytest

from safelight import changes
from safelight import hub as hub_module
from safelight.changes import ChangeStore, Record, kind_of
from safelight.protocol import APP_CLIENT as APP
from safelight.settings import Settings

from .test_tools import _until, lightroom

pytestmark = pytest.mark.anyio


def test_settings_sort_into_kinds():
    assert kind_of("PerspectiveVertical") == "geometry"
    assert kind_of("CropTop") == "geometry"
    assert kind_of("UprightTransform_3") is None  # a detail of the correction
    assert kind_of("Temperature") == "white_balance"
    assert kind_of("Exposure2012") == "exposure"
    assert kind_of("MaskGroupBasedCorrections") == "masks"
    assert kind_of("RetouchInfo") == "remove"
    assert kind_of("Shadows2012") == "tone"
    assert kind_of("HueAdjustmentRed") == "color"
    assert kind_of("RedEyeInfo") is None
    assert kind_of("ProcessVersion") is None
    assert changes.words({"white_balance", "geometry"}) == ["Geometry", "White Balance"]
    assert changes.kinds_of_words("White Balance, geometry") == ["geometry", "white_balance"]


def test_values_from_before_safelight_and_from_after_the_user():
    store = ChangeStore(None)

    def change(before, after):
        return [{"uuid": "A", "before": before, "after": after}]

    store.add(change({"Exposure2012": 0}, {"Exposure2012": 0.3}), command="x", client="c")
    store.add(change({"Exposure2012": 0.3}, {"Exposure2012": 0.6}), command="x", client="c")
    record = store.get("A")
    assert record.before == {"Exposure2012": 0} and record.after == {"Exposure2012": 0.6}
    assert record.kinds(0.5) == {"exposure"} and record.kinds(0.7) == set()

    # The user moved it in between: Revert goes back to the user's value, not before it.
    store.add(change({"Exposure2012": 1.0}, {"Exposure2012": 1.2}), command="x", client="c")
    assert store.get("A").before == {"Exposure2012": 1.0}

    # A mask added: putting it back means no mask; back where it was, nothing is kept.
    store.add(
        change({}, {"MaskGroupBasedCorrections": [{"What": "Mask"}]}), command="x", client="c"
    )
    values, cannot = store.get("A").revert_values()
    assert values["MaskGroupBasedCorrections"] == {"expect": [{"What": "Mask"}], "put": []}
    assert values["Exposure2012"] == {"expect": 1.2, "put": 1.0}
    assert cannot == []
    store.add(
        change(
            {"Exposure2012": 1.2, "MaskGroupBasedCorrections": [{"What": "Mask"}]},
            {"Exposure2012": 1.0, "MaskGroupBasedCorrections": []},
        ),
        command="x",
        client="c",
    )
    assert store.get("A") is None


def test_the_to_check_list_and_the_old_name_in_settings(tmp_path):
    settings = Settings()
    assert settings.to_check == list(changes.DEFAULT_KINDS)
    settings.update({"to_check": ["tone", "geometry"], "to_check_exposure": 1})
    assert settings.to_check == ["geometry", "tone"] and settings.to_check_exposure == 1.0
    with pytest.raises(ValueError):
        settings.update({"to_check": ["sharpness"]})
    with pytest.raises(ValueError):
        settings.update({"to_check_exposure": 0})
    path = tmp_path / "settings.json"
    path.write_text('{"collections": {"by_hand": "To straighten by hand"}}')
    assert Settings.load(path).collections["by_hand"] == "To edit by hand"
    path.write_text('{"collections": {"by_hand": "Mine"}}')
    assert Settings.load(path).collections["by_hand"] == "Mine"


async def _marked(catalog, uuid, words):
    return await _until(lambda: catalog.photos[uuid]["to_check"] == words)


async def test_visible_changes_go_to_check_and_revert_puts_them_back(safelight_home):
    async with lightroom(safelight_home) as (catalog, client):
        a, b, c = list(catalog.photos)[:3]
        await client.run(
            "develop.apply",
            {"uuids": [a, b], "settings": {"Temperature": 4200, "Exposure": 0.3}},
            client="claude-ai",
        )
        assert await _marked(catalog, a, "White Balance")
        assert catalog.photos[a]["label"] == "purple"
        assert catalog.photos[a]["safelight_label"] == "purple"
        # Small changes stay in History only; together they can be visible.
        await client.run(
            "develop.apply", {"uuids": [a], "settings": {"Exposure2012": 0.6}}, client="cursor"
        )
        assert await _marked(catalog, a, "White Balance, Exposure")
        await client.run(
            "develop.apply", {"uuids": [c], "settings": {"Shadows2012": 40}}, client="cursor"
        )
        await client.run(
            "develop.apply_preset", {"uuids": [c], "preset_uuid": "PRESET-1"}, client="cursor"
        )
        assert await _marked(catalog, c, "Preset")  # Tone is not on the list
        # An edit that puts a kind back as it was takes it off the list.
        await client.run(
            "develop.apply", {"uuids": [b], "settings": {"Temperature": 5500}}, client="cursor"
        )
        assert await _until(lambda: catalog.photos[b]["to_check"] is None)
        assert catalog.photos[b]["label"] is None

        detail = await client._call_hub("GET", f"/v1/changes/{a}", None, 5, None)
        assert detail["kinds"] == ["White Balance", "Exposure"] and detail["can_revert"]
        assert {v["label"] for v in detail["values"]} == {"Temp", "Exposure"}
        assert detail["clients"] == ["claude-ai", "cursor"]

        # Revert, from the app: the user's own Exposure since is kept.
        catalog.photos[a]["settings"]["Exposure2012"] = 0.9
        listed = await client.run("safelight.photos", {"state": "to_check"}, client=APP)
        assert {p["uuid"] for p in listed["result"]["photos"]} == {a, c}
        reverted = await client.run("safelight.revert", {"uuids": [a]}, client=APP)
        assert reverted["state"] == "succeeded", reverted
        assert reverted["result"]["reverted"] == [a]
        assert reverted["result"]["kept"] == {a: ["Exposure2012"]}
        photo = catalog.photos[a]
        assert photo["settings"]["Temperature"] == 5500 and photo["settings"]["Exposure2012"] == 0.9
        assert photo["to_check"] is None and photo["to_edit"] == "White Balance, Exposure"
        assert photo["label"] == "yellow"
        assert (await client._call_hub("GET", f"/v1/changes/{a}", None, 5, None))["values"] == []
        page = await client._call_hub("GET", "/v1/history", None, 5, None)
        assert (
            page["entries"][0]["title"] == "Reverted Safelight's changes"
            and page["entries"][0]["client"] == APP
        )

        # The app's Revert is not an AI client's change: the photo stays out of To check.
        await _until(lambda: False, 0.3)
        assert photo["to_check"] is None

        done = await client.run("safelight.state", {"uuids": [a], "action": "done"}, client=APP)
        assert done["state"] == "succeeded", done
        assert photo["to_edit"] is None and photo["label"] is None

        # Without values from before, a photo stays in To check.
        d = list(catalog.photos)[3]
        failed = await client.run("safelight.revert", {"uuids": [c, d]}, client=APP)
        assert failed["result"]["reverted"] == [c]
        assert "no values" in failed["result"]["failures"][0]["error"]


async def test_safelight_s_colors_are_commands_in_lightroom(safelight_home, monkeypatch):
    monkeypatch.setattr(hub_module, "UPKEEP_EVERY_S", 0.1)
    async with lightroom(safelight_home) as (catalog, client):
        a, b, c, d = list(catalog.photos)[:4]
        await client.run(
            "develop.apply",
            {"uuids": [a, b, c], "settings": {"Temperature": 4000}},
            client="claude-ai",
        )
        for uuid in (a, b, c):
            assert await _marked(catalog, uuid, "White Balance")
        catalog.photos[a]["label"] = None  # purple off: validated
        catalog.photos[b]["label"] = "yellow"  # yellow: to edit by hand
        catalog.photos[c]["label"] = "green"  # another color: the user's, state kept
        assert await _until(lambda: catalog.photos[a]["validated"] is True)
        assert await _until(lambda: catalog.photos[b]["to_edit"] == "White Balance")
        assert catalog.photos[b]["to_check"] is None
        assert catalog.photos[b]["settings"]["Temperature"] == 4000  # Safelight's settings stay
        assert await _until(lambda: catalog.photos[c]["safelight_label"] == "user")
        assert catalog.photos[c]["to_check"] == "White Balance"
        catalog.photos[b]["label"] = None  # yellow off: done
        assert await _until(lambda: catalog.photos[b]["to_edit"] is None)
        # A Safelight color on a photo Safelight did nothing to does nothing.
        catalog.photos[d]["label"] = "purple"
        await _until(lambda: False, 0.4)
        assert catalog.photos[d]["validated"] is False and catalog.photos[d]["label"] == "purple"

        titles = [
            e["title"]
            for e in (await client._call_hub("GET", "/v1/history", None, 5, None))["entries"]
        ]
        assert "Validated in Lightroom: purple removed" in titles
        assert "Moved to To edit by hand in Lightroom: yellow set" in titles
        assert "Marked as done in Lightroom: yellow removed" in titles


async def test_photos_straightened_before_the_lists_join_them(safelight_home, monkeypatch):
    monkeypatch.setattr(hub_module, "UPKEEP_EVERY_S", 0.1)
    async with lightroom(safelight_home) as (catalog, _):
        a, b = list(catalog.photos)[:2]
        catalog.photos[a].update(geometry_by="safelight", label="purple")
        catalog.photos[b].update(geometry_by="by_hand", label=None)  # the user took it off
        assert await _until(lambda: catalog.lists_migrated)
        assert catalog.photos[a]["to_check"] == "Geometry"
        assert catalog.photos[a]["label"] == "purple"
        assert catalog.photos[b]["to_edit"] == "Geometry"
        assert catalog.photos[b]["label"] is None  # only the list field is written


def test_a_record_survives_a_new_hub(tmp_path):
    store = ChangeStore(tmp_path)
    store.add(
        [{"uuid": "A", "before": {"Tint": 0}, "after": {"Tint": 9}}],
        command="develop.apply",
        client="claude-ai",
    )
    again = ChangeStore(tmp_path).get("A")
    assert isinstance(again, Record) and again.after == {"Tint": 9}
    ChangeStore(tmp_path).forget(["A"])
    assert ChangeStore(tmp_path).get("A") is None
