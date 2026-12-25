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
from inspect import getdoc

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
    hue_ctx.light_info = hue_lib.fetch_light_info(hue_ctx.bridge)
    return hue_ctx.light_info

def to_text(result: dict | str) -> str:
    """Format a result compactly, since the model pays for every character."""
    if isinstance(result, str):
        return result
    return json.dumps(result, separators=(",", ":"), ensure_ascii=False)

# --- Tools ---

@mcp.tool(description=getdoc(hue_lib.get_lights_impl))
def get_lights(ctx: Context) -> str:
    bridge, _ = get_bridge_ctx(ctx)
    return to_text(hue_lib.get_lights_impl(bridge, get_live_info(ctx)))

@mcp.tool(description=getdoc(hue_lib.set_light_impl))
def set_light(light_id: int, ctx: Context, on: bool | None = None, brightness: int | None = None,
              temperature: int | None = None, rgb: list[int] | None = None,
              effect: str | None = None) -> str:
    bridge, info = get_bridge_ctx(ctx)
    return hue_lib.set_light_impl(bridge, info, light_id, on, brightness, temperature, rgb, effect)

@mcp.tool(description=getdoc(hue_lib.set_group_impl))
def set_group(group_id: int, ctx: Context, on: bool | None = None, brightness: int | None = None,
              temperature: int | None = None, rgb: list[int] | None = None) -> str:
    bridge, _ = get_bridge_ctx(ctx)
    return hue_lib.set_group_impl(bridge, group_id, on, brightness, temperature, rgb)

@mcp.tool(description=getdoc(hue_lib.get_scenes_impl))
def get_scenes(ctx: Context) -> str:
    bridge, _ = get_bridge_ctx(ctx)
    return to_text(hue_lib.get_scenes_impl(bridge))

@mcp.tool(description=getdoc(hue_lib.set_scene_impl))
def set_scene(group_id: int, scene: str, ctx: Context) -> str:
    bridge, _ = get_bridge_ctx(ctx)
    return hue_lib.set_scene_impl(bridge, group_id, scene)

@mcp.tool(description=getdoc(hue_lib.create_group_impl))
def create_group(name: str, light_ids: list[int], ctx: Context) -> str:
    bridge, info = get_bridge_ctx(ctx)
    return hue_lib.create_group_impl(bridge, info, name, light_ids)

@mcp.tool(description=getdoc(hue_lib.alert_light_impl))
def alert_light(light_id: int, ctx: Context) -> str:
    bridge, info = get_bridge_ctx(ctx)
    return hue_lib.alert_light_impl(bridge, info, light_id)

# --- Prompts ---

@mcp.prompt()
def control_lights() -> str:
    """A prompt for controlling lights with natural language."""
    return """
You are connected to a Philips Hue lighting system. I want to control my lights using natural language.
Please help me interpret my requests and use the appropriate tools to control my lighting.

First, if needed, retrieve information about my lights using the get_lights tool.
Then, use the appropriate tools to control the lights based on my request.

For example:
- Turn on or off specific lights or groups
- Change brightness or color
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
- Using saved scenes or creating custom settings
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
