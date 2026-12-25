# Changelog

## 1.0.0 - 2026-12-24

The first version since this project split from
[ThomasRohde/hue-mcp](https://github.com/ThomasRohde/hue-mcp). Changes are relative to its 0.3.0,
whose own changelog covers everything earlier.

### Added

- Effects from the Hue v2 API (candle, fire, prism, sparkle, opal, glisten). Each light lists the ones it supports
- REST server with the same tools, `hue-mcp-api`
- Support for several bridges, chosen by the network you're on
- `hue-mcp` command, so the server can be run with `uvx` without cloning the repository
- Reads show each light's current color, as RGB or kelvin

### Changed

- **Breaking:** 23 tools became 7. `set_light` and `set_group` take every setting at once, and `get_lights` returns lights and groups together
- **Breaking:** Brightness is a percentage (1-100) instead of 0-254. 0 is rejected, because it would leave the light on at its dimmest
- **Breaking:** The config file holds a list of bridges
- Scenes are listed and applied by name, without the ones apps create for their own use
- Results are compact, and leave out details that don't help control a light

### Removed

- Color presets, `quick_scene`, `find_light_by_name` and `refresh_lights`, which the remaining tools cover
- The `light_schedule` prompt, because the server can't schedule anything

### Fixed

- First-time pairing failed at once instead of waiting for the bridge's button to be pressed
- Tools reported success when the bridge rejected a change or couldn't be reached
- Reads returned the state from when the server started
- Changes failed on lights switched off since the server last read them
- The bridge's key was written to the logs on every start
- Startup messages could corrupt the MCP stream in stdio mode
- With `--sse`, the server never stopped once a client had connected
- Installing without the lockfile picked up mcp 2.x, which isn't supported
