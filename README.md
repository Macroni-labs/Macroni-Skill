# Macroni Skill

Local computer interaction for AI agents through the Model Context Protocol (MCP).

Macroni exposes the same screen-matching engine used by the Macroni desktop application.

## Features

- Screenshot capture
- Local OpenCV image matching
- UI element detection
- Mouse interaction
- Keyboard input
- Cross-platform architecture

## Available Tools

| Tool | Description |
|---|---|
| screenshot | Capture the current screen |
| find_element | Find an element from a reference image |
| click | Click a screen coordinate |
| find_and_click | Locate and click an element |
| type_text | Type literal text |

## Installation

Requires Python 3.10 or newer.

```bash
git clone https://github.com/Macroni-labs/Macroni-Skill.git
cd Macroni-Skill
python -m venv .venv
pip install -r requirements.txt
python server.py