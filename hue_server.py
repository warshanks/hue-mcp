"""
Philips Hue Controller MCP Server

A Model Context Protocol (MCP) server that provides a comprehensive interface to control
Philips Hue smart lighting systems. This server enables AI assistants like Claude to
interact with your Hue lights using natural language.

See hue_lib.py for core logic.
"""

import json
import logging
import sys
from contextlib import asynccontextmanager

from mcp.server.fastmcp import Context, FastMCP
import uvicorn
from starlette.responses import JSONResponse

import hue_lib

# Configure logging
logging.basicConfig(level=logging.INFO,
                   format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger("hue-mcp")

# --- Server Context Setup ---

@asynccontextmanager
async def hue_lifespan(server: FastMCP):
    """Manage connection to Hue Bridge.

    Fail fast and loudly. Starting degraded and retrying on first use would defer the
    error to a tool call, which means paying for a model round-trip before learning
    the bridge is unreachable. Dying here surfaces the server as failed in the host
    app immediately, at no cost.
    """
    try:
        ctx = await hue_lib.connect_to_bridge()
    except Exception as e:
        logger.error(hue_lib.unavailable_message(str(e)))
        raise
    yield ctx

# Create MCP server
mcp = FastMCP(
    "Philips Hue Controller",
    lifespan=hue_lifespan,
    dependencies=["phue"]
)

# --- Utility Functions ---

def get_bridge_ctx(ctx: Context) -> tuple[hue_lib.Bridge, dict]:
    """Get the Hue bridge and light info from the request context."""
    hue_ctx: hue_lib.HueContext = ctx.request_context.lifespan_context
    return hue_ctx.bridge, hue_ctx.light_info

def get_live_info(ctx: Context) -> dict:
    """Re-read the lights so reads reflect changes made by the Hue app, switches, etc."""
    hue_ctx: hue_lib.HueContext = ctx.request_context.lifespan_context
    hue_lib.refresh_lights_impl(hue_ctx.bridge, hue_ctx)
    return hue_ctx.light_info

def to_json(data) -> str:
    """Readably format JSON."""
    return json.dumps(data, indent=2)

# --- Tools ---

@mcp.tool()
def get_all_lights(ctx: Context) -> str:
    """Get information about all lights connected to the Hue bridge, including the
    running effect and the supported_effects that set_light_effect accepts for each.
    Brightness is a percentage."""
    result = hue_lib.get_all_lights_impl(get_live_info(ctx))
    return to_json(result)

@mcp.tool()
def get_light(light_id: int, ctx: Context) -> str:
    """Get detailed information about a specific light. Brightness is a percentage."""
    result = hue_lib.get_light_impl(light_id, get_live_info(ctx))
    return to_json(result) if isinstance(result, dict) else str(result)

@mcp.tool()
def get_all_groups(ctx: Context) -> str:
    """Get information about all light groups. Group 0, all lights, is not listed but always works."""
    bridge, _ = get_bridge_ctx(ctx)
    result = hue_lib.get_all_groups_impl(bridge)
    return to_json(result) if isinstance(result, dict) else str(result)

@mcp.tool()
def get_group(group_id: int, ctx: Context) -> str:
    """Get information about a specific light group. Brightness is a percentage."""
    bridge, _ = get_bridge_ctx(ctx)
    result = hue_lib.get_group_impl(group_id, bridge)
    return to_json(result) if isinstance(result, dict) else str(result)

@mcp.tool()
def get_all_scenes(ctx: Context) -> str:
    """Get information about all scenes."""
    bridge, _ = get_bridge_ctx(ctx)
    result = hue_lib.get_all_scenes_impl(bridge)
    return to_json(result) if isinstance(result, dict) else str(result)

@mcp.tool()
def turn_on_light(light_id: int, ctx: Context) -> str:
    """Turn on a specific light by ID."""
    bridge, info = get_bridge_ctx(ctx)
    return hue_lib.turn_on_light_impl(light_id, bridge, info)

@mcp.tool()
def turn_off_light(light_id: int, ctx: Context) -> str:
    """Turn off a specific light by ID."""
    bridge, info = get_bridge_ctx(ctx)
    return hue_lib.turn_off_light_impl(light_id, bridge, info)

@mcp.tool()
def set_brightness(light_id: int, brightness: int, ctx: Context) -> str:
    """Set the brightness of a light (1-100%)."""
    bridge, info = get_bridge_ctx(ctx)
    return hue_lib.set_brightness_impl(light_id, brightness, bridge, info)

@mcp.tool()
def set_color_rgb(light_id: int, red: int, green: int, blue: int, ctx: Context) -> str:
    """Set light color using RGB values (0-255)."""
    bridge, info = get_bridge_ctx(ctx)
    return hue_lib.set_color_rgb_impl(light_id, red, green, blue, bridge, info)

@mcp.tool()
def set_color_temperature(light_id: int, temperature: int, ctx: Context) -> str:
    """Set the color temperature of a light (2000-6500K)."""
    bridge, info = get_bridge_ctx(ctx)
    return hue_lib.set_color_temperature_impl(light_id, temperature, bridge, info)

@mcp.tool()
def turn_on_group(group_id: int, ctx: Context) -> str:
    """Turn on all lights in a specific group."""
    bridge, _ = get_bridge_ctx(ctx)
    return hue_lib.turn_on_group_impl(group_id, bridge)

@mcp.tool()
def turn_off_group(group_id: int, ctx: Context) -> str:
    """Turn off all lights in a specific group."""
    bridge, _ = get_bridge_ctx(ctx)
    return hue_lib.turn_off_group_impl(group_id, bridge)

@mcp.tool()
def set_group_brightness(group_id: int, brightness: int, ctx: Context) -> str:
    """Set the brightness of all lights in a group (1-100%)."""
    bridge, _ = get_bridge_ctx(ctx)
    return hue_lib.set_group_brightness_impl(group_id, brightness, bridge)

@mcp.tool()
def set_group_color_rgb(group_id: int, red: int, green: int, blue: int, ctx: Context) -> str:
    """Set color for all lights in a group using RGB values."""
    bridge, _ = get_bridge_ctx(ctx)
    return hue_lib.set_group_color_rgb_impl(group_id, red, green, blue, bridge)

@mcp.tool()
def set_group_color_temperature(group_id: int, temperature: int, ctx: Context) -> str:
    """Set the color temperature of a group (2000-6500K)."""
    bridge, _ = get_bridge_ctx(ctx)
    return hue_lib.set_group_color_temperature_impl(group_id, temperature, bridge)

@mcp.tool()
def set_scene(group_id: int, scene_id: str, ctx: Context) -> str:
    """Apply a scene to a group."""
    bridge, _ = get_bridge_ctx(ctx)
    return hue_lib.set_scene_impl(group_id, scene_id, bridge)

@mcp.tool()
def find_light_by_name(name: str, ctx: Context) -> str:
    """Find lights by searching their names."""
    result = hue_lib.find_light_by_name_impl(name, get_live_info(ctx))
    return to_json(result) if isinstance(result, dict) else str(result)

@mcp.tool()
def create_group(name: str, light_ids: list[int], ctx: Context) -> str:
    """Create a new group of lights."""
    bridge, info = get_bridge_ctx(ctx)
    return hue_lib.create_group_impl(name, light_ids, bridge, info)

@mcp.tool()
def quick_scene(name: str, ctx: Context, rgb: list[int] | None = None, temperature: int | None = None, brightness: int | None = None, group_id: int = 0) -> str:
    """Turn on a group with the given brightness (1-100%) and either rgb or temperature (2000-6500K).

    Applies to all lights (group 0) unless group_id is given. The name is only a label;
    nothing is saved on the bridge.
    """
    bridge, info = get_bridge_ctx(ctx)
    return hue_lib.quick_scene_impl(name, bridge, info, rgb, temperature, brightness, group_id)

@mcp.tool()
def refresh_lights(ctx: Context) -> str:
    """Refresh the light list, e.g. after adding a light. Reading lights also does this."""
    bridge, _ = get_bridge_ctx(ctx)
    hue_ctx = ctx.request_context.lifespan_context
    return hue_lib.refresh_lights_impl(bridge, hue_ctx)

@mcp.tool()
def set_color_preset(light_id: int, preset: str, ctx: Context) -> str:
    """Apply a color preset to a light: warm, cool, daylight, concentration, relax, reading,
    energize, red, green, blue, purple, or orange."""
    bridge, info = get_bridge_ctx(ctx)
    return hue_lib.set_color_preset_impl(light_id, preset, bridge, info)

@mcp.tool()
def set_group_color_preset(group_id: int, preset: str, ctx: Context) -> str:
    """Apply a color preset to a group: warm, cool, daylight, concentration, relax, reading,
    energize, red, green, blue, purple, or orange."""
    bridge, _ = get_bridge_ctx(ctx)
    return hue_lib.set_group_color_preset_impl(group_id, preset, bridge)

@mcp.tool()
def alert_light(light_id: int, ctx: Context) -> str:
    """Make a light flash briefly."""
    bridge, info = get_bridge_ctx(ctx)
    return hue_lib.alert_light_impl(light_id, bridge, info)

@mcp.tool()
def set_light_effect(light_id: int, effect: str, ctx: Context) -> str:
    """Set a dynamic effect on a light, such as candle, fire, or colorloop.

    Effects vary by light: use a name from that light's supported_effects in
    get_all_lights, or "none" to stop the running effect.
    """
    bridge, info = get_bridge_ctx(ctx)
    return hue_lib.set_light_effect_impl(light_id, effect, bridge, info)

# --- Prompts ---

@mcp.prompt()
def control_lights() -> str:
    """A prompt for controlling lights with natural language."""
    return """
You are connected to a Philips Hue lighting system. I want to control my lights using natural language.
Please help me interpret my requests and use the appropriate tools to control my lighting.

First, if needed, retrieve information about my lights using the get_all_lights and get_all_groups tools.
Then, use the appropriate tools to control the lights based on my request.

For example:
- Turn on or off specific lights or groups
- Change brightness or color
- Apply presets for different activities
- Set scenes or effects

Please confirm each action you take and provide feedback on the results.
"""

@mcp.prompt()
def create_mood() -> str:
    return """
You are connected to my Philips Hue lighting system. I want to create mood lighting for a specific activity
or atmosphere. Please help me set up the perfect lighting environment.

First, gather information about my available lights and groups.
Then, suggest and implement a lighting setup based on my mood or activity request.

Consider:
- Appropriate brightness levels for the activity
- Color temperature or colors that match the mood
- Using preset scenes or creating custom settings
- Grouping lights appropriately

After implementing, summarize what you've done and ask if I'd like to make adjustments.
"""

@mcp.prompt()
def light_schedule() -> str:
    return """
I'd like to understand how to set up scheduled lighting with my Philips Hue system.
Please explain the options available for scheduling automatic lighting changes,
including:

- Whether scheduling is handled through the Hue app rather than this interface
- The types of schedules I can create (time-based, sunrise/sunset, etc.)
- How to create routines or scenes that can be scheduled
- Any limitations I should be aware of

After explaining the scheduling capabilities, suggest some useful lighting schedules
for typical home use.
"""

# --- Main Function ---

if __name__ == "__main__":
    import argparse
    import uvicorn

    parser = argparse.ArgumentParser(description="Philips Hue MCP Server")
    parser.add_argument("--port", type=int, default=8080, help="Port to run the server on")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Host to bind the server to")
    parser.add_argument("--log-level", type=str, default="info",
                        choices=["debug", "info", "warning", "error", "critical"],
                        help="Logging level")
    parser.add_argument("--sse", action="store_true",
                        help="Run server using SSE transport instead of stdio (default: stdio)")
    args = parser.parse_args()

    # Set up logging level
    log_level = getattr(logging, args.log_level.upper())
    logging.getLogger("hue-mcp").setLevel(log_level)
    logging.getLogger("hue-lib").setLevel(log_level)

    if args.sse:
        print(f"Starting Philips Hue MCP Server on {args.host}:{args.port}")
        print("Press Ctrl+C to stop the server")

        # Get the underlying Starlette app
        app = mcp.sse_app()

        async def handle_probe(request):
            return JSONResponse({"status": "ok", "message": "MCP Server Running"})

        # Allow POST checks on the SSE endpoint and root
        app.add_route("/sse", handle_probe, methods=["POST"])
        app.add_route("/", handle_probe, methods=["POST", "GET"])

        uvicorn.run(
            app,
            host=args.host,
            port=args.port,
            log_level=args.log_level
        )
    else:
        # stdout carries the MCP protocol in this mode, so keep messages off it.
        print("Starting Philips Hue MCP Server in stdio mode", file=sys.stderr)
        print("Press Ctrl+C to stop the server", file=sys.stderr)

        try:
            mcp.run(transport='stdio')
        except KeyboardInterrupt:
            print("\nServer stopped.", file=sys.stderr)
            logging.shutdown()
            sys.exit(0)
        except Exception as e:
            logger.error(f"Server error: {e}")
            sys.exit(1)
