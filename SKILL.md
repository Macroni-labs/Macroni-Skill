---
name: macroni
description: Control desktop applications through Macroni's MCP tools. Capture screenshots, identify UI elements using local image matching, click buttons, and enter text. Use when an AI agent needs to interact with a graphical desktop.
---

# Macroni Computer Control Skill

Macroni provides local computer interaction tools through an MCP server.

## Available tools

- screenshot: Capture the current main screen.
- find_element: Locate an element using a reference image.
- click: Click a screen coordinate.
- find_and_click: Locate and click an element.
- type_text: Enter literal text.

## Operating procedure

1. Call screenshot to inspect the current screen.
2. Identify the target UI element.
3. Extract a small reference image of the target.
4. Call find_element or find_and_click.
5. Verify the result using another screenshot.
6. Repeat only when necessary.

## Important rules

- Never guess coordinates when image matching is available.
- Never click when the target cannot be confidently identified.
- Verify important actions after execution.
- Do not submit payments, delete data, send messages, or perform other consequential actions without explicit user authorization.
- Do not enter passwords or sensitive information unless explicitly authorized.
- Never assume a click succeeded without checking the resulting screen.

## Installation

Install dependencies:

pip install -r requirements.txt

Start the MCP server:

python server.py

Configure your compatible MCP client to launch server.py using the Python interpreter in the installed environment.

## Platform permissions

macOS requires appropriate Accessibility and Screen Recording permissions.

Windows may require appropriate desktop permissions. Interactions with elevated applications may be blocked when Macroni is not running with equivalent privileges.
