"""Tests for controlling lights and groups, and for how the servers expose that.

FakeBridge enforces the v1 rules the real bridge does: ct is in mireds (153-500), and
a light that is off rejects changes unless the same request turns it on.
"""
import json
import logging
import os
import re
import sys

import pytest

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import hue_lib


def scene(name, group="5", recycle=False):
    kind = {"type": "GroupScene", "group": group} if group else {"type": "LightScene"}
    return {"name": name, "lights": ["1"], "owner": "some-app-id", "recycle": recycle, **kind}


class FakeBridge:
    ip = "192.168.1.50"
    username = "app-key"

    def __init__(self, on=(True, True)):
        self.lights = {
            str(i): {"name": f"Lamp {i}", "type": "Extended color light", "swversion": "1.116.12",
                     "state": {"on": is_on, "bri": 100, "xy": [0.5, 0.4], "ct": 300,
                               "colormode": "xy", "reachable": True}}
            for i, is_on in enumerate(on, start=1)
        }
        self.scenes = {
            "abc": scene("Relax"),
            "def": scene("Arctic aurora"),
            "ghi": scene("Everywhere", group=None),
            "jkl": scene("HueEssentialsEffect", group=None, recycle=True),
        }
        self.writes = []
        self.offline = False

    def _apply(self, light, data):
        if not 153 <= data.get("ct", 153) <= 500:
            return {"error": {"type": 7, "description": "invalid value for parameter, ct"}}
        if not data.get("on", light["state"]["on"]) and set(data) != {"on"}:
            return {"error": {"type": 201, "description": "device is set to off"}}
        light["state"].update(data)
        for mode in ("xy", "ct"):
            if mode in data:
                light["state"]["colormode"] = mode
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
        room = {"name": "Room", "type": "Room", "lights": list(self.lights), "state": state}
        if group_id is None:
            return {"5": room}  # Like the real bridge, group 0 is not listed...
        return {**room, "name": "Group 0"} if group_id == 0 else room  # ...but is readable

    def set_group(self, group_id, parameter, value=None):
        data = self._write(parameter, value)
        if data.get("on"):
            return [[self._apply(light, data) for light in self.lights.values()]]
        lit = [light for light in self.lights.values() if light["state"]["on"]]
        return [[self._apply(light, data) for light in lit]]

    def create_group(self, name, lights):
        self._write("create", (name, lights))
        return [{"success": {"id": "/groups/7"}}]

    def get_scene(self):
        return self.scenes


@pytest.fixture(autouse=True)
def no_v2(monkeypatch):
    monkeypatch.setattr(hue_lib, "clip_v2_request", lambda *a, **k: [])


def states(bridge):
    return [light["state"] for light in bridge.lights.values()]


def set_light(bridge, light_id=1, **settings):
    return hue_lib.set_light_impl(bridge, bridge.get_light(), light_id, **settings)


def set_group(bridge, group_id=5, **settings):
    return hue_lib.set_group_impl(bridge, group_id, **settings)


both_setters = pytest.mark.parametrize("change", [set_light, set_group])


def read_light(bridge, light_id="1"):
    return hue_lib.get_lights_impl(bridge, bridge.get_light())["lights"][light_id]


# --- Changing lights and groups ---

@both_setters
def test_several_settings_apply_in_one_request(change):
    bridge = FakeBridge()
    result = change(bridge, brightness=40, temperature=2700)
    assert "40%" in result and "2700K" in result
    assert len(bridge.writes) == 1
    assert (states(bridge)[0]["bri"], states(bridge)[0]["ct"]) == (102, 370)


@both_setters
def test_on_and_off(change):
    bridge = FakeBridge(on=(True, True))
    assert "off" in change(bridge, on=False)
    assert states(bridge)[0]["on"] is False
    assert "on" in change(bridge, on=True)
    assert states(bridge)[0]["on"] is True


@both_setters
@pytest.mark.parametrize("settings", [
    {},
    {"brightness": -1}, {"brightness": 101}, {"brightness": 254},
    {"temperature": 9}, {"temperature": 0}, {"temperature": 9000},
    {"rgb": []}, {"rgb": [1, 2]}, {"rgb": [0, 0, 999]},
    {"rgb": [255, 0, 0], "temperature": 3000},
    {"on": False, "brightness": 50},
    {"brightness": 50, "temperature": 9},
])
def test_invalid_settings_change_nothing(change, settings):
    bridge = FakeBridge()
    assert change(bridge, **settings).startswith("Error")
    assert bridge.writes == []


@both_setters
@pytest.mark.parametrize("settings", [{"brightness": 0}, {"rgb": [0, 0, 0]}])
def test_settings_that_mean_dark_point_to_turning_it_off(change, settings):
    # The bridge would leave the light on: 0 is its dimmest level, and black has no color.
    bridge = FakeBridge()
    result = change(bridge, **settings)
    assert result.startswith("Error") and "on=false" in result
    assert bridge.writes == []


def test_unknown_targets_are_rejected():
    bridge = FakeBridge()
    assert "not found" in set_light(bridge, 99, on=True)
    assert "not found" in set_group(bridge, 99, on=True)
    assert "not found" in hue_lib.alert_light_impl(bridge, bridge.get_light(), 99)
    assert "not found" in hue_lib.set_scene_impl(bridge, 99, "Relax")
    assert bridge.writes == []


@pytest.mark.parametrize("missing, settings", [("xy", {"rgb": [255, 0, 0]}), ("ct", {"temperature": 3000})])
def test_setting_the_light_lacks_is_rejected(missing, settings):
    bridge = FakeBridge()
    del bridge.lights["1"]["state"][missing]
    result = set_light(bridge, **settings)
    assert result.startswith("Error") and "does not support" in result
    assert bridge.writes == []


SETTINGS = [{"brightness": 50}, {"rgb": [255, 0, 0]}, {"temperature": 3000}]


@pytest.mark.parametrize("settings", SETTINGS)
def test_light_change_works_if_switched_off_since_last_read(settings):
    bridge = FakeBridge()
    info = bridge.get_light()
    bridge.lights["1"]["state"]["on"] = False
    assert "Error" not in hue_lib.set_light_impl(bridge, info, 1, **settings)
    assert states(bridge)[0]["on"] is True


@pytest.mark.parametrize("settings", SETTINGS)
def test_group_change_leaves_off_members_off(settings):
    bridge = FakeBridge(on=(True, False))
    assert "Error" not in set_group(bridge, **settings)
    assert [s["on"] for s in states(bridge)] == [True, False]


@pytest.mark.parametrize("before, settings", [
    *[((True, False), {**s, "on": True}) for s in SETTINGS],
    *[((False, False), s) for s in SETTINGS],
])
def test_group_change_turns_everything_on_if_asked_or_if_all_off(before, settings):
    bridge = FakeBridge(on=before)
    assert "Error" not in set_group(bridge, **settings)
    assert [s["on"] for s in states(bridge)] == [True, True]


def test_group_zero_is_every_light():
    bridge = FakeBridge()
    assert "Error" not in set_group(bridge, 0, brightness=10)
    assert [s["bri"] for s in states(bridge)] == [25, 25]


# --- Honest results ---

WRITES = {
    "light": lambda b: set_light(b, brightness=50),
    "group": lambda b: set_group(b, brightness=50),
    "scene": lambda b: hue_lib.set_scene_impl(b, 5, "Relax"),
    "alert": lambda b: hue_lib.alert_light_impl(b, b.get_light(), 1),
    "create": lambda b: hue_lib.create_group_impl(b, b.get_light(), "Desk", [1]),
}
every_write = pytest.mark.parametrize("write", WRITES.values(), ids=WRITES)


@every_write
def test_successful_write_is_not_an_error(write):
    assert "Error" not in write(FakeBridge())


@every_write
def test_rejected_write_is_reported_as_an_error(write, monkeypatch):
    bridge = FakeBridge()
    rejection = {"error": {"description": "bridge said no"}}
    monkeypatch.setattr(bridge, "_apply", lambda *a: rejection)
    monkeypatch.setattr(bridge, "create_group", lambda *a: [rejection])
    result = write(bridge)
    assert result.startswith("Error") and "bridge said no" in result


@every_write
def test_unreachable_bridge_is_reported_as_an_error(write):
    bridge = FakeBridge()
    bridge.offline = True
    result = write(bridge)
    assert result.startswith("Error") and "No route to host" in result


# --- Reading: values come back in the units they are set in ---

@pytest.mark.parametrize("setting, values", [
    ("brightness", range(1, 101)),
    ("temperature", range(2000, 6501, 50)),
])
def test_values_read_back_as_they_were_set(setting, values):
    bridge = FakeBridge()
    for value in values:
        set_light(bridge, **{setting: value})
        assert read_light(bridge)[setting] == value


@pytest.mark.parametrize("rgb", [
    [255, 0, 0], [0, 255, 0], [0, 0, 255], [255, 255, 255], [255, 147, 41], [90, 20, 255]])
def test_color_reads_back_as_it_was_set(rgb):
    bridge = FakeBridge()
    set_light(bridge, rgb=rgb)
    assert read_light(bridge)["rgb"] == pytest.approx(rgb, abs=2)


@pytest.mark.parametrize("rgb, xy", [
    ([255, 0, 0], (0.73, 0.27)), ([0, 255, 0], (0.12, 0.83)), ([0, 0, 255], (0.16, 0.02)),
    ([255, 255, 255], (0.32, 0.33))])
def test_colors_land_in_the_right_part_of_the_xy_diagram(rgb, xy):
    assert hue_lib.rgb_to_xy(*rgb) == pytest.approx(xy, abs=0.02)


def test_only_the_active_color_setting_is_shown():
    bridge = FakeBridge()
    set_light(bridge, temperature=2700)
    assert "rgb" not in read_light(bridge)
    set_light(bridge, rgb=[255, 0, 0])
    assert "temperature" not in read_light(bridge)


def test_values_at_the_ends_of_the_bridge_scale_stay_settable():
    bridge = FakeBridge()
    bridge.lights["1"]["state"].update(bri=1, ct=153, colormode="ct")
    light = read_light(bridge)
    assert (light["brightness"], light["temperature"]) == (1, 6500)


def test_reading_shows_what_differs_from_normal_and_leaves_out_the_rest():
    bridge = FakeBridge()
    assert not {"reachable", "effect", "supported_effects", "swversion"} & read_light(bridge).keys()
    bridge.lights["1"]["state"]["reachable"] = False
    assert read_light(bridge)["reachable"] is False


def test_a_light_that_only_switches_is_readable():
    bridge = FakeBridge()
    bridge.lights["1"] = {"name": "Plug", "type": "On/Off plug-in unit", "state": {"on": True}}
    assert read_light(bridge) == {"name": "Plug", "type": "On/Off plug-in unit", "on": True}


def test_groups_are_listed_with_light_ids_that_can_be_passed_back():
    bridge = FakeBridge()
    groups = hue_lib.get_lights_impl(bridge, bridge.get_light())["groups"]
    assert groups == {"5": {"name": "Room", "type": "Room", "lights": [1, 2]}}


# --- Scenes ---

def test_scenes_are_listed_by_group_without_the_ones_apps_made_for_themselves():
    assert hue_lib.get_scenes_impl(FakeBridge()) == {
        "5": {"name": "Room", "scenes": ["Relax", "Arctic aurora"]},
        "0": {"name": "All lights", "scenes": ["Everywhere"]},
    }


@pytest.mark.parametrize("group_id, name, scene_id", [
    (5, "Relax", "abc"), (5, "arctic AURORA", "def"), (0, "Everywhere", "ghi")])
def test_scene_is_applied_by_name(group_id, name, scene_id):
    bridge = FakeBridge()
    assert "Error" not in hue_lib.set_scene_impl(bridge, group_id, name)
    assert bridge.writes == [{"scene": scene_id}]


def test_unknown_scene_names_the_valid_ones():
    bridge = FakeBridge()
    result = hue_lib.set_scene_impl(bridge, 5, "Cozy")
    assert result.startswith("Error")
    assert "Relax" in result and "Arctic aurora" in result
    assert "HueEssentialsEffect" not in result
    assert bridge.writes == []


def test_scene_for_a_group_without_any_says_so():
    bridge = FakeBridge()
    bridge.scenes = {}
    assert "no scenes" in hue_lib.set_scene_impl(bridge, 5, "Relax")


# --- What the servers expose ---

TOOLS = {"get_lights", "set_light", "set_group", "get_scenes", "set_scene", "create_group", "alert_light"}


@pytest.fixture
def bridge(monkeypatch):
    """A bridge that both servers will connect to."""
    fake = FakeBridge()

    async def connect():
        return hue_lib.HueContext(bridge=fake, light_info=hue_lib.fetch_light_info(fake))
    monkeypatch.setattr(hue_lib, "connect_to_bridge", connect)
    return fake


@pytest.fixture
def api(bridge):
    from starlette.testclient import TestClient

    import hue_api
    with TestClient(hue_api.app, raise_server_exceptions=False) as client:
        yield client


async def call_mcp(*calls):
    """Call the tools in order over one MCP session and return each one's text."""
    from mcp.shared.memory import create_connected_server_and_client_session

    import hue_server
    async with create_connected_server_and_client_session(hue_server.mcp._mcp_server) as client:
        results = [await client.call_tool(name, args) for name, args in calls]
    assert not any(r.isError for r in results), results
    return [r.content[0].text for r in results]


async def test_every_mcp_tool_works(bridge):
    before, *writes, scenes, after = await call_mcp(
        ("get_lights", {}),
        ("set_light", {"light_id": 1, "brightness": 40, "rgb": [255, 0, 0]}),
        ("set_group", {"group_id": 5, "temperature": 2700}),
        ("set_scene", {"group_id": 5, "scene": "Relax"}),
        ("alert_light", {"light_id": 1}),
        ("create_group", {"name": "Desk", "light_ids": [1]}),
        ("get_scenes", {}),
        ("get_lights", {}),
    )
    assert not any("Error" in text for text in writes), writes
    assert json.loads(scenes)["5"]["scenes"] == ["Relax", "Arctic aurora"]
    assert json.loads(before)["lights"]["1"]["brightness"] == 39
    assert json.loads(after)["lights"]["1"]["brightness"] == 40


def test_every_openapi_endpoint_works(bridge, api):
    for path, body in [
        ("/lights/1", {"brightness": 40, "rgb": [255, 0, 0]}),
        ("/groups/5", {"temperature": 2700}),
        ("/groups/5/scene", {"scene": "Relax"}),
        ("/lights/1/alert", None),
        ("/groups", {"name": "Desk", "light_ids": [1]}),
    ]:
        response = api.post(path, json=body)
        assert response.status_code == 200, (path, response.text)
        assert "Error" not in response.text, path
    assert api.get("/scenes").json()["5"]["scenes"] == ["Relax", "Arctic aurora"]
    assert api.get("/lights").json()["lights"]["1"]["brightness"] == 40


async def test_mcp_reads_are_live(bridge):
    from mcp.shared.memory import create_connected_server_and_client_session

    import hue_server
    async with create_connected_server_and_client_session(hue_server.mcp._mcp_server) as client:
        bridge.lights["1"]["state"]["on"] = False
        text = (await client.call_tool("get_lights", {})).content[0].text
    assert json.loads(text)["lights"]["1"]["on"] is False


def test_openapi_reads_are_live(bridge, api):
    bridge.lights["1"]["state"]["on"] = False
    assert api.get("/lights").json()["lights"]["1"]["on"] is False


async def test_mcp_results_carry_no_padding_and_keep_names_readable(bridge):
    bridge.lights["1"]["name"] = "Küche 💡"
    text, = await call_mcp(("get_lights", {}))
    assert "\n" not in text and '": ' not in text
    assert "Küche 💡" in text


async def test_both_servers_offer_the_same_tools_with_the_same_descriptions():
    import hue_api
    import hue_server
    mcp_tools = {t.name: t.description for t in await hue_server.mcp.list_tools()}
    operations = [op for path in hue_api.app.openapi()["paths"].values() for op in path.values()]
    api_tools = {op["operationId"]: op["description"] for op in operations}
    assert mcp_tools.keys() == TOOLS
    assert mcp_tools == api_tools


async def test_setters_describe_the_units_they_take():
    import hue_server
    descriptions = {t.name: t.description for t in await hue_server.mcp.list_tools()}
    for name in ("set_light", "set_group"):
        assert re.search(r"1-100.*2000.*6500.*0-255", descriptions[name], re.DOTALL), name


async def test_prompts_only_reference_things_that_exist():
    import hue_server
    for prompt in await hue_server.mcp.list_prompts():
        text = (await hue_server.mcp.get_prompt(prompt.name)).messages[0].content.text
        assert "hue://" not in text
        assert set(re.findall(r"\b\w+_\w+\b", text)) <= TOOLS


def test_phue_does_not_log_the_bridge_key():
    # Check the level set on the logger itself: pytest changes the inherited one.
    assert logging.getLogger("phue").level >= logging.WARNING


def test_openapi_read_explains_an_unreachable_bridge(bridge, api, monkeypatch):
    def offline(*args):
        raise OSError("No route to host")
    monkeypatch.setattr(bridge, "get_light", offline)
    response = api.get("/lights")
    assert response.status_code == 503
    assert "Hue bridge unavailable" in response.json()["detail"]
