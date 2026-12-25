"""Tests for discovering and applying light effects.

The bridge has two APIs with disjoint effects: colorloop exists only in v1 (phue),
while candle, fire, etc. exist only in v2. FakeBridge models both, with response
shapes copied from a real BSB002 bridge and LST002 lightstrip.
"""
import copy
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import hue_lib

V2_VALUES = ["no_effect", "candle", "fire", "prism", "sparkle", "opal", "glisten"]


class FakeBridge:
    ip = "192.168.1.50"
    username = "app-key"

    def __init__(self, on=True, v1_effect="none", v2_effect="no_effect", legacy_v2=False):
        self.on = on
        self.v1_effect = v1_effect
        self.v2_effect = v2_effect
        self.legacy_v2 = legacy_v2
        self.v2_error = None
        self.writes = []

    # --- v1, as phue exposes it ---

    def get_api(self):
        return {}

    def get_light(self, light_id=None, parameter=None):
        color = {
            "name": "Strip",
            "type": "Extended color light",
            "state": {"on": self.on, "bri": 254, "xy": [0.5, 0.4], "effect": self.v1_effect},
        }
        plain = {"name": "Plug", "type": "On/Off plug-in unit", "state": {"on": True}}
        lights = {"1": color, "2": plain}
        if light_id is None:
            return copy.deepcopy(lights)
        light = lights[str(light_id)]
        return light["state"][parameter] if parameter else light

    def get_group(self):
        return {}

    def set_light(self, light_id, parameter, value=None):
        data = parameter if isinstance(parameter, dict) else {parameter: value}
        self.writes.append(("v1", data))
        if not data.get("on", self.on) and set(data) != {"on"}:
            return [[{"error": {"type": 201, "description": "device is set to off"}}]]
        self.on = data.get("on", self.on)
        self.v1_effect = data.get("effect", self.v1_effect)
        return [[{"success": data}]]

    # --- v2 ---

    def clip(self, bridge, method, path, body=None):
        assert bridge is self
        if self.v2_error:
            raise self.v2_error
        if method == "GET":
            assert path == "resource/light"
            light = {"id": "rid-1", "id_v1": "/lights/1"}
            light["effects"] = {"status": self.v2_effect, "effect_values": V2_VALUES}
            if not self.legacy_v2:
                light["effects_v2"] = {
                    "action": {"effect_values": V2_VALUES},
                    "status": {"effect": self.v2_effect, "effect_values": V2_VALUES},
                }
            return [light, {"id": "rid-2", "id_v1": "/lights/2"}]
        assert (method, path) == ("PUT", "resource/light/rid-1")
        self.writes.append(("v2", body))
        self.on = body.get("on", {}).get("on", self.on)
        if "effects_v2" in body:
            assert not self.legacy_v2, "this bridge predates effects_v2"
            self.v2_effect = body["effects_v2"]["action"]["effect"]
        else:
            self.v2_effect = body["effects"]["effect"]
        return []


@pytest.fixture
def make_bridge(monkeypatch):
    def make(**kwargs):
        bridge = FakeBridge(**kwargs)
        monkeypatch.setattr(hue_lib, "clip_v2_request", bridge.clip, raising=False)
        return bridge
    return make


def read_lights(bridge):
    return hue_lib.get_lights_impl(bridge, hue_lib.fetch_light_info(bridge))["lights"]


# --- Discovery ---

@pytest.mark.parametrize("legacy_v2", [False, True])
def test_light_info_lists_effects_from_both_apis(make_bridge, legacy_v2):
    lights = read_lights(make_bridge(legacy_v2=legacy_v2))
    assert lights["1"]["supported_effects"] == [
        "candle", "fire", "prism", "sparkle", "opal", "glisten", "colorloop"]
    assert "supported_effects" not in lights["2"]


@pytest.mark.parametrize("legacy_v2", [False, True])
def test_running_v2_effect_is_reported_even_though_v1_says_none(make_bridge, legacy_v2):
    assert read_lights(make_bridge(v2_effect="fire", legacy_v2=legacy_v2))["1"]["effect"] == "fire"


def test_running_colorloop_is_reported(make_bridge):
    assert read_lights(make_bridge(v1_effect="colorloop"))["1"]["effect"] == "colorloop"


def test_effect_is_left_out_when_none_is_running(make_bridge):
    assert "effect" not in read_lights(make_bridge())["1"]


def test_bridge_without_v2_still_offers_colorloop(make_bridge):
    bridge = make_bridge()
    bridge.v2_error = OSError("connection refused")
    assert read_lights(bridge)["1"]["supported_effects"] == ["colorloop"]


# --- Applying ---

def set_effect(bridge, effect, light_id=1, **settings):
    info = hue_lib.fetch_light_info(bridge)
    return hue_lib.set_light_impl(bridge, info, light_id, effect=effect, **settings)


@pytest.mark.parametrize("legacy_v2", [False, True])
def test_applies_v2_effect(make_bridge, legacy_v2):
    bridge = make_bridge(legacy_v2=legacy_v2)
    assert "candle" in set_effect(bridge, "candle")
    assert bridge.v2_effect == "candle"


def test_v2_effect_turns_light_on_even_if_cache_is_stale(make_bridge):
    bridge = make_bridge(on=True)
    info = hue_lib.fetch_light_info(bridge)
    bridge.on = False
    hue_lib.set_light_impl(bridge, info, 1, effect="fire")
    assert bridge.on is True


def test_v2_effect_replaces_running_colorloop(make_bridge):
    bridge = make_bridge(v1_effect="colorloop")
    set_effect(bridge, "fire")
    assert (bridge.v1_effect, bridge.v2_effect) == ("none", "fire")


def test_colorloop_replaces_running_v2_effect(make_bridge):
    bridge = make_bridge(v2_effect="fire")
    result = set_effect(bridge, "colorloop")
    assert "Error" not in result
    assert (bridge.v1_effect, bridge.v2_effect) == ("colorloop", "no_effect")


@pytest.mark.parametrize("running", [{"v1_effect": "colorloop"}, {"v2_effect": "fire"}])
def test_none_stops_effect_from_either_api(make_bridge, running):
    bridge = make_bridge(**running)
    result = set_effect(bridge, "none")
    assert "Error" not in result
    assert (bridge.v1_effect, bridge.v2_effect) == ("none", "no_effect")


def test_none_leaves_an_off_light_off(make_bridge):
    bridge = make_bridge(on=False)
    result = set_effect(bridge, "none")
    assert "Error" not in result
    assert bridge.on is False


def test_unsupported_effect_names_the_valid_ones(make_bridge):
    bridge = make_bridge()
    result = set_effect(bridge, "underwater")
    assert result.startswith("Error")
    assert "candle" in result and "colorloop" in result and "none" in result
    assert bridge.writes == []


def test_light_without_effects_is_rejected(make_bridge):
    bridge = make_bridge()
    result = set_effect(bridge, "candle", light_id=2)
    assert result.startswith("Error")
    assert bridge.writes == []


def test_bridge_failure_is_reported_not_claimed_as_success(make_bridge):
    bridge = make_bridge()
    info = hue_lib.fetch_light_info(bridge)
    bridge.v2_error = RuntimeError("bridge said no")
    result = hue_lib.set_light_impl(bridge, info, 1, effect="fire")
    assert result.startswith("Error")
    assert "bridge said no" in result


def test_brightness_is_set_before_the_effect_starts(make_bridge):
    bridge = make_bridge()
    result = set_effect(bridge, "candle", brightness=30)
    assert "30%" in result and "candle" in result
    assert [api for api, _ in bridge.writes] == ["v1", "v2"]


def test_color_is_set_after_the_effect_stops(make_bridge):
    bridge = make_bridge(v2_effect="fire")
    assert "Error" not in set_effect(bridge, "none", rgb=[255, 0, 0])
    assert [api for api, _ in bridge.writes] == ["v2", "v1"]


@pytest.mark.parametrize("effect, settings", [("candle", {"brightness": 0}), ("underwater", {"brightness": 30})])
def test_one_invalid_setting_stops_the_whole_change(make_bridge, effect, settings):
    bridge = make_bridge()
    assert set_effect(bridge, effect, **settings).startswith("Error")
    assert bridge.writes == []


def test_turning_off_can_also_stop_the_effect_but_not_start_one(make_bridge):
    bridge = make_bridge(v2_effect="fire")
    assert set_effect(bridge, "candle", on=False).startswith("Error")
    assert bridge.writes == []
    assert "Error" not in set_effect(bridge, "none", on=False)
    assert (bridge.on, bridge.v2_effect) == (False, "no_effect")


# --- v2 transport ---

@pytest.fixture
def respond_with(monkeypatch):
    """Answer the next v2 request with a canned HTTP response, recording what was sent."""
    sent = {}

    def install(status, body):
        class Connection:
            def __init__(self, host, **kwargs):
                sent["host"] = host

            def request(self, method, url, body=None, headers=None):
                sent.update(method=method, url=url, body=body, headers=headers)

            def getresponse(self):
                response = type("Response", (), {"status": status})()
                response.read = lambda: body
                return response

            def close(self):
                pass

        monkeypatch.setattr("http.client.HTTPSConnection", Connection)
        return sent
    return install


def test_v2_request_authenticates_and_returns_data(respond_with):
    sent = respond_with(200, b'{"errors": [], "data": [{"id": "rid-1"}]}')
    assert hue_lib.clip_v2_request(FakeBridge(), "GET", "resource/light") == [{"id": "rid-1"}]
    assert (sent["host"], sent["url"]) == ("192.168.1.50", "/clip/v2/resource/light")
    assert sent["headers"] == {"hue-application-key": "app-key"}


@pytest.mark.parametrize("status, body, message", [
    (207, b'{"errors": [{"description": "light is soft off"}], "data": []}', "soft off"),
    (503, b"<html>busy</html>", "HTTP 503"),
])
def test_v2_request_raises_on_failure(respond_with, status, body, message):
    respond_with(status, body)
    with pytest.raises(RuntimeError, match=message):
        hue_lib.clip_v2_request(FakeBridge(), "PUT", "resource/light/rid-1", {})
