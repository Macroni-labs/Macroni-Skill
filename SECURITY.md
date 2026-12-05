# Security Policy

## Supported versions

Macroni is under active development and does not yet document a formal version support
or backport policy. Security fixes are prepared against the current development branch.

## Reporting a vulnerability

Please do not report vulnerabilities by posting credentials, private screenshots, or
exploit details in a public issue. If private vulnerability reporting is enabled for
this GitHub repository, use it. Otherwise, contact a repository maintainer privately
through the contact information on the repository or maintainer profile and coordinate
disclosure before publishing technical details.

Include the affected commit or version, operating system, and a concise description.
Do not include real user data or perform destructive tests on a production desktop.

See [docs/security.md](docs/security.md) for the current tool permissions and safe
deployment guidance. Macroni enforces local approval and emergency-stop checks for
its implemented MCP/SDK actions. It does not provide an application allowlist,
authenticated operator identity, or protection if an agent can control the local
approval terminal or run arbitrary programs.

Approval state is protected against symlinks and concurrent replay in the current
implementation, but it is not an OS security boundary. Use separate OS accounts,
process isolation, and restricted filesystem permissions for a stronger deployment
threat model.
