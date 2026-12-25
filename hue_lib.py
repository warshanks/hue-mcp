
import functools
import http.client
import json
import logging
import os
import socket
import ssl
import asyncio
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from phue import Bridge, PhueException, PhueRegistrationException

# --- Configuration ---
CONFIG_DIR = os.path.expanduser("~/.hue-mcp")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
BRIDGE_IP_OVERRIDE = None

# Configure logging
logging.basicConfig(level=logging.INFO,
                   format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger("hue-lib")
# phue logs the bridge's app key at INFO every time it connects.
logging.getLogger("phue").setLevel(logging.WARNING)

@dataclass
class HueContext:
    """Context object holding the Hue bridge connection and light information cache."""
    bridge: Bridge
    light_info: dict[str, Any]  # Cache of light information


def unavailable_message(error: str) -> str:
    """Build an error message that points at the usual causes."""
    return (
        f"Hue bridge unavailable: {error}. Check that the bridge is powered on and "
        "reachable on this network. On macOS, an instant '[Errno 65] No route to host' "
        "usually means the calling app was denied Local Network access — check "
        "System Settings > Privacy & Security > Local Network."
    )

# --- Helper Functions ---

def get_local_ip() -> str:
    """Get the local IP address of the machine."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(('10.255.255.255', 1))
        IP = s.getsockname()[0]
    except Exception:
        IP = '127.0.0.1'
    finally:
        s.close()
    return IP

def get_subnet(ip: str) -> str:
    """Get the subnet of an IP address."""
    return '.'.join(ip.split('.')[:3])

def discover_bridge_ip() -> str | None:
    """Discover Hue Bridge IP via meethue.com API."""
    try:
        import urllib.request
        with urllib.request.urlopen('https://discovery.meethue.com/', timeout=5) as response:
            data = json.loads(response.read().decode())
            if isinstance(data, list) and len(data) > 0:
                return data[0].get('internalipaddress')
    except Exception as e:
        logger.debug(f"Web discovery failed: {e}")
    return None

def rgb_to_xy(r: int, g: int, b: int) -> list[float]:
    """Convert RGB color values to XY color space."""
    r, g, b = r / 255.0, g / 255.0, b / 255.0
    r = pow((r + 0.055) / 1.055, 2.4) if r > 0.04045 else r / 12.92
    g = pow((g + 0.055) / 1.055, 2.4) if g > 0.04045 else g / 12.92
    b = pow((b + 0.055) / 1.055, 2.4) if b > 0.04045 else b / 12.92
    X = r * 0.649926 + g * 0.103455 + b * 0.197109
    Y = r * 0.234327 + g * 0.743075 + b * 0.022598
    Z = r * 0.000000 + g * 0.053077 + b * 1.035763
    sum_XYZ = X + Y + Z
    if sum_XYZ == 0:
        return [0.0, 0.0]
    return [X / sum_XYZ, Y / sum_XYZ]

def kelvin_to_mired(kelvin: int) -> int:
    """Convert to mireds, the unit the v1 API's "ct" field takes."""
    return round(1_000_000 / kelvin)

def percent_to_bri(percent: int) -> int:
    """Convert to the 1-254 scale the v1 API's "bri" field takes."""
    return round(percent * 254 / 100)

def bri_to_percent(bri: int) -> int:
    # The dimmest level rounds to 0%, which would read as off.
    return max(1, round(bri * 100 / 254))

def with_brightness_percent(state: dict[str, Any]) -> dict[str, Any]:
    """Copy a raw v1 state, replacing "bri" with "brightness" as a percentage."""
    state = dict(state)
    if "bri" in state:
        state["brightness"] = bri_to_percent(state.pop("bri"))
    return state

def validate_light_id(light_id: int | str, light_info: dict[str, Any]) -> bool:
    return str(light_id) in light_info

def validate_group_id(group_id: int | str, bridge: Bridge) -> bool:
    # Group 0 is the bridge's built-in "all lights" group, which it leaves out of the list.
    return str(group_id) == "0" or str(group_id) in bridge.get_group()

def format_light_info(light_info: dict[str, Any]) -> dict[str, Any]:
    result = {}
    for light_id, light in light_info.items():
        state = with_brightness_percent(light["state"])
        result[light_id] = {
            "name": light["name"],
            "on": state["on"],
            "reachable": state.get("reachable", True),
            "brightness": state.get("brightness"),
            "color_mode": state.get("colormode"),
            "effect": state.get("effect"),
            "supported_effects": light.get("supported_effects", []),
            "type": light["type"],
            "model": light.get("modelid"),
            "manufacturer": light.get("manufacturername"),
        }
    return result

# --- Effects ---
#
# The bridge splits effects across its two APIs: colorloop exists only in v1, while
# candle, fire, sparkle, etc. exist only in v2. phue speaks only v1, which reports
# "effect": "none" even while a v2 effect is running.

def clip_v2_request(bridge: Bridge, method: str, path: str, body: dict | None = None) -> list[dict]:
    """Call the bridge's v2 API and return the response's data list."""
    # The bridge's certificate is issued by Signify's private CA to its bridge ID, not
    # its IP, so it can't pass normal verification. This is no weaker than the v1 API,
    # where phue sends the same key over plain HTTP.
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE

    connection = http.client.HTTPSConnection(bridge.ip, timeout=10, context=context)
    try:
        connection.request(
            method,
            f"/clip/v2/{path}",
            body=None if body is None else json.dumps(body),
            headers={"hue-application-key": bridge.username},
        )
        response = connection.getresponse()
        raw = response.read()
    finally:
        connection.close()

    try:
        payload = json.loads(raw)
    except ValueError:
        raise RuntimeError(f"unexpected response from bridge (HTTP {response.status})") from None
    if payload.get("errors"):
        raise RuntimeError("; ".join(e.get("description", str(e)) for e in payload["errors"]))
    return payload.get("data", [])

def parse_v2_effects(v2_light: dict[str, Any]) -> tuple[list[str], str]:
    """Return a v2 light's (supported effects, running effect or 'no_effect')."""
    if "effects_v2" in v2_light:
        values = v2_light["effects_v2"]["action"]["effect_values"]
        active = v2_light["effects_v2"]["status"]["effect"]
    else:  # Older firmware
        effects = v2_light.get("effects", {})
        values = effects.get("effect_values", [])
        active = effects.get("status", "no_effect")
    return [v for v in values if v != "no_effect"], active

def fetch_light_info(bridge: Bridge) -> dict[str, Any]:
    """Get all lights from v1, adding the effects that only v2 knows about."""
    info = bridge.get_light()
    try:
        v2_lights = {light.get("id_v1"): light
                     for light in clip_v2_request(bridge, "GET", "resource/light")}
    except Exception as e:
        logger.warning(f"Hue v2 API unavailable, only colorloop will be offered: {e}")
        v2_lights = {}

    for lid, light in info.items():
        supported, active = parse_v2_effects(v2_lights.get(f"/lights/{lid}", {}))
        if "effect" in light.get("state", {}):
            supported.append("colorloop")
        if supported:
            light["supported_effects"] = supported
        if active != "no_effect":
            light["state"]["effect"] = active
    return info

def set_v2_effect(bridge: Bridge, lid: str, effect: str) -> None:
    """Start a v2 effect, turning the light on, or stop the running one with 'no_effect'."""
    for light in clip_v2_request(bridge, "GET", "resource/light"):
        if light.get("id_v1") == f"/lights/{lid}":
            break
    else:
        raise RuntimeError(f"light {lid} not found in the v2 API")

    if effect == "no_effect" and parse_v2_effects(light)[1] == "no_effect":
        return
    body: dict[str, Any] = (
        {"effects_v2": {"action": {"effect": effect}}} if "effects_v2" in light
        else {"effects": {"effect": effect}}
    )
    if effect != "no_effect":
        body["on"] = {"on": True}
    clip_v2_request(bridge, "PUT", f"resource/light/{light['id']}", body)

# --- Write helpers ---

COLOR_PRESETS: dict[str, dict[str, Any]] = {
    "warm": {"ct": kelvin_to_mired(2500)},
    "cool": {"ct": kelvin_to_mired(4500)},
    "daylight": {"ct": kelvin_to_mired(6500)},
    "concentration": {"ct": kelvin_to_mired(4600), "bri": 254},
    "relax": {"ct": kelvin_to_mired(2700), "bri": 144},
    "reading": {"ct": kelvin_to_mired(3200), "bri": 219},
    "energize": {"ct": kelvin_to_mired(6000), "bri": 254},
    "red": {"xy": rgb_to_xy(255, 0, 0)},
    "green": {"xy": rgb_to_xy(0, 255, 0)},
    "blue": {"xy": rgb_to_xy(0, 0, 255)},
    "purple": {"xy": rgb_to_xy(128, 0, 128)},
    "orange": {"xy": rgb_to_xy(255, 165, 0)},
}

def brightness_error(brightness: int) -> str | None:
    if 1 <= brightness <= 100: return None
    return "Error: Brightness must be 1-100%. To go dark, turn the light or group off instead."

def temperature_error(temp: int) -> str | None:
    return None if 2000 <= temp <= 6500 else "Error: Temperature must be 2000K-6500K."

def rgb_error(rgb: list[int]) -> str | None:
    if len(rgb) != 3 or not all(0 <= c <= 255 for c in rgb):
        return "Error: RGB must be three values, each 0-255."
    if not any(rgb):
        return "Error: RGB(0, 0, 0) is not a color a light can show. Turn the light off instead."
    return None

def preset_error(preset: str) -> str | None:
    if preset in COLOR_PRESETS: return None
    return f"Error: Unknown preset '{preset}'. Available: {', '.join(COLOR_PRESETS)}."

def check_v1_response(responses: list[list[dict[str, Any]]]) -> None:
    """Raise if the bridge rejected any part of a v1 write; phue only logs that."""
    errors = [item["error"]["description"]
              for response in responses for item in response if "error" in item]
    if errors:
        raise RuntimeError("; ".join(errors))

def reports_bridge_errors(func: Callable[..., str]) -> Callable[..., str]:
    """Turn bridge failures into the "Error: ..." strings that the tools return."""
    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> str:
        try:
            return func(*args, **kwargs)
        except (RuntimeError, OSError, http.client.HTTPException, PhueException) as e:
            logger.error(f"{func.__name__} failed: {e}")
            return f"Error: {e}"
    return wrapper

@reports_bridge_errors
def _change_light(light_id: int, state: dict[str, Any], done: str, bridge: Bridge, info: dict) -> str:
    """Apply a v1 state to a light in one request, so "on" and the rest can't be split."""
    lid = str(light_id)
    if not validate_light_id(lid, info): return f"Error: Light {lid} not found."
    if "xy" in state and "xy" not in info[lid]["state"]:
        return f"Error: Light {lid} does not support color."
    if "ct" in state and "ct" not in info[lid]["state"]:
        return f"Error: Light {lid} does not support color temperature."
    check_v1_response(bridge.set_light(int(lid), state))
    return f"Light {lid} ({info[lid]['name']}) {done}."

@reports_bridge_errors
def _change_group(group_id: int, state: dict[str, Any], done: str, bridge: Bridge) -> str:
    """Apply a v1 state to a group, turning it on only if every light in it is off."""
    if not validate_group_id(group_id, bridge): return f"Error: Group {group_id} not found."
    group = bridge.get_group(int(group_id))
    if "on" not in state and not group["state"]["any_on"]:
        state = {"on": True, **state}
    check_v1_response(bridge.set_group(int(group_id), state))
    return f"Group {group_id} ({group['name']}) {done}."

# --- Core Logic ---

def load_config() -> dict[str, Any]:
    """Read the config file, tolerating a missing, empty, or corrupt file.

    Returning {} on a parse error is deliberate but lossy: the caller loses the
    stored username and falls back to bridge registration. save_config() writes
    atomically so a concurrent writer can't produce that state in the first place.
    """
    if not os.path.exists(CONFIG_FILE):
        return {}
    try:
        with open(CONFIG_FILE) as f:
            config = json.load(f)
    except (OSError, ValueError) as e:
        logger.error(f"Error loading config: {e}")
        return {}
    return config if isinstance(config, dict) else {}


def save_config(config: dict[str, Any]) -> None:
    """Write the config atomically.

    Several apps (Claude Desktop, Wyvern Chat, LM Studio, ...) run this server
    concurrently, and Claude Desktop alone spawns it twice. A plain open(.., 'w')
    truncates in place, so a reader can observe a zero-byte file, lose the stored
    username, and drop into the 30-second link-button loop.
    """
    os.makedirs(CONFIG_DIR, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=CONFIG_DIR, prefix=".config-", suffix=".json")
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(config, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, CONFIG_FILE)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def connect_bridge(link_button_attempts: int = 10) -> tuple[Bridge, dict[str, Any]]:
    """Connect to the Hue Bridge, returning it alongside the light cache.

    `link_button_attempts` bounds the pairing retry loop; pass 1 to fail fast when
    blocking would be worse than reporting the problem.
    """
    os.makedirs(CONFIG_DIR, exist_ok=True)
    local_ip = get_local_ip()
    local_subnet = get_subnet(local_ip)
    logger.info(f"Detected local IP: {local_ip}, Subnet: {local_subnet}")

    bridge_ip = BRIDGE_IP_OVERRIDE
    bridge_username = None
    config = load_config()

    for bridge_cfg in config.get('bridges', []):
        b_ip = bridge_cfg.get('bridge_ip')
        if b_ip and get_subnet(b_ip) == local_subnet:
            bridge_ip = b_ip
            bridge_username = bridge_cfg.get('username')
            logger.info(f"Found matching bridge configuration for {bridge_ip}")
            break

    if not bridge_ip:
        logger.info("Discovery started...")
        try:
            discovered = Bridge()
            if get_subnet(discovered.ip) == local_subnet:
                bridge_ip = discovered.ip
        except Exception:
            pass

        if not bridge_ip:
            bridge_ip = discover_bridge_ip()

        if not bridge_ip:
            raise RuntimeError("Could not discover a local Hue Bridge.")

    logger.info(f"Connecting to bridge at {bridge_ip}")
    attempts = max(1, link_button_attempts)
    for i in range(attempts):
        bridge = Bridge(bridge_ip, username=bridge_username)
        try:
            bridge.connect()
            break
        except PhueRegistrationException:
            logger.warning(f"Press link button on Hue Bridge! (Attempt {i+1}/{attempts})")
            if i < attempts - 1:
                time.sleep(3)
    else:
        raise RuntimeError(
            f"Bridge at {bridge_ip} is not paired. Press the link button on the "
            "bridge, then try again."
        )

    # Re-read before merging so a bridge another process registered meanwhile
    # isn't dropped from the file.
    config = load_config()
    bridges = config.setdefault('bridges', [])
    new_b = {'bridge_ip': bridge.ip, 'username': bridge.username}
    for i, b in enumerate(bridges):
        if b.get('bridge_ip') == bridge.ip:
            bridges[i] = new_b
            break
    else:
        bridges.append(new_b)
    save_config(config)

    return bridge, fetch_light_info(bridge)


async def connect_to_bridge() -> HueContext:
    """Establish connection to Hue Bridge."""
    try:
        # Off the event loop: connect_bridge() blocks on network I/O and, when the
        # bridge needs pairing, on time.sleep().
        bridge, info = await asyncio.to_thread(connect_bridge)
    except Exception as e:
        logger.error(f"Error connecting: {e}")
        raise
    return HueContext(bridge=bridge, light_info=info)

# --- Logic Implementation Functions ---

def get_all_lights_impl(info: dict) -> dict:
    return format_light_info(info)

def get_light_impl(light_id: int, info: dict) -> dict | str:
    lid = str(light_id)
    if lid not in info:
        return f"Error: Light with ID {light_id} not found."
    return {**info[lid], "state": with_brightness_percent(info[lid]["state"])}

def get_all_groups_impl(bridge: Bridge) -> dict | str:
    try:
        groups = bridge.get_group()
        formatted = {}
        for gid, group in groups.items():
            formatted[gid] = {
                "name": group["name"],
                "type": group["type"],
                "lights": group["lights"],
                "on": group["state"]["all_on"],
                "any_on": group["state"]["any_on"]
            }
        return formatted
    except Exception as e:
        return f"Error: {e}"

def get_group_impl(group_id: int, bridge: Bridge) -> dict | str:
    try:
        if not validate_group_id(group_id, bridge):
            return f"Error: Group {group_id} not found."
        group = bridge.get_group(int(group_id))
        return {**group, "action": with_brightness_percent(group.get("action", {}))}
    except Exception as e:
        return f"Error: {e}"

def get_all_scenes_impl(bridge: Bridge) -> dict | str:
    try:
        scenes = bridge.get_scene()
        formatted = {}
        for sid, scene in scenes.items():
            formatted[sid] = {
                "name": scene.get("name", "Unknown"),
                "type": scene.get("type", "Unknown"),
                "group": scene.get("group"),
                "lights": scene.get("lights", []),
            }
        return formatted
    except Exception as e:
        return f"Error: {e}"

def turn_on_light_impl(light_id: int, bridge: Bridge, info: dict) -> str:
    return _change_light(light_id, {"on": True}, "turned on", bridge, info)

def turn_off_light_impl(light_id: int, bridge: Bridge, info: dict) -> str:
    return _change_light(light_id, {"on": False}, "turned off", bridge, info)

def set_brightness_impl(light_id: int, brightness: int, bridge: Bridge, info: dict) -> str:
    if error := brightness_error(brightness): return error
    return _change_light(light_id, {"on": True, "bri": percent_to_bri(brightness)},
                         f"brightness set to {brightness}%", bridge, info)

def set_color_rgb_impl(light_id: int, r: int, g: int, b: int, bridge: Bridge, info: dict) -> str:
    if error := rgb_error([r, g, b]): return error
    return _change_light(light_id, {"on": True, "xy": rgb_to_xy(r, g, b)},
                         f"color set to RGB({r}, {g}, {b})", bridge, info)

def set_color_temperature_impl(light_id: int, temp: int, bridge: Bridge, info: dict) -> str:
    if error := temperature_error(temp): return error
    return _change_light(light_id, {"on": True, "ct": kelvin_to_mired(temp)},
                         f"color temperature set to {temp}K", bridge, info)

def set_color_preset_impl(light_id: int, preset: str, bridge: Bridge, info: dict) -> str:
    if error := preset_error(preset): return error
    return _change_light(light_id, {"on": True, **COLOR_PRESETS[preset]},
                         f"set to preset '{preset}'", bridge, info)

def alert_light_impl(light_id: int, bridge: Bridge, info: dict) -> str:
    return _change_light(light_id, {"alert": "select"}, "alerted", bridge, info)

def turn_on_group_impl(group_id: int, bridge: Bridge) -> str:
    return _change_group(group_id, {"on": True}, "turned on", bridge)

def turn_off_group_impl(group_id: int, bridge: Bridge) -> str:
    return _change_group(group_id, {"on": False}, "turned off", bridge)

def set_group_brightness_impl(group_id: int, brightness: int, bridge: Bridge) -> str:
    if error := brightness_error(brightness): return error
    return _change_group(group_id, {"bri": percent_to_bri(brightness)},
                         f"brightness set to {brightness}%", bridge)

def set_group_color_rgb_impl(group_id: int, r: int, g: int, b: int, bridge: Bridge) -> str:
    if error := rgb_error([r, g, b]): return error
    return _change_group(group_id, {"xy": rgb_to_xy(r, g, b)},
                         f"color set to RGB({r}, {g}, {b})", bridge)

def set_group_color_temperature_impl(group_id: int, temp: int, bridge: Bridge) -> str:
    if error := temperature_error(temp): return error
    return _change_group(group_id, {"ct": kelvin_to_mired(temp)},
                         f"color temperature set to {temp}K", bridge)

def set_group_color_preset_impl(group_id: int, preset: str, bridge: Bridge) -> str:
    if error := preset_error(preset): return error
    return _change_group(group_id, COLOR_PRESETS[preset], f"set to preset '{preset}'", bridge)

@reports_bridge_errors
def set_scene_impl(group_id: int, scene_id: str, bridge: Bridge) -> str:
    if not validate_group_id(group_id, bridge): return f"Error: Group {group_id} not found."
    if scene_id not in bridge.get_scene(): return f"Error: Scene {scene_id} not found."
    check_v1_response(bridge.set_group(int(group_id), {"scene": scene_id}))
    return f"Scene {scene_id} applied to group {group_id}."

def find_light_by_name_impl(name: str, info: dict) -> dict | str:
    name_lower = name.lower()
    matches = {}
    for lid, l in info.items():
        if name_lower in l['name'].lower():
            matches[lid] = {
                "id": lid,
                "name": l['name'],
                "type": l['type'],
                "on": l['state']['on']
            }
    if not matches: return f"No lights found containing '{name}'."
    return matches

@reports_bridge_errors
def create_group_impl(name: str, light_ids: list[int], bridge: Bridge, info: dict) -> str:
    invalid = [l for l in light_ids if not validate_light_id(l, info)]
    if invalid: return f"Error: Invalid lights {invalid}"
    res = bridge.create_group(name, [str(l) for l in light_ids])
    check_v1_response([res])
    gid = list(res[0]['success'].values())[0].split('/')[-1]
    return f"Group '{name}' created with ID {gid}."

def quick_scene_impl(name: str, bridge: Bridge, info: dict, rgb: list[int] | None = None, temp: int | None = None, brightness: int | None = None, group_id: int = 0) -> str:
    # Validate everything first so a bad value can't leave the scene half applied.
    if rgb is not None and temp is not None:
        return "Error: Give either rgb or temperature, not both."
    state: dict[str, Any] = {"on": True}
    changes = []
    if brightness is not None:
        if error := brightness_error(brightness): return error
        state["bri"] = percent_to_bri(brightness)
        changes.append(f"brightness {brightness}%")
    if rgb is not None:
        if error := rgb_error(rgb): return error
        state["xy"] = rgb_to_xy(*rgb)
        changes.append(f"rgb {rgb}")
    if temp is not None:
        if error := temperature_error(temp): return error
        state["ct"] = kelvin_to_mired(temp)
        changes.append(f"temp {temp}K")
    return _change_group(group_id, state, f"set to scene '{name}' ({', '.join(changes) or 'on'})", bridge)

def refresh_lights_impl(bridge: Bridge, context: HueContext) -> str:
    context.light_info = fetch_light_info(bridge)
    return f"Refreshed information for {len(context.light_info)} lights."

@reports_bridge_errors
def set_light_effect_impl(light_id: int, effect: str, bridge: Bridge, info: dict) -> str:
    lid = str(light_id)
    if not validate_light_id(lid, info): return f"Error: Light {lid} not found."
    supported = info[lid].get("supported_effects", [])
    if not supported: return f"Error: Light {lid} does not support effects."
    if effect != "none" and effect not in supported:
        return (f"Error: Light {lid} does not support effect '{effect}'. "
                f"Supported: {', '.join(supported)}, or none to stop.")

    has_v2 = any(e != "colorloop" for e in supported)
    # Each API is blind to the other's effects, so stop the other one's explicitly.
    if effect == "colorloop":
        if has_v2:
            set_v2_effect(bridge, lid, "no_effect")
        check_v1_response(bridge.set_light(int(lid), {"on": True, "effect": "colorloop"}))
    else:
        if "colorloop" in supported and bridge.get_light(int(lid), "effect") == "colorloop":
            check_v1_response(bridge.set_light(int(lid), {"effect": "none"}))
        if has_v2:
            set_v2_effect(bridge, lid, "no_effect" if effect == "none" else effect)
    info[lid]["state"]["effect"] = effect
    return f"Set {effect} on light {lid}."
