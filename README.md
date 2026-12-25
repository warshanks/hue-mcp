# Philips Hue MCP Server

[![Python Version](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![MCP](https://img.shields.io/badge/MCP-Compatible-green.svg)](https://modelcontextprotocol.io)

A powerful Model Context Protocol (MCP) interface for controlling Philips Hue smart lighting systems. Enable AI assistants like Claude to control your lights using natural language.

Now supports **multiple homes/bridges** with automatic subnet detection!

## Table of Contents

- [Philips Hue MCP Server](#philips-hue-mcp-server)
  - [Table of Contents](#table-of-contents)
  - [Overview](#overview)
  - [Features](#features)
  - [Quick Start](#quick-start)
  - [Setup](#setup)
    - [Prerequisites](#prerequisites)
    - [Installation](#installation)
    - [First Run](#first-run)
  - [Using with Claude](#using-with-claude)
    - [Install in Claude Desktop](#install-in-claude-desktop)
    - [Manual Configuration](#manual-configuration)
    - [Test with MCP Inspector](#test-with-mcp-inspector)
  - [API Reference](#api-reference)
    - [Tools](#tools)
    - [Prompts](#prompts)
  - [Examples](#examples)
    - [Controlling Single Lights](#controlling-single-lights)
    - [Working with Groups](#working-with-groups)
    - [Applying Scenes](#applying-scenes)
  - [Advanced Options](#advanced-options)
    - [Multi-Bridge Support](#multi-bridge-support)
    - [Command Line Arguments](#command-line-arguments)
    - [Development Mode](#development-mode)
  - [Troubleshooting](#troubleshooting)
  - [How It Works](#how-it-works)
  - [Contributing](#contributing)
    - [Project Structure](#project-structure)
    - [Development](#development)
  - [License](#license)

## Overview

This server leverages the Model Context Protocol (MCP) to provide a seamless integration between AI assistants like Claude and your Philips Hue lighting system. With it, you can control your smart lights using natural language, access detailed lighting information, and create advanced lighting setups through a standardized AI-friendly interface.

## Features

- **Complete Light Control**: Turn on/off, adjust brightness, change colors, set color temperature
- **Comprehensive Group Management**: Control multiple lights together, create custom groups
- **Scene Handling**: Apply the scenes saved in the Hue app by name
- **Special Effects**: Discover and apply the dynamic effects each light supports, such as candle, fire, sparkle, and color loop
- **Multi-Home Support**: Automatically detects network changes and switches to the appropriate Hue Bridge configuration
- **Natural Language Control**: Specialized prompts for lighting control through conversation
- **Secure Local Integration**: Connects directly to your Hue bridge on your local network

## Quick Start

```bash
# Install dependencies using uv (recommended)
uv sync


# Install in Claude Desktop
uv run mcp install hue_server.py --name "Philips Hue"
```

Then in Claude, start with: "I'd like to control my Philips Hue lights. Can you show me which lights I have available?"

## Setup

### Prerequisites

- Python 3.10 or higher
- [uv](https://docs.astral.sh/uv/) package manager (recommended)
- A Philips Hue bridge on your local network
- Philips Hue lights paired with your bridge

### Installation

**Using uv (recommended):**

```bash
# Clone the repository
git clone https://github.com/warshanks/hue-mcp.git
cd hue-mcp

# Install dependencies and create virtual environment automatically
uv sync

# Activate the virtual environment (optional, uv run handles this automatically)
source .venv/bin/activate  # On Windows: .venv\Scripts\activate
```

**Using pip:**

```bash
# Clone the repository
git clone https://github.com/warshanks/hue-mcp.git
cd hue-mcp

# Create and activate a virtual environment
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install dependencies
pip install -e ".[dev]"
```

### First Run

1. Run the server locally to satisfy the bridge link requirement:

```bash
uv run python hue_server.py
```

2. When prompted, press the link button on your Hue bridge to authorize the connection
3. Your connection details will be saved in `~/.hue-mcp/config.json` for future use. The server supports multiple bridges and will automatically select the correct one based on your network subnet.

## Using with Claude

### Install in Claude Desktop

The easiest way to use this server with Claude Desktop:

```bash
# Install with default name
uv run mcp install hue_server.py

# Or with custom name
uv run mcp install hue_server.py --name "Philips Hue Controller"

# With environment variables if needed
uv run mcp install hue_server.py --name "Hue" -v DEBUG=1
```

### Manual Configuration

Alternatively, you can manually configure Claude Desktop by editing the configuration file:

**macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`

**Windows:** `%APPDATA%\Claude\claude_desktop_config.json`

Add the following configuration:

**macOS:**
```json
{
  "mcpServers": {
    "hue": {
      "command": "uv",
      "args": [
        "--directory",
        "/Users/username/Projects/hue-mcp",
        "run",
        "hue_server.py"
      ]
    }
  }
}
```

**Windows:**
```json
{
  "mcpServers": {
    "hue": {
      "command": "uv",
      "args": [
        "--directory",
        "c:\\Users\\username\\Projects\\hue-mcp",
        "run",
        "hue_server.py"
      ]
    }
  }
}
```

Replace `/Users/username/Projects/hue-mcp` (macOS) or `c:\\Users\\username\\Projects\\hue-mcp` (Windows) with the actual path to your cloned repository. The `--directory` flag ensures `uv` runs in the correct project directory and can find the dependencies defined in `pyproject.toml`.

After updating the configuration, restart Claude Desktop for the changes to take effect.



## API Reference

### Tools

| Tool | Description |
|------|-------------|
| `get_lights` | List all lights and groups, with each light's state and the effects it supports |
| `set_light` | Change a light: on/off, brightness (1-100%), color temperature (2000-6500K), RGB color, effect |
| `set_group` | Change a group the same way, except effects; group 0 is every light |
| `get_scenes` | List the scene names saved for each group |
| `set_scene` | Apply one of a group's scenes by name |
| `create_group` | Create a new light group |
| `alert_light` | Make a light flash briefly |

`hue_api.py` offers the same tools as REST endpoints; see `/docs` on that server.

### Prompts

| Prompt | Description |
|--------|-------------|
| `control_lights` | Natural language light control |
| `create_mood` | Setup mood lighting for activities |
| `light_schedule` | Learn about scheduling options |

## Examples

### Controlling Single Lights

```python
# Turn on a light
set_light(1, on=True)

# Set a light to 50% warm white
set_light(1, brightness=50, temperature=2700)

# Change a light color to purple
set_light(1, rgb=[128, 0, 128])

# Start a candle effect, then stop it
set_light(1, effect="candle")
set_light(1, effect="none")
```

### Working with Groups

```python
# Turn off all lights in living room (group 2)
set_group(2, on=False)

# Dim every light in the home
set_group(0, brightness=10)

# Create a new group
create_group("Bedroom", [3, 4, 5])
```

### Applying Scenes

```python
set_scene(2, "Relax")
```

## Advanced Options

### Multi-Bridge Support

This server handles multiple locations/bridges automatically.

1.  **Detection**: The server checks your local network IP and determines your subnet (e.g., `192.168.1`).
2.  **Selection**: It looks through `~/.hue-mcp/config.json` for a known bridge on that same subnet.
3.  **Connection**:
    *   If a matching bridge is found, it connects using the stored credentials.
    *   If no match is found, it attempts to discover a bridge on the current network.
    *   If a new bridge is discovered and linked, it is appended to the configuration.

This allows you to take your laptop between home, office, or other locations with Hue bridges without needing to manually reconfigure the server each time.

### Command Line Arguments

The server supports the following command line arguments when run directly:

```bash
# Run with stdio transport (default, for MCP clients)
python hue_server.py

# Run with custom host and port (HTTP/SSE mode)
python hue_server.py --sse --host 0.0.0.0 --port 8888

# Enable debug logging
python hue_server.py --log-level debug

# Show all available options
python hue_server.py --help
```

| Argument | Description | Default |
|----------|-------------|---------|
| `--host` | Host to bind the server to (SSE mode only) | `127.0.0.1` |
| `--port` | Port to run the server on (SSE mode only) | `8080` |
| `--log-level` | Logging level (debug, info, warning, error, critical) | `info` |
| `--sse` | Run server using SSE transport instead of stdio | `False` |

### Development Mode

When developing or testing:

```bash

# Or run directly with uv (stdio is default)
uv run python hue_server.py --log-level debug
```

## Troubleshooting

- **Bridge not found**: If automatic discovery doesn't work, you have two options:
  1. Set the `BRIDGE_IP_OVERRIDE` variable in `hue_lib.py` to your bridge's IP address, e.g. `"192.168.1.100"`.
  2. Manually create a config file in `~/.hue-mcp/config.json` with the following list format:
     ```json
     {
       "bridges": [
         {
           "bridge_ip": "192.168.1.100",
           "username": "your-bridge-username"
         }
       ]
     }
     ```

- **Connection issues**: Delete `~/.hue-mcp/config.json` and restart the server to trigger a fresh discovery and authentication process.
- **New light not found**: Ask for the list of lights. Reading it picks up lights added since the server started.
- **Groups or scenes not showing up**: Restart the bridge and server to sync all data.

## How It Works

This server connects to your Philips Hue bridge using the `phue` Python library and exposes functionality through the Model Context Protocol. When an AI like Claude connects:

1. The server identifies the correct bridge for your current network.
2. It authenticates using stored credentials (or asks you to press the Link Button on the bridge).
3. It exposes tools that Claude can use to read and control your lights.
4. It offers prompts that help Claude understand how to interact with your lights.

All communication with your Hue system happens locally within your network for security and privacy.

## Contributing

We are passionate about supporting contributors of all levels of experience and would love to see you get involved in the project. See the [contributing guide](CONTRIBUTING.md) to get started.

### Project Structure

```
hue-mcp/
├── hue_server.py       # MCP server
├── hue_api.py          # OpenAPI (REST) server with the same features
├── hue_lib.py          # Bridge connection and light control shared by both
├── pyproject.toml      # Project configuration and dependencies
├── README.md           # This file
├── CONTRIBUTING.md     # Contribution guidelines
├── CHANGELOG.md        # Version history
├── LICENSE             # MIT License
├── tests/              # Test suite
└── .venv/              # Virtual environment (created during setup)
```

### Development

```bash
# Install development dependencies
uv sync

# Run tests
uv run pytest

# Format code
uv run ruff check --fix hue_server.py

# Type check
uv run mypy hue_server.py

```

## License

This project is available under the MIT license. See [LICENSE](LICENSE) for details.
