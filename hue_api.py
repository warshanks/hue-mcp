
"""REST (OpenAPI) server with the same tools as hue_server.py, for clients such as Open WebUI."""

import argparse
import contextlib
from collections.abc import AsyncIterator
from inspect import getdoc
from typing import Annotated, Any

import uvicorn
from fastapi import Body, Depends, FastAPI, HTTPException, Request

import hue_lib


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[dict[str, hue_lib.HueContext]]:
    yield {"hue_context": await hue_lib.connect_to_bridge()}

app = FastAPI(
    title="Philips Hue OpenAPI Server",
    lifespan=lifespan,
    # Clients use the operation ID as the tool name, so keep it to the function's name.
    generate_unique_id_function=lambda route: route.name,
)

# --- Dependencies ---

def get_bridge_dep(request: Request) -> hue_lib.Bridge:
    return request.state.hue_context.bridge

def get_info_dep(request: Request) -> dict[str, Any]:
    info: dict[str, Any] = request.state.hue_context.light_info
    return info

def get_live_info_dep(request: Request) -> dict[str, Any]:
    """Re-read the lights so reads reflect changes made by the Hue app, switches, etc."""
    ctx: hue_lib.HueContext = request.state.hue_context
    try:
        ctx.light_info = hue_lib.fetch_light_info(ctx.bridge)
    except Exception as e:
        raise HTTPException(503, detail=hue_lib.unavailable_message(str(e))) from e
    return ctx.light_info

BridgeDep = Annotated[hue_lib.Bridge, Depends(get_bridge_dep)]
InfoDep = Annotated[dict, Depends(get_info_dep)]
LiveInfoDep = Annotated[dict, Depends(get_live_info_dep)]

# --- Endpoints ---

@app.get("/lights", description=getdoc(hue_lib.get_lights_impl))
def get_lights(bridge: BridgeDep, info: LiveInfoDep) -> dict[str, Any]:
    return hue_lib.get_lights_impl(bridge, info)

@app.post("/lights/{light_id}", description=getdoc(hue_lib.set_light_impl))
def set_light(
    light_id: int,
    bridge: BridgeDep,
    info: InfoDep,
    on: Annotated[bool | None, Body()] = None,
    brightness: Annotated[int | None, Body()] = None,
    temperature: Annotated[int | None, Body()] = None,
    rgb: Annotated[list[int] | None, Body()] = None,
    effect: Annotated[str | None, Body()] = None,
) -> str:
    return hue_lib.set_light_impl(bridge, info, light_id, on, brightness, temperature, rgb, effect)

@app.post("/lights/{light_id}/alert", description=getdoc(hue_lib.alert_light_impl))
def alert_light(light_id: int, bridge: BridgeDep, info: InfoDep) -> str:
    return hue_lib.alert_light_impl(bridge, info, light_id)

@app.post("/groups", description=getdoc(hue_lib.create_group_impl))
def create_group(
    name: Annotated[str, Body()],
    light_ids: Annotated[list[int], Body()],
    bridge: BridgeDep,
    info: InfoDep,
) -> str:
    return hue_lib.create_group_impl(bridge, info, name, light_ids)

@app.post("/groups/{group_id}", description=getdoc(hue_lib.set_group_impl))
def set_group(
    group_id: int,
    bridge: BridgeDep,
    on: Annotated[bool | None, Body()] = None,
    brightness: Annotated[int | None, Body()] = None,
    temperature: Annotated[int | None, Body()] = None,
    rgb: Annotated[list[int] | None, Body()] = None,
) -> str:
    return hue_lib.set_group_impl(bridge, group_id, on, brightness, temperature, rgb)

@app.get("/scenes", description=getdoc(hue_lib.get_scenes_impl))
def get_scenes(bridge: BridgeDep) -> dict[str, Any] | str:
    return hue_lib.get_scenes_impl(bridge)

@app.post("/groups/{group_id}/scene", description=getdoc(hue_lib.set_scene_impl))
def set_scene(group_id: int, scene: Annotated[str, Body(embed=True)], bridge: BridgeDep) -> str:
    return hue_lib.set_scene_impl(bridge, group_id, scene)

# --- Main Function ---

def main() -> None:
    parser = argparse.ArgumentParser(description="Philips Hue REST server")
    parser.add_argument("--host", default="0.0.0.0", help="address to listen on")
    parser.add_argument("--port", type=int, default=8000, help="port to listen on")
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port)

if __name__ == "__main__":
    main()
