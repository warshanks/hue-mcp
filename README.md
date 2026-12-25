# hue-mcp

Control your Philips Hue lights by talking to Claude, or any other AI assistant that supports
[MCP](https://modelcontextprotocol.io).

> "Dim the bedroom to 30% and make it warm."
>
> "Put the lightstrip on the candle effect."
>
> "Set the living room to Arctic aurora."
>
> "Which light is number 4? Flash it for me."

It gives the assistant seven tools and keeps their descriptions and results short, because those
take up space in every conversation. It talks to your bridge over your own network, so there's no
Hue account to link.

## Setup

You need a Hue bridge on the same network as your computer, and
[uv](https://docs.astral.sh/uv/getting-started/installation/).

### 1. Pair with your bridge

Run this in a terminal, then press the round button on top of the bridge within 30 seconds:

```bash
uvx --from git+https://github.com/warshanks/hue-mcp hue-mcp
```

When it says `Connected to bridge`, press Ctrl+C. You only need to do this once per bridge.

### 2. Add it to your assistant

**Claude Code**

```bash
claude mcp add hue -- uvx --from git+https://github.com/warshanks/hue-mcp hue-mcp
```

**Claude Desktop and most other apps** take a config like this one. In Claude Desktop it's under
Settings > Developer > Edit Config.

```json
{
  "mcpServers": {
    "hue": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/warshanks/hue-mcp", "hue-mcp"]
    }
  }
}
```

Restart the app afterwards. If it can't find `uvx`, use the full path that `which uvx` prints.

To update later, run the command from step 1 with `uvx --refresh`.

## Tools

| Tool | What it does |
|------|--------------|
| `get_lights` | Lists every light and group, with each light's state and the effects it supports |
| `set_light` | Changes a light: on/off, brightness, white temperature, color, effect |
| `set_group` | Changes a room, zone or other group: on/off, brightness, white temperature, color |
| `get_scenes` | Lists the scenes saved for each group |
| `set_scene` | Applies one of a group's scenes by name |
| `create_group` | Saves a new group of lights on the bridge |
| `alert_light` | Flashes a light so you can tell which one it is |

There are also two prompts, `control_lights` and `create_mood`, for apps that support them.

Some behavior worth knowing:

- Brightness is 1-100%, white temperature is 2000-6500 K, and colors are RGB. Lights report their
  state in the same units.
- Changing a group leaves lights that are off alone, unless the whole group is off.
- Group 0 is every light in the home.
- Effects depend on the light. A recent color light offers candle, fire, prism, sparkle, opal,
  glisten and colorloop. All but colorloop need a bridge with the v2 API, which the original round
  bridge doesn't have.
- Scenes that apps created for their own use are hidden.

## REST server

The same tools are available as a REST API, for clients such as Open WebUI that use OpenAPI tool
servers:

```bash
uvx --from git+https://github.com/warshanks/hue-mcp hue-mcp-api
```

It listens on port 8000, with interactive docs at `/docs`. Use `--port` to change the port.

> [!WARNING]
> There is no password, and by default anyone on your network can use it. Add `--host 127.0.0.1` to
> accept connections only from the same computer.

The MCP server can also run over HTTP instead of stdio, with `hue-mcp --sse`. It listens on
`127.0.0.1:8080` unless you pass `--host` or `--port`.

## More than one home

Pair with each bridge once. The server remembers them all in `~/.hue-mcp/config.json` and picks the
one on the network you're currently on. That file holds the keys to your bridges, so don't share it.

## Troubleshooting

**"No route to host" on a Mac.** The app that starts the server isn't allowed to reach your network.
Turn it on in System Settings > Privacy & Security > Local Network.

**The bridge isn't found.** The server looks bridges up through Philips' discovery service
(`discovery.meethue.com`), which sometimes comes back empty. Find the address in the Hue app's bridge
settings, put it in `~/.hue-mcp/config.json`, and pair again:

```json
{ "bridges": [{ "bridge_ip": "192.168.1.100" }] }
```

**It stopped connecting after working before.** The bridge's address has probably changed. Update
`bridge_ip` in the same file and leave the rest as it is. Reserving an address for the bridge in your
router's settings stops it from happening again.

## Development

```bash
git clone https://github.com/warshanks/hue-mcp.git
cd hue-mcp
uv run hue_server.py    # run your copy

uv run pytest
uv run ruff check
uv run mypy
```

| File | Contents |
|------|----------|
| `hue_lib.py` | Bridge connection and the tools themselves |
| `hue_server.py` | MCP server |
| `hue_api.py` | REST server |

The docstrings of the `*_impl` functions in `hue_lib.py` are the descriptions the model sees, in both
servers. The tests use a simulated bridge, so they never touch your lights.

It has been used with a second-generation bridge (BSB002) and a Lightstrip Plus (LST002). Other
models should work, but haven't been tried.

## Credits

This began as a fork of [ThomasRohde/hue-mcp](https://github.com/ThomasRohde/hue-mcp) by Thomas Rohde,
with stdio support by Thomas Llobregat, and has since been mostly rewritten. It uses
[phue](https://github.com/studioimaginaire/phue) to talk to the bridge.

[MIT license](LICENSE). Not affiliated with Philips or Signify.
