# Installation

Macroni requires Python 3.10 or later. The repository currently implements macOS and
Windows backends; Linux is not supported.

## macOS (including Apple silicon)

Open Terminal and run:

```bash
git clone https://github.com/Macroni-labs/Macroni-Skill.git
cd Macroni-Skill
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install .
```

The package metadata installs the runtime dependencies, including the macOS
Objective-C frameworks only on macOS. No separate Apple-silicon-specific install
command is currently required.

In **System Settings → Privacy & Security**, grant the application running the MCP
server (usually Terminal or the AI agent host) Screen Recording and Accessibility
permissions. Restart the host after changing permissions. Macroni cannot reliably
grant these permissions. `macroni doctor` checks the current process's Screen
Recording and Accessibility status where the platform exposes a permission query.

## Windows

In PowerShell:

```powershell
git clone https://github.com/Macroni-labs/Macroni-Skill.git
cd Macroni-Skill
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install .
```

If PowerShell prevents environment activation, either adjust the local execution
policy according to your organization's guidance or invoke
`.venv\Scripts\python.exe -m pip install .` directly. Do not run the server elevated
unless you specifically need to interact with an elevated application and understand
the additional risk.

## Install for development

From the repository root, install the working tree in editable mode:

```bash
python -m pip install -e .
```

`requirements.txt` delegates to this editable installation; dependency declarations
and operating-system markers live in `pyproject.toml`.

Run the MCP server directly with `python server.py`, or launch the installed
`macroni-mcp` command from the active virtual environment. Both use stdio and are
intended to be started by an MCP client, not used as interactive shell commands.
The installed `macroni` command runs diagnostics. `macroni-approve` is a separate
local operator command for reviewing action approvals and resetting the emergency
stop; it requires an interactive terminal for those operations.

The approval queue/audit SQLite database is placed under the platform application
data directory. Set `MACRONI_STATE_DIR` to select a private parent directory shared
by the MCP server and local approval command.

## Configure a client

Use the full path to the command in the virtual environment so the MCP host uses the
same installation. For VS Code, an example configuration is in
[integrations.md](integrations.md). For clients that accept a command and arguments,
the source-checkout alternative is:

```json
{
  "command": "/absolute/path/to/Macroni-Skill/.venv/bin/python",
  "args": ["/absolute/path/to/Macroni-Skill/server.py"]
}
```

On Windows, use the virtual environment's `Scripts\python.exe` and the absolute path
to `server.py`.

## Verify installation

Check that the MCP package and platform dependencies installed, then run diagnostics:

```bash
python -m pip check
macroni doctor
python -m unittest -v
```

The test suite mocks desktop interaction. The doctor command does not capture screen
contents. To test actual desktop access manually, start Macroni from an MCP client
and invoke `capture_screen` only when the displayed screen is appropriate to capture.

## Uninstall

Uninstall the Python package from the same environment:

```bash
python -m pip uninstall macroni-skill
```

Remove the cloned checkout separately if desired. The uninstall command does not
remove user-created MCP configuration or the virtual environment directory.
