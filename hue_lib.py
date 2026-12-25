
import asyncio
import functools
import http.client
import json
import logging
import os
import socket
import ssl
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ParamSpec, TypeVar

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

P = ParamSpec("P")
T = TypeVar("T")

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
    red, green, blue = (((c / 255 + 0.055) / 1.055) ** 2.4 if c / 255 > 0.04045 else c / 255 / 12.92
                        for c in (r, g, b))
    X = red * 0.649926 + green * 0.103455 + blue * 0.197109
    Y = red * 0.234327 + green * 0.743075 + blue * 0.022598
    Z = green * 0.053077 + blue * 1.035763
    sum_XYZ = X + Y + Z
    if sum_XYZ == 0:
        return [0.0, 0.0]
    return [X / sum_XYZ, Y / sum_XYZ]

def xy_to_rgb(xy: list[float]) -> list[int]:
    """Convert back from XY, at full intensity because brightness is separate."""
    x, y = xy
    if y == 0:
        return [0, 0, 0]
    X, Z = x / y, (1 - x - y) / y
    # The inverse of the matrix in rgb_to_xy, with Y = 1.
    linear = [max(0.0, c) for c in (
        X * 1.611757 - 0.202805 - Z * 0.302298,
        -X * 0.509057 + 1.411914 + Z * 0.066070,
        X * 0.026086 - 0.072353 + Z * 0.962086,
    )]
    scaled = [c / max(linear) for c in linear]
    return [round(255 * (12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055))
            for c in scaled]

def kelvin_to_mired(kelvin: int) -> int:
    """Convert to mireds, the unit the v1 API's "ct" field takes."""
    return round(1_000_000 / kelvin)

def mired_to_kelvin(mired: int) -> int:
    # Mireds are up to 42K apart, so finer steps than 50K would be false precision.
    # The bridge's coolest value, 153, is just past the 6500K that the setters accept.
    return min(6500, round(1_000_000 / mired / 50) * 50)

def percent_to_bri(percent: int) -> int:
    """Convert to the 1-254 scale the v1 API's "bri" field takes."""
    return round(percent * 254 / 100)

def bri_to_percent(bri: int) -> int:
    # The dimmest level rounds to 0%, which would read as off.
    return max(1, round(bri * 100 / 254))

def summarize_light(light: dict[str, Any]) -> dict[str, Any]:
    """Pick out what matters for controlling a light, in the units the setters take."""
    state = light["state"]
    summary = {"name": light["name"], "type": light["type"], "on": state["on"]}
    if "bri" in state:
        summary["brightness"] = bri_to_percent(state["bri"])
    if state.get("colormode") == "ct":
        summary["temperature"] = mired_to_kelvin(state["ct"])
    elif "colormode" in state and "xy" in state:
        summary["rgb"] = xy_to_rgb(state["xy"])
    if state.get("effect", "none") != "none":
        summary["effect"] = state["effect"]
    if light.get("supported_effects"):
        summary["supported_effects"] = light["supported_effects"]
    if not state.get("reachable", True):
        summary["reachable"] = False
    return summary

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

def apply_effect(bridge: Bridge, light_id: int, effect: str, supported: list[str]) -> None:
    """Start an effect or stop the running one with 'none'."""
    has_v2 = any(e != "colorloop" for e in supported)
    # Each API is blind to the other's effects, so stop the other one's explicitly.
    if effect == "colorloop":
        if has_v2:
            set_v2_effect(bridge, str(light_id), "no_effect")
        check_v1_response(bridge.set_light(light_id, {"on": True, "effect": "colorloop"}))
    else:
        if "colorloop" in supported and bridge.get_light(light_id, "effect") == "colorloop":
            check_v1_response(bridge.set_light(light_id, {"effect": "none"}))
        if has_v2:
            set_v2_effect(bridge, str(light_id), "no_effect" if effect == "none" else effect)

# --- Write helpers ---

def requested_state(on: bool | None, brightness: int | None, temperature: int | None,
                    rgb: list[int] | None) -> tuple[dict[str, Any], list[str]]:
    """Validate the settings, returning them as a v1 state and as text for the result."""
    state: dict[str, Any] = {}
    changes = []
    if on is not None:
        state["on"] = on
        changes.append("on" if on else "off")
    if brightness is not None:
        if brightness == 0:
            raise ValueError("Brightness 0 would leave it on at its dimmest. Use on=false instead.")
        if not 1 <= brightness <= 100:
            raise ValueError("Brightness must be 1-100 percent.")
        state["bri"] = percent_to_bri(brightness)
        changes.append(f"brightness {brightness}%")
    if temperature is not None:
        if not 2000 <= temperature <= 6500:
            raise ValueError("Temperature must be 2000-6500 kelvin.")
        state["ct"] = kelvin_to_mired(temperature)
        changes.append(f"temperature {temperature}K")
    if rgb is not None:
        if temperature is not None:
            raise ValueError("Give either rgb or temperature, not both.")
        if len(rgb) != 3 or not all(0 <= c <= 255 for c in rgb):
            raise ValueError("RGB must be three values, each 0-255.")
        if not any(rgb):
            raise ValueError("Black is not a color a light can show. Use on=false instead.")
        state["xy"] = rgb_to_xy(*rgb)
        changes.append(f"rgb {rgb}")
    if on is False and len(state) > 1:
        raise ValueError("Other settings can't be combined with on=false.")
    return state, changes

def check_v1_response(responses: list[list[dict[str, Any]]]) -> None:
    """Raise if the bridge rejected any part of a v1 write; phue only logs that."""
    errors = [item["error"]["description"]
              for response in responses for item in response if "error" in item]
    if errors:
        raise RuntimeError("; ".join(errors))

def reports_errors(func: Callable[P, T]) -> Callable[P, T | str]:
    """Turn invalid requests and bridge failures into the "Error: ..." strings that the tools return."""
    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> T | str:
        try:
            return func(*args, **kwargs)
        except (ValueError, RuntimeError, OSError, http.client.HTTPException, PhueException) as e:
            logger.error(f"{func.__name__} failed: {e}")
            return f"Error: {e}"
    return wrapper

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
        try:
            # Without a username, phue registers with the bridge right here.
            bridge = Bridge(bridge_ip, username=bridge_username)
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

    info = fetch_light_info(bridge)
    logger.info(f"Connected to bridge at {bridge.ip} with {len(info)} lights")
    return bridge, info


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

# --- Tools ---
#
# Both servers expose these, using the docstrings as the descriptions the model sees.

def find_light(info: dict, light_id: int) -> dict[str, Any]:
    if str(light_id) not in info:
        raise ValueError(f"Light {light_id} not found.")
    return info[str(light_id)]

def find_group(bridge: Bridge, group_id: int) -> dict[str, Any]:
    # Group 0 is the bridge's built-in "all lights" group, which it leaves out of the list.
    if group_id != 0 and str(group_id) not in bridge.get_group():
        raise ValueError(f"Group {group_id} not found.")
    return bridge.get_group(group_id)

def get_lights_impl(bridge: Bridge, info: dict) -> dict[str, Any]:
    """List all lights and groups (rooms, zones) with their IDs, and each light's current state.
    Brightness is a percentage and temperature is in kelvin."""
    return {
        "lights": {lid: summarize_light(light) for lid, light in info.items()},
        "groups": {gid: {"name": group["name"], "type": group["type"],
                         "lights": [int(lid) for lid in group["lights"]]}
                   for gid, group in bridge.get_group().items()},
    }

@reports_errors
def set_light_impl(bridge: Bridge, info: dict, light_id: int, on: bool | None = None,
                   brightness: int | None = None, temperature: int | None = None,
                   rgb: list[int] | None = None, effect: str | None = None) -> str:
    """Change one light. Pass only what should change. Setting a brightness, color or effect
    also turns the light on.

    brightness: 1-100 percent
    temperature: white, from 2000 (warm) to 6500 (cool) kelvin
    rgb: a color as [red, green, blue], each 0-255, instead of temperature
    effect: one of the light's supported_effects, or "none" to stop the running one
    """
    # Validate everything first so a bad value can't leave the change half applied.
    light = find_light(info, light_id)
    state, changes = requested_state(on, brightness, temperature, rgb)
    if "xy" in state and "xy" not in light["state"]:
        raise ValueError(f"Light {light_id} does not support color.")
    if "ct" in state and "ct" not in light["state"]:
        raise ValueError(f"Light {light_id} does not support color temperature.")
    if effect is not None:
        supported = light.get("supported_effects", [])
        if not supported:
            raise ValueError(f"Light {light_id} does not support effects.")
        if effect not in ("none", *supported):
            raise ValueError(f"Light {light_id} does not support effect '{effect}'. "
                             f"Supported: {', '.join(supported)}, or none to stop.")
        if on is False and effect != "none":
            raise ValueError("Other settings can't be combined with on=false.")
        changes.append(f"effect {effect}")
    if not changes:
        raise ValueError("Nothing to change. Pass at least one setting.")

    if effect == "none":
        apply_effect(bridge, light_id, effect, supported)
    if state:
        # One request, so "on" and the rest can't be split.
        check_v1_response(bridge.set_light(light_id, {"on": True, **state}))
    if effect is not None and effect != "none":
        apply_effect(bridge, light_id, effect, supported)
    return f"Light {light_id} ({light['name']}): {', '.join(changes)}."

@reports_errors
def set_group_impl(bridge: Bridge, group_id: int, on: bool | None = None,
                   brightness: int | None = None, temperature: int | None = None,
                   rgb: list[int] | None = None) -> str:
    """Change all lights in a group, or every light with group 0. Pass only what should change.
    Lights that are off stay off, unless the whole group is off or on is true. Effects are set
    per light, with set_light.

    brightness: 1-100 percent
    temperature: white, from 2000 (warm) to 6500 (cool) kelvin
    rgb: a color as [red, green, blue], each 0-255, instead of temperature
    """
    state, changes = requested_state(on, brightness, temperature, rgb)
    if not changes:
        raise ValueError("Nothing to change. Pass at least one setting.")
    group = find_group(bridge, group_id)
    if on is None and not group["state"]["any_on"]:
        state["on"] = True
    check_v1_response(bridge.set_group(group_id, state))
    return f"Group {group_id} ({group['name']}): {', '.join(changes)}."

def scenes_by_group(bridge: Bridge) -> dict[str, dict[str, str]]:
    """Map each group ID to its scenes, as {name: scene ID}."""
    result: dict[str, dict[str, str]] = {}
    for scene_id, scene in bridge.get_scene().items():
        # Apps mark the scenes they create for their own use as recyclable. Scenes that
        # belong to no group are applied through group 0.
        if not scene.get("recycle"):
            result.setdefault(scene.get("group", "0"), {})[scene["name"]] = scene_id
    return result

@reports_errors
def get_scenes_impl(bridge: Bridge) -> dict[str, Any]:
    """List the scene names saved for each group."""
    groups = bridge.get_group()
    return {gid: {"name": groups[gid]["name"] if gid in groups else "All lights", "scenes": list(scenes)}
            for gid, scenes in scenes_by_group(bridge).items()}

@reports_errors
def set_scene_impl(bridge: Bridge, group_id: int, scene: str) -> str:
    """Apply one of a group's scenes by name."""
    group = find_group(bridge, group_id)
    scenes = scenes_by_group(bridge).get(str(group_id), {})
    if not scenes:
        raise ValueError(f"Group {group_id} has no scenes.")
    for name, scene_id in scenes.items():
        if name.strip().lower() == scene.strip().lower():
            check_v1_response(bridge.set_group(group_id, {"scene": scene_id}))
            return f"Group {group_id} ({group['name']}): scene {name}."
    raise ValueError(f"Group {group_id} has no scene '{scene}'. Available: {', '.join(scenes)}.")

@reports_errors
def create_group_impl(bridge: Bridge, info: dict, name: str, light_ids: list[int]) -> str:
    """Save a new group of lights on the bridge."""
    for light_id in light_ids:
        find_light(info, light_id)
    response = bridge.create_group(name, [str(light_id) for light_id in light_ids])
    check_v1_response([response])
    group_id = response[0]["success"]["id"].split("/")[-1]
    return f"Group {group_id} ({name}): created."

@reports_errors
def alert_light_impl(bridge: Bridge, info: dict, light_id: int) -> str:
    """Flash a light briefly, e.g. to show which one it is."""
    light = find_light(info, light_id)
    check_v1_response(bridge.set_light(light_id, {"alert": "select"}))
    return f"Light {light_id} ({light['name']}): flashed."
