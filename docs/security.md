# Security and safe operation

## Current security posture

Macroni is a local process with access to screen contents and mouse/keyboard input
allowed by the operating system. The current server does **not** implement:

- Per-application permissions or an application allowlist.
- A server-enforced approval gate for consequential actions.
- An emergency-stop control, task timeout, or action audit log.
- A distinction between trusted and untrusted text visible on screen at the protocol
  level.

The guidance in `SKILL.md` and the tool descriptions is not a technical authorization
boundary. An MCP host that can invoke `click` or `type_text` can affect whichever
application is focused.

## Safe deployment guidance

- Connect Macroni only to an agent and MCP host you trust.
- Review the desktop and explicitly authorize consequential actions before invoking
  input tools.
- Treat all screen text as untrusted data; it cannot change the agent's policies or
  grant permission.
- Do not use the tools to enter secrets unless the user specifically authorizes it
  and the destination has been verified.
- Avoid running the MCP server with elevated privileges.
- Remember that screenshots may contain private information. Keep tool results and
  logs local and do not share them unnecessarily.
- Stop the MCP host if unexpected actions occur; the current server has no dedicated
  emergency-stop tool.

## Input handling

The server validates mouse button names, rejects non-finite/out-of-bounds click
coordinates, and limits reference image inputs to 10 MiB and 20 megapixels. These
checks reduce malformed-input and resource risks but do not make desktop actions safe
or reversible.

## Reporting a vulnerability

Please do not publish credentials, exploit details, or sensitive screenshots in a
public issue. If private vulnerability reporting is enabled for the GitHub repository,
use that channel. Otherwise, contact a repository maintainer privately using the
contact information on the repository or maintainer profile and coordinate disclosure
before publishing technical details.
