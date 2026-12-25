
import contextlib
from typing import Annotated

from fastapi import FastAPI, Depends, HTTPException, Request
import uvicorn
import hue_lib

@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    ctx = await hue_lib.connect_to_bridge()
    yield {"hue_context": ctx}
    # Shutdown
    pass

app = FastAPI(title="Philips Hue OpenAPI Server", lifespan=lifespan)

# --- Dependencies ---

def get_hue_context(request: Request) -> hue_lib.HueContext:
    return request.state.hue_context

def get_bridge_dep(request: Request):
    return request.state.hue_context.bridge

def get_info_dep(request: Request):
    return request.state.hue_context.light_info

def get_live_info_dep(request: Request):
    """Re-read the lights so reads reflect changes made by the Hue app, switches, etc."""
    ctx = request.state.hue_context
    try:
        hue_lib.refresh_lights_impl(ctx.bridge, ctx)
    except Exception as e:
        raise HTTPException(503, detail=hue_lib.unavailable_message(str(e))) from e
    return ctx.light_info

BridgeDep = Annotated[hue_lib.Bridge, Depends(get_bridge_dep)]
InfoDep = Annotated[dict, Depends(get_info_dep)]
LiveInfoDep = Annotated[dict, Depends(get_live_info_dep)]
CtxDep = Annotated[hue_lib.HueContext, Depends(get_hue_context)]

# --- Endpoints ---

@app.get("/lights")
def get_all_lights(info: LiveInfoDep):
    """Get information about all lights connected to the Hue bridge, including the
    running effect and the supported_effects that set_light_effect accepts for each.
    Brightness is a percentage."""
    return hue_lib.get_all_lights_impl(info)

@app.get("/lights/{light_id}")
def get_light(light_id: int, info: LiveInfoDep):
    """Get detailed information about a specific light. Brightness is a percentage."""
    return hue_lib.get_light_impl(light_id, info)

@app.get("/groups")
def get_all_groups(bridge: BridgeDep):
    return hue_lib.get_all_groups_impl(bridge)

@app.get("/groups/{group_id}")
def get_group(group_id: int, bridge: BridgeDep):
    """Get information about a specific light group. Brightness is a percentage."""
    return hue_lib.get_group_impl(group_id, bridge)

@app.get("/scenes")
def get_all_scenes(bridge: BridgeDep):
    return hue_lib.get_all_scenes_impl(bridge)

@app.get("/lights/search/{name}")
def find_light_by_name(name: str, info: LiveInfoDep):
    return hue_lib.find_light_by_name_impl(name, info)

@app.post("/lights/{light_id}/on")
def turn_on_light(light_id: int, bridge: BridgeDep, info: InfoDep):
    return hue_lib.turn_on_light_impl(light_id, bridge, info)

@app.post("/lights/{light_id}/off")
def turn_off_light(light_id: int, bridge: BridgeDep, info: InfoDep):
    return hue_lib.turn_off_light_impl(light_id, bridge, info)

@app.post("/lights/{light_id}/brightness")
def set_brightness(light_id: int, brightness: int, bridge: BridgeDep, info: InfoDep):
    """Set the brightness of a light (1-100%)."""
    return hue_lib.set_brightness_impl(light_id, brightness, bridge, info)

@app.post("/lights/{light_id}/color/rgb")
def set_color_rgb(light_id: int, red: int, green: int, blue: int, bridge: BridgeDep, info: InfoDep):
    return hue_lib.set_color_rgb_impl(light_id, red, green, blue, bridge, info)

@app.post("/lights/{light_id}/color/temperature")
def set_color_temperature(light_id: int, temperature: int, bridge: BridgeDep, info: InfoDep):
    return hue_lib.set_color_temperature_impl(light_id, temperature, bridge, info)

@app.post("/lights/{light_id}/preset")
def set_color_preset(light_id: int, preset: str, bridge: BridgeDep, info: InfoDep):
    """Apply a color preset to a light: warm, cool, daylight, concentration, relax, reading,
    energize, red, green, blue, purple, or orange."""
    return hue_lib.set_color_preset_impl(light_id, preset, bridge, info)

@app.post("/lights/{light_id}/effect")
def set_light_effect(light_id: int, effect: str, bridge: BridgeDep, info: InfoDep):
    """Set a dynamic effect on a light, such as candle, fire, or colorloop.

    Effects vary by light: use a name from that light's supported_effects in
    get_all_lights, or "none" to stop the running effect.
    """
    return hue_lib.set_light_effect_impl(light_id, effect, bridge, info)

@app.post("/lights/{light_id}/alert")
def alert_light(light_id: int, bridge: BridgeDep, info: InfoDep):
    return hue_lib.alert_light_impl(light_id, bridge, info)

@app.post("/groups/{group_id}/on")
def turn_on_group(group_id: int, bridge: BridgeDep):
    return hue_lib.turn_on_group_impl(group_id, bridge)

@app.post("/groups/{group_id}/off")
def turn_off_group(group_id: int, bridge: BridgeDep):
    return hue_lib.turn_off_group_impl(group_id, bridge)

@app.post("/groups/{group_id}/brightness")
def set_group_brightness(group_id: int, brightness: int, bridge: BridgeDep):
    """Set the brightness of all lights in a group (1-100%)."""
    return hue_lib.set_group_brightness_impl(group_id, brightness, bridge)

@app.post("/groups/{group_id}/color/rgb")
def set_group_color_rgb(group_id: int, red: int, green: int, blue: int, bridge: BridgeDep):
    return hue_lib.set_group_color_rgb_impl(group_id, red, green, blue, bridge)

@app.post("/groups/{group_id}/color/temperature")
def set_group_color_temperature(group_id: int, temperature: int, bridge: BridgeDep):
    return hue_lib.set_group_color_temperature_impl(group_id, temperature, bridge)

@app.post("/groups/{group_id}/preset")
def set_group_color_preset(group_id: int, preset: str, bridge: BridgeDep):
    """Apply a color preset to a group: warm, cool, daylight, concentration, relax, reading,
    energize, red, green, blue, purple, or orange."""
    return hue_lib.set_group_color_preset_impl(group_id, preset, bridge)

@app.post("/groups/{group_id}/scene/{scene_id}")
def set_scene(group_id: int, scene_id: str, bridge: BridgeDep):
    return hue_lib.set_scene_impl(group_id, scene_id, bridge)

@app.post("/groups/create")
def create_group(name: str, light_ids: list[int], bridge: BridgeDep, info: InfoDep):
    return hue_lib.create_group_impl(name, light_ids, bridge, info)

@app.post("/groups/{group_id}/quick_scene")
def quick_scene(
    group_id: int,
    name: str,
    bridge: BridgeDep,
    info: InfoDep,
    rgb: list[int] | None = None,
    temperature: int | None = None,
    brightness: int | None = None,
):
    """Turn on a group with the given brightness (1-100%) and either rgb or temperature (2000-6500K).

    The name is only a label; nothing is saved on the bridge.
    """
    return hue_lib.quick_scene_impl(name, bridge, info, rgb, temperature, brightness, group_id)

@app.post("/system/refresh")
def refresh_lights(bridge: BridgeDep, ctx: CtxDep):
    return hue_lib.refresh_lights_impl(bridge, ctx)

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
