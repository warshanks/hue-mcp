"""Tests for controlling lights and groups, and for how the servers expose that.

FakeBridge enforces the v1 rules the real bridge does: ct is in mireds (153-500), and
a light that is off rejects changes unless the same request turns it on.
"""
import logging
import os
import re
import sys

import pytest

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import hue_lib

KELVIN_PRESETS = {"warm": 2500, "cool": 4500, "daylight": 6500, "concentration": 4600,
                  "relax": 2700, "reading": 3200, "energize": 6000}


class FakeBridge:
    ip = "192.168.1.50"
    username = "app-key"

    def __init__(self, on=(True, True)):
        self.lights = {
            str(i): {"name": f"Lamp {i}", "type": "Extended color light",
                     "state": {"on": is_on, "bri": 100, "xy": [0.5, 0.4], "ct": 300}}
            for i, is_on in enumerate(on, start=1)
        }
        self.writes = []
        self.offline = False

    def _apply(self, light, data):
        if not 153 <= data.get("ct", 153) <= 500:
            return {"error": {"type": 7, "description": "invalid value for parameter, ct"}}
        if not data.get("on", light["state"]["on"]) and set(data) != {"on"}:
            return {"error": {"type": 201, "description": "device is set to off"}}
        light["state"].update(data)
        return {"success": data}

    def _write(self, parameter, value):
        if self.offline:
            raise OSError("No route to host")
        data = parameter if isinstance(parameter, dict) else {parameter: value}
        self.writes.append(data)
        return data

    def get_light(self, light_id=None, parameter=None):
        return {k: {**v, "state": dict(v["state"])} for k, v in self.lights.items()}

    def set_light(self, light_id, parameter, value=None):
        data = self._write(parameter, value)
        return [[self._apply(self.lights[str(light_id)], data)]]

    def get_group(self, group_id=None):
        on = [light["state"]["on"] for light in self.lights.values()]
        state = {"any_on": any(on), "all_on": all(on)}
        action = {k: v for k, v in self.lights["1"]["state"].items() if k in ("on", "bri")}
        room = {"name": "Room", "type": "Room", "lights": list(self.lights), "state": state,
                "action": action}
        if group_id is None:
            return {"5": room}  # Like the real bridge, group 0 is not listed...
        return {**room, "name": "Group 0"} if group_id == 0 else room  # ...but is readable

    def set_group(self, group_id, parameter, value=None):
        data = self._write(parameter, value)
        if data.get("on"):
            return [[self._apply(light, data) for light in self.lights.values()]]
        lit = [light for light in self.lights.values() if light["state"]["on"]]
        return [[self._apply(light, data) for light in lit]]

    def get_scene(self):
        return {"abc": {"name": "Relax", "type": "GroupScene", "group": "5",
                        "lights": ["1"], "owner": "some-app-id"}}


@pytest.fixture(autouse=True)
def no_v2(monkeypatch):
    monkeypatch.setattr(hue_lib, "clip_v2_request", lambda *a, **k: [])


def states(bridge):
    return [light["state"] for light in bridge.lights.values()]


# --- Presets ---

@pytest.mark.parametrize("preset, kelvin", KELVIN_PRESETS.items())
def test_presets_send_color_temperature_in_mireds(preset, kelvin):
    bridge = FakeBridge()
    assert "Error" not in hue_lib.set_color_preset_impl(1, preset, bridge, bridge.get_light())
    assert states(bridge)[0]["ct"] == pytest.approx(1_000_000 / kelvin, abs=1)
    assert "Error" not in hue_lib.set_group_color_preset_impl(5, preset, bridge)
    assert states(bridge)[1]["ct"] == pytest.approx(1_000_000 / kelvin, abs=1)


def test_unknown_preset_names_the_valid_ones():
    bridge = FakeBridge()
    for result in (hue_lib.set_color_preset_impl(1, "cozy", bridge, bridge.get_light()),
                   hue_lib.set_group_color_preset_impl(5, "cozy", bridge)):
        assert result.startswith("Error")
        assert "relax" in result and "purple" in result


# --- Honest results ---

LIGHT_WRITES = {
    "on": lambda b, i: hue_lib.turn_on_light_impl(1, b, i),
    "off": lambda b, i: hue_lib.turn_off_light_impl(1, b, i),
    "brightness": lambda b, i: hue_lib.set_brightness_impl(1, 50, b, i),
    "rgb": lambda b, i: hue_lib.set_color_rgb_impl(1, 255, 0, 0, b, i),
    "temperature": lambda b, i: hue_lib.set_color_temperature_impl(1, 3000, b, i),
    "preset": lambda b, i: hue_lib.set_color_preset_impl(1, "red", b, i),
    "alert": lambda b, i: hue_lib.alert_light_impl(1, b, i),
}
GROUP_WRITES = {
    "group on": lambda b, i: hue_lib.turn_on_group_impl(5, b),
    "group off": lambda b, i: hue_lib.turn_off_group_impl(5, b),
    "group brightness": lambda b, i: hue_lib.set_group_brightness_impl(5, 50, b),
    "group rgb": lambda b, i: hue_lib.set_group_color_rgb_impl(5, 255, 0, 0, b),
    "group temperature": lambda b, i: hue_lib.set_group_color_temperature_impl(5, 3000, b),
    "group preset": lambda b, i: hue_lib.set_group_color_preset_impl(5, "red", b),
    "scene": lambda b, i: hue_lib.set_scene_impl(5, "abc", b),
    "quick scene": lambda b, i: hue_lib.quick_scene_impl("x", b, i, brightness=50, group_id=5),
}


@pytest.mark.parametrize("write", [*LIGHT_WRITES.values(), *GROUP_WRITES.values()],
                         ids=[*LIGHT_WRITES, *GROUP_WRITES])
def test_rejected_write_is_reported_as_an_error(write, monkeypatch):
    bridge = FakeBridge()
    info = bridge.get_light()
    monkeypatch.setattr(bridge, "_apply", lambda *a: {"error": {"description": "bridge said no"}})
    result = write(bridge, info)
    assert result.startswith("Error") and "bridge said no" in result


@pytest.mark.parametrize("write", [*LIGHT_WRITES.values(), *GROUP_WRITES.values()],
                         ids=[*LIGHT_WRITES, *GROUP_WRITES])
def test_unreachable_bridge_is_reported_as_an_error(write):
    bridge = FakeBridge()
    info = bridge.get_light()
    bridge.offline = True
    result = write(bridge, info)
    assert result.startswith("Error") and "No route to host" in result


# --- Turning lights on when needed ---

@pytest.mark.parametrize("name", ["brightness", "rgb", "temperature", "preset"])
def test_light_change_works_if_switched_off_since_last_read(name):
    bridge = FakeBridge(on=(True, True))
    info = bridge.get_light()
    bridge.lights["1"]["state"]["on"] = False
    assert "Error" not in LIGHT_WRITES[name](bridge, info)
    assert states(bridge)[0]["on"] is True


GROUP_CHANGES = ["group brightness", "group rgb", "group temperature", "group preset"]


@pytest.mark.parametrize("name", GROUP_CHANGES)
def test_group_change_leaves_off_members_off(name):
    bridge = FakeBridge(on=(True, False))
    assert "Error" not in GROUP_WRITES[name](bridge, bridge.get_light())
    assert [s["on"] for s in states(bridge)] == [True, False]


@pytest.mark.parametrize("name", GROUP_CHANGES)
def test_group_change_turns_on_a_fully_off_group(name):
    bridge = FakeBridge(on=(False, False))
    assert "Error" not in GROUP_WRITES[name](bridge, bridge.get_light())
    assert [s["on"] for s in states(bridge)] == [True, True]


# --- Brightness is a percentage; the bridge's own scale is 1-254 ---

BRIGHTNESS_WRITES = {
    "light": lambda b, pct: hue_lib.set_brightness_impl(1, pct, b, b.get_light()),
    "group": lambda b, pct: hue_lib.set_group_brightness_impl(5, pct, b),
    "quick scene": lambda b, pct: hue_lib.quick_scene_impl("x", b, {}, brightness=pct, group_id=5),
}
brightness_writes = pytest.mark.parametrize("write", BRIGHTNESS_WRITES.values(), ids=BRIGHTNESS_WRITES)


@brightness_writes
@pytest.mark.parametrize("percent, bri", [(1, 3), (50, 127), (100, 254)])
def test_brightness_is_set_as_a_percentage(write, percent, bri):
    bridge = FakeBridge()
    assert f"{percent}%" in write(bridge, percent)
    assert states(bridge)[0]["bri"] == bri


@brightness_writes
@pytest.mark.parametrize("percent", [-1, 101, 254])
def test_brightness_outside_the_percentage_range_is_rejected(write, percent):
    bridge = FakeBridge()
    result = write(bridge, percent)
    assert result.startswith("Error") and "1-100%" in result
    assert bridge.writes == []


@brightness_writes
def test_zero_brightness_is_rejected_because_it_would_leave_the_light_on(write):
    bridge = FakeBridge()
    result = write(bridge, 0)
    assert result.startswith("Error") and "off" in result
    assert bridge.writes == []


def brightness_reads(bridge):
    info = bridge.get_light()
    return [hue_lib.get_all_lights_impl(info)["1"]["brightness"],
            hue_lib.get_light_impl(1, info)["state"]["brightness"],
            hue_lib.get_group_impl(5, bridge)["action"]["brightness"]]


def test_every_percentage_reads_back_as_it_was_set():
    bridge = FakeBridge()
    for percent in range(1, 101):
        hue_lib.set_brightness_impl(1, percent, bridge, bridge.get_light())
        assert brightness_reads(bridge) == [percent] * 3


def test_dimmest_level_reads_as_one_percent_not_zero():
    bridge = FakeBridge()
    bridge.lights["1"]["state"]["bri"] = 1
    assert brightness_reads(bridge) == [1, 1, 1]


def test_raw_bridge_brightness_is_never_shown():
    bridge = FakeBridge()
    for result in (hue_lib.get_light_impl(1, bridge.get_light()), hue_lib.get_group_impl(5, bridge)):
        assert "'bri'" not in str(result)


def test_reading_a_light_leaves_the_cache_alone():
    info = FakeBridge().get_light()
    assert hue_lib.get_light_impl(1, info) == hue_lib.get_light_impl(1, info)
    assert info == FakeBridge().get_light()


def test_lights_and_groups_without_brightness_are_readable():
    bridge = FakeBridge()
    del bridge.lights["1"]["state"]["bri"]  # Such as a smart plug
    info = bridge.get_light()
    assert hue_lib.get_all_lights_impl(info)["1"]["brightness"] is None
    assert "brightness" not in hue_lib.get_light_impl(1, info)["state"]
    assert "brightness" not in hue_lib.get_group_impl(5, bridge)["action"]


# --- Groups and scenes ---

def test_quick_scene_defaults_to_all_lights():
    bridge = FakeBridge()
    result = hue_lib.quick_scene_impl("Dim", bridge, bridge.get_light(), brightness=10)
    assert "Error" not in result
    assert [s["bri"] for s in states(bridge)] == [25, 25]


def test_group_zero_can_be_read_and_unknown_groups_cannot():
    bridge = FakeBridge()
    assert hue_lib.get_group_impl(0, bridge)["name"] == "Group 0"
    assert hue_lib.get_group_impl(99, bridge).startswith("Error")


@pytest.mark.parametrize("kwargs", [
    {"brightness": 101}, {"rgb": [1, 2]}, {"rgb": [0, 0, 999]}, {"temp": 9}, {"temp": 0},
    {"rgb": [255, 0, 0], "temp": 3000},
])
def test_invalid_quick_scene_changes_nothing(kwargs):
    bridge = FakeBridge(on=(False, False))
    result = hue_lib.quick_scene_impl("x", bridge, bridge.get_light(), group_id=5, **kwargs)
    assert result.startswith("Error")
    assert bridge.writes == []


def test_black_is_rejected_because_it_has_no_color():
    bridge = FakeBridge()
    for result in (hue_lib.set_color_rgb_impl(1, 0, 0, 0, bridge, bridge.get_light()),
                   hue_lib.set_group_color_rgb_impl(5, 0, 0, 0, bridge),
                   hue_lib.quick_scene_impl("x", bridge, {}, rgb=[0, 0, 0], group_id=5)):
        assert result.startswith("Error")
    assert bridge.writes == []


def test_scenes_omit_the_owning_app_id():
    assert "some-app-id" not in str(hue_lib.get_all_scenes_impl(FakeBridge()))


# --- What the servers expose ---

@pytest.fixture
def bridge(monkeypatch):
    """A bridge that both servers will connect to."""
    fake = FakeBridge()

    async def connect():
        return hue_lib.HueContext(bridge=fake, light_info=hue_lib.fetch_light_info(fake))
    monkeypatch.setattr(hue_lib, "connect_to_bridge", connect)
    return fake


def switch_off_elsewhere(bridge):
    bridge.lights["1"]["state"]["on"] = False


async def test_mcp_reads_are_live(bridge):
    from mcp.shared.memory import create_connected_server_and_client_session

    import hue_server
    async with create_connected_server_and_client_session(hue_server.mcp._mcp_server) as client:
        switch_off_elsewhere(bridge)
        for tool, args in [("get_all_lights", {}), ("get_light", {"light_id": 1}),
                           ("find_light_by_name", {"name": "Lamp 1"})]:
            text = (await client.call_tool(tool, args)).content[0].text
            assert '"on": false' in text, tool


def test_openapi_reads_are_live(bridge):
    from starlette.testclient import TestClient

    import hue_api
    with TestClient(hue_api.app) as client:
        switch_off_elsewhere(bridge)
        assert client.get("/lights").json()["1"]["on"] is False
        assert client.get("/lights/1").json()["state"]["on"] is False
        assert client.get("/lights/search/Lamp 1").json()["1"]["on"] is False


async def test_preset_tools_tell_the_model_every_preset_name():
    import hue_api
    import hue_server
    descriptions = {t.name: t.description for t in await hue_server.mcp.list_tools()}
    paths = hue_api.app.openapi()["paths"]
    for text in (descriptions["set_color_preset"], descriptions["set_group_color_preset"],
                 paths["/lights/{light_id}/preset"]["post"]["description"],
                 paths["/groups/{group_id}/preset"]["post"]["description"]):
        assert set(hue_lib.COLOR_PRESETS) <= set(re.findall(r"\w+", text))


async def test_brightness_tools_say_it_is_a_percentage():
    import hue_api
    import hue_server
    descriptions = {t.name: t.description for t in await hue_server.mcp.list_tools()}
    paths = hue_api.app.openapi()["paths"]
    for text in (*(descriptions[t] for t in ("get_all_lights", "get_light", "get_group")),
                 *(paths[p]["get"].get("description", "")
                   for p in ("/lights", "/lights/{light_id}", "/groups/{group_id}"))):
        assert "percent" in text
    for text in (*(descriptions[t] for t in ("set_brightness", "set_group_brightness", "quick_scene")),
                 *(paths[p]["post"].get("description", "")
                   for p in ("/lights/{light_id}/brightness", "/groups/{group_id}/brightness",
                             "/groups/{group_id}/quick_scene"))):
        assert "1-100%" in text


async def test_prompts_only_reference_things_that_exist():
    import hue_server
    for prompt in await hue_server.mcp.list_prompts():
        text = (await hue_server.mcp.get_prompt(prompt.name)).messages[0].content.text
        assert "hue://" not in text


def test_phue_does_not_log_the_bridge_key():
    # Check the level set on the logger itself: pytest changes the inherited one.
    assert logging.getLogger("phue").level >= logging.WARNING


def test_openapi_read_explains_an_unreachable_bridge(bridge, monkeypatch):
    from starlette.testclient import TestClient

    import hue_api

    def offline(*args):
        raise OSError("No route to host")
    with TestClient(hue_api.app, raise_server_exceptions=False) as client:
        monkeypatch.setattr(bridge, "get_light", offline)
        response = client.get("/lights")
    assert response.status_code == 503
    assert "Hue bridge unavailable" in response.json()["detail"]
